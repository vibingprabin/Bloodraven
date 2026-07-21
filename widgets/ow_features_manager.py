import pandas as pd
import numpy as np
from datetime import datetime

from AnyQt.QtWidgets import QDateEdit, QMessageBox
from AnyQt.QtCore import Qt, QDate

from orangewidget.widget import OWBaseWidget, Input, Output
from orangewidget.settings import Setting
from Orange.widgets import gui
from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame
from Orange.widgets.utils.concurrent import ThreadExecutor, FutureWatcher

from orangecontrib.nepse.utils.duckdb_helpers import DuckDBConnection
from orangecontrib.nepse.widgets.ow_analysis import compute_gini


class OWFeaturesManager(OWBaseWidget):
    name = "Features Manager"
    description = "Compute and manage daily ML features for unsupervised learning"
    icon = "icons/clustering.svg"
    priority = 110
    category = "NEPSE"
    want_main_area = False

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    class Outputs:
        features_data = Output("Features Data", Table)

    def __init__(self):
        super().__init__()
        self.db = None
        self.executor = ThreadExecutor(parent=self)
        self._watcher = None
        self.pending_dates = []

        self._setup_gui()

    def _setup_gui(self):
        box = gui.widgetBox(self.controlArea, "Auto-Update Features")

        self.pending_label = gui.label(box, self, "Pending dates: Unknown")

        self.btn_update = gui.button(
            box,
            self,
            "Update Features Database",
            callback=self._start_update_loop,
        )
        self.btn_update.setEnabled(False)

        gui.separator(self.controlArea, 10)

        box2 = gui.widgetBox(self.controlArea, "Force Regenerate Features")
        row = gui.hBox(box2)
        self.regen_date_edit = QDateEdit()
        self.regen_date_edit.setCalendarPopup(True)
        self.regen_date_edit.setDate(QDate.currentDate())
        row.layout().addWidget(self.regen_date_edit)
        
        self.btn_force_regen = gui.button(
            row,
            self,
            "Regenerate Date",
            callback=self._force_regenerate
        )
        self.btn_force_regen.setEnabled(False)

        gui.separator(self.controlArea, 10)

        self.btn_load = gui.button(
            self.controlArea,
            self,
            "Load Features to Output",
            callback=self._load_features,
        )
        self.btn_load.setEnabled(False)

        self.status_label = gui.label(
            self.controlArea, self, "Waiting for database connection..."
        )

    @Inputs.db_connection
    def set_db_connection(self, connection):
        self.db = connection
        if self.db:
            self.status_label.setText("Connected. Ready.")
            self.btn_update.setEnabled(True)
            self.btn_force_regen.setEnabled(True)
            self.btn_load.setEnabled(True)
            self._refresh_pending_dates()
        else:
            self.status_label.setText("No database connection.")
            self.btn_update.setEnabled(False)
            self.btn_force_regen.setEnabled(False)
            self.btn_load.setEnabled(False)
            self.pending_label.setText("Pending dates: Unknown")

    def _force_regenerate(self):
        if not self.db:
            return
            
        date_str = self.regen_date_edit.date().toString("yyyy-MM-dd")
        self.pending_dates = [date_str]
        self.pending_label.setText(f"Pending dates: 1 (Forcing {date_str})")
        self._start_update_loop()

    def _refresh_pending_dates(self):
        if not self.db:
            return

        try:
            sql = """
                SELECT DISTINCT trade_date FROM trades
                EXCEPT
                SELECT DISTINCT trade_date FROM daily_features
                ORDER BY trade_date ASC
            """
            df = self.db.query_df(sql)
            if df.empty:
                self.pending_dates = []
                self.pending_label.setText("Pending dates: 0 (All up to date)")
                self.btn_update.setEnabled(False)
            else:
                self.pending_dates = df["trade_date"].astype(str).tolist()
                self.pending_label.setText(f"Pending dates: {len(self.pending_dates)}")
                self.btn_update.setEnabled(True)
        except Exception as e:
            self.pending_label.setText("Error fetching pending dates")

    def _start_update_loop(self):
        if not self.db or not self.pending_dates:
            return

        self.btn_update.setEnabled(False)
        self.btn_load.setEnabled(False)
        self.progressBarInit()
        self.setBlocking(True)
        self._process_next_batch()

    def _process_next_batch(self):
        if not self.pending_dates:
            self._finish_update_loop()
            return

        batch_dates = self.pending_dates[:30]
        self.status_label.setText(
            f"Processing {len(batch_dates)} dates: {batch_dates[0]} to {batch_dates[-1]}..."
        )

        future = self.executor.submit(self._worker_compute, self.db, batch_dates)
        self._watcher = FutureWatcher(future, parent=self)
        self._watcher.done.connect(self._on_compute_done)

    def _worker_compute(self, db, dates):
        # Fetch trades in range
        placeholders = ",".join(["?"] * len(dates))
        sql = f"""
            SELECT symbol, trade_date, contractId, buyerMemberId, sellerMemberId, 
                   contractQuantity, contractRate, contractAmount 
            FROM trades 
            WHERE trade_date IN ({placeholders})
            ORDER BY symbol, trade_date, contractId
        """
        df = db.query_df(sql, tuple(dates))

        if df.empty:
            return pd.DataFrame()

        # Ensure types
        df["contractQuantity"] = pd.to_numeric(
            df["contractQuantity"], errors="coerce"
        ).fillna(0)
        df["contractRate"] = pd.to_numeric(df["contractRate"], errors="coerce").fillna(
            0
        )
        df["contractAmount"] = pd.to_numeric(
            df["contractAmount"], errors="coerce"
        ).fillna(0)

        features_list = []

        # Group by symbol and date
        grouped = df.groupby(["symbol", "trade_date"])

        for (symbol, tdate), group in grouped:
            group = group.sort_values("contractId")

            total_vol = group["contractQuantity"].sum()
            if total_vol == 0:
                continue

            total_turnover = group["contractAmount"].sum()
            close_price = group["contractRate"].iloc[-1]
            vwap = total_turnover / total_vol if total_vol > 0 else close_price

            # Wash trading (where buyer and seller ID match)
            wash_qty = group[group["buyerMemberId"] == group["sellerMemberId"]][
                "contractQuantity"
            ].sum()
            wash_trading_pct = wash_qty / total_vol if total_vol > 0 else 0.0

            # Gini calculations
            buy_vols = group.groupby("buyerMemberId")["contractQuantity"].sum()
            sell_vols = group.groupby("sellerMemberId")["contractQuantity"].sum()

            buy_gini = compute_gini(buy_vols.values) if len(buy_vols) > 0 else 0.0
            sell_gini = compute_gini(sell_vols.values) if len(sell_vols) > 0 else 0.0
            gini_delta = buy_gini - sell_gini

            # Rebuilt blocks count (block increments when price changes)
            group["prev_rate"] = group["contractRate"].shift(1)
            blocks = (group["contractRate"] != group["prev_rate"]).cumsum()
            rebuilt_tx_count = blocks.nunique()
            avg_rebuilt_trade_size = (
                total_turnover / rebuilt_tx_count if rebuilt_tx_count > 0 else 0.0
            )

            features_list.append(
                {
                    "symbol": symbol,
                    "trade_date": tdate,
                    "close_price": float(close_price),
                    "vwap": float(vwap),
                    "total_volume": int(total_vol),
                    "total_turnover": float(total_turnover),
                    "buy_gini": float(buy_gini),
                    "sell_gini": float(sell_gini),
                    "gini_delta": float(gini_delta),
                    "rebuilt_transactions_count": int(rebuilt_tx_count),
                    "avg_rebuilt_trade_size": float(avg_rebuilt_trade_size),
                    "wash_trading_pct": float(wash_trading_pct),
                }
            )

        res_df = pd.DataFrame(features_list)

        if not res_df.empty:
            cursor = db.get_cursor()
            cursor.execute("BEGIN TRANSACTION")
            try:
                cursor.register("temp_features", res_df)
                cursor.execute("""
                    INSERT INTO daily_features 
                    SELECT * FROM temp_features
                    ON CONFLICT (symbol, trade_date) DO UPDATE SET
                        close_price = excluded.close_price,
                        vwap = excluded.vwap,
                        total_volume = excluded.total_volume,
                        total_turnover = excluded.total_turnover,
                        buy_gini = excluded.buy_gini,
                        sell_gini = excluded.sell_gini,
                        gini_delta = excluded.gini_delta,
                        rebuilt_transactions_count = excluded.rebuilt_transactions_count,
                        avg_rebuilt_trade_size = excluded.avg_rebuilt_trade_size,
                        wash_trading_pct = excluded.wash_trading_pct
                """)
                cursor.execute("COMMIT")
            except Exception as e:
                cursor.execute("ROLLBACK")
                raise e

        return res_df

    def _on_compute_done(self, future):
        try:
            res_df = future.result()
            batch_size = min(30, len(self.pending_dates))
            self.pending_dates = self.pending_dates[batch_size:]

            self._process_next_batch()

        except Exception as e:
            self.status_label.setText(f"Error computing features: {e}")
            self._finish_update_loop()

    def _finish_update_loop(self):
        self.progressBarFinished()
        self.setBlocking(False)
        self.btn_update.setEnabled(True)
        self.btn_load.setEnabled(True)
        self.status_label.setText("Update complete.")
        self._refresh_pending_dates()

    def _load_features(self):
        if not self.db:
            return

        try:
            sql = "SELECT * FROM daily_features ORDER BY trade_date DESC, symbol ASC"
            df = self.db.query_df(sql)

            if df.empty:
                self.status_label.setText("Features table is empty.")
                self.Outputs.features_data.send(None)
                return

            table = table_from_frame(df)
            self.Outputs.features_data.send(table)
            self.status_label.setText(f"Loaded {len(df)} feature rows to output.")
        except Exception as e:
            self.status_label.setText(f"Error loading features: {e}")


if __name__ == "__main__":
    from AnyQt.QtWidgets import QApplication
    import sys

    app = QApplication(sys.argv)
    w = OWFeaturesManager()
    w.show()
    sys.exit(app.exec())
