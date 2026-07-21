import json
import os
import requests
import pandas as pd
import numpy as np
import datetime
import concurrent.futures
import math

from AnyQt.QtCore import Qt, QTimer
from AnyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QMessageBox,
    QSpinBox,
    QLabel,
)
from Orange.widgets import gui
from Orange.widgets.widget import OWWidget, Input, Output
from Orange.widgets.utils.concurrent import ThreadExecutor, FutureWatcher
from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame, table_to_frame

STYLE_TABLE = """
QTableWidget {
    font-family: 'Segoe UI', sans-serif;
    font-size: 12px;
    border: 1px solid #e0e0e0;
    gridline-color: #f0f0f0;
    selection-background-color: #e3f2fd;
    selection-color: #000;
}
QHeaderView::section {
    background: #f8f9fa;
    color: #333;
    font-weight: 600;
    padding: 6px;
    border: none;
    border-right: 1px solid #e0e0e0;
    border-bottom: 1px solid #e0e0e0;
}
QTableWidget::item {
    padding: 4px 8px;
}
"""


def format_nepali(value):
    if pd.isna(value):
        return "0"
    abs_val = abs(value)
    if abs_val >= 10000000:
        formatted = f"{value / 10000000:.2f} Cr"
    elif abs_val >= 100000:
        formatted = f"{value / 100000:.2f} L"
    elif abs_val >= 1000:
        formatted = f"{value / 1000:.2f} K"
    else:
        formatted = f"{value:.2f}"
    return formatted


class NumericItem(QTableWidgetItem):
    def __init__(self, value, is_currency=True):
        if is_currency:
            display_text = format_nepali(value)
        else:
            display_text = (
                f"{value:g}" if isinstance(value, (int, float)) else str(value)
            )
        super().__init__(display_text)
        self.setData(Qt.UserRole, float(value))

    def __lt__(self, other):
        if isinstance(other, QTableWidgetItem):
            try:
                return self.data(Qt.UserRole) < other.data(Qt.UserRole)
            except (TypeError, ValueError):
                pass
        return super().__lt__(other)


class OWLivePlayground(OWWidget):
    name = "Live Playground"
    description = (
        "Live floorsheet analysis for bulk trades and potential last second circuits"
    )
    icon = "icons/community.svg"
    priority = 100
    category = "NEPSE"
    want_main_area = True

    class Inputs:
        glance_data = Input("Glance Data", Table)

    class Outputs:
        bulk_trades = Output("Reconstructed Bulk Trades", Table)
        circuit_candidates = Output("Last Sec Circuit Candidates", Table)

    def __init__(self):
        super().__init__()

        # Control Parameters
        self.min_bulk_amount = 500000
        self.max_circuit_trades = 5
        self.min_volatility_pct = 5.0
        self.polling_interval_sec = 5

        self.is_polling = False
        self.seen_contract_ids = set()

        self._executor = ThreadExecutor(parent=self)
        self._watcher = None

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._on_poll_timeout)

        self.raw_df = pd.DataFrame()
        self.glance_df = None

        self._setup_gui()

    def _setup_gui(self):
        # --- Control Area ---
        box_fetch = gui.widgetBox(self.controlArea, "Live Polling")
        self.interval_spin = gui.spin(
            box_fetch,
            self,
            "polling_interval_sec",
            1,
            60,
            step=1,
            label="Polling Interval (s):",
            callback=self._on_interval_changed,
        )
        self.btn_toggle_polling = gui.button(
            box_fetch, self, "Start Live Polling", callback=self._toggle_polling
        )
        self.btn_toggle_polling.setStyleSheet(
            "background-color: #2196F3; color: white;"
        )

        self.status_label = QLabel(
            "<b>Status:</b> Ready<br><b>Total Trades:</b> 0<br><b>Last Checked:</b> N/A"
        )
        box_fetch.layout().addWidget(self.status_label)

        box_bulk = gui.widgetBox(self.controlArea, "Bulk Trade Filters")
        self.min_bulk_amount_spin = gui.spin(
            box_bulk,
            self,
            "min_bulk_amount",
            100000,
            100000000,
            step=100000,
            label="Min Bulk Amount (Rs):",
        )
        gui.button(
            box_bulk, self, "Apply Bulk Filters", callback=self._process_bulk_trades
        )

        box_circuit = gui.widgetBox(self.controlArea, "Last Sec Circuit Filters")
        self.max_circuit_trades_spin = gui.spin(
            box_circuit,
            self,
            "max_circuit_trades",
            1,
            50,
            step=1,
            label="Max Trades at High:",
        )
        self.min_volatility_spin = gui.doubleSpin(
            box_circuit,
            self,
            "min_volatility_pct",
            1.0,
            20.0,
            step=0.5,
            label="Min Volatility (%):",
        )
        gui.button(
            box_circuit, self, "Apply Circuit Filters", callback=self._process_circuits
        )

        # --- Main Area ---
        self.main_tabs = QTabWidget()
        self.mainArea.layout().addWidget(self.main_tabs)

        self.tab_bulk = QWidget()
        self.tab_circuit = QWidget()

        self.main_tabs.addTab(self.tab_bulk, "Reconstructed Bulk Trades")
        self.main_tabs.addTab(self.tab_circuit, "Potential Last Sec Circuit")

        self._setup_bulk_tab()
        self._setup_circuit_tab()

    def _setup_bulk_tab(self):
        layout = QVBoxLayout(self.tab_bulk)
        self.table_bulk = QTableWidget()
        self.table_bulk.setStyleSheet(STYLE_TABLE)
        self.table_bulk.setAlternatingRowColors(True)
        self.table_bulk.setSortingEnabled(True)
        self.table_bulk.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents
        )
        layout.addWidget(self.table_bulk)

    def _setup_circuit_tab(self):
        layout = QVBoxLayout(self.tab_circuit)
        self.table_circuit = QTableWidget()
        self.table_circuit.setStyleSheet(STYLE_TABLE)
        self.table_circuit.setAlternatingRowColors(True)
        self.table_circuit.setSortingEnabled(True)
        self.table_circuit.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table_circuit)

    @Inputs.glance_data
    def set_glance_data(self, data):
        if data is not None:
            self.glance_df = table_to_frame(data, include_metas=True)
        else:
            self.glance_df = None
        self._process_bulk_trades()

    def _update_status_label(self, status_text, new_trades_count=0):
        current_time = datetime.datetime.now().strftime("%H:%M:%S")
        label_text = (
            f"<b>Status:</b> {status_text}<br>"
            f"<b>Total Trades:</b> {len(self.raw_df)} (+{new_trades_count} new)<br>"
            f"<b>Last Checked:</b> {current_time}"
        )
        self.status_label.setText(label_text)

    def _on_interval_changed(self):
        if self.is_polling:
            self.poll_timer.setInterval(self.polling_interval_sec * 1000)

    def _toggle_polling(self):
        if self.is_polling:
            self._stop_polling()
        else:
            self._start_polling()

    def _start_polling(self):
        self.is_polling = True
        self.btn_toggle_polling.setText("Stop Live Polling")
        self.btn_toggle_polling.setStyleSheet(
            "background-color: #f44336; color: white;"
        )
        self.poll_timer.setInterval(self.polling_interval_sec * 1000)

        # Initial large fetch if we don't have data
        if self.raw_df.empty:
            self._update_status_label("Initial fetch in progress...")
            self._fetch_data(initial=True)
        else:
            self.poll_timer.start()

    def _stop_polling(self):
        self.is_polling = False
        self.btn_toggle_polling.setText("Start Live Polling")
        self.btn_toggle_polling.setStyleSheet(
            "background-color: #2196F3; color: white;"
        )
        self.poll_timer.stop()
        self._update_status_label("Stopped")

    def _on_poll_timeout(self):
        if not self._watcher or self._watcher.isDone():
            self._fetch_data(initial=False)

    def _fetch_data(self, initial=False):
        size = 50000 if initial else 2000

        if initial:
            self.progressBarInit()
            self.setBlocking(True)

        future = self._executor.submit(
            self._worker_fetch, size, self.seen_contract_ids.copy()
        )
        self._watcher = FutureWatcher(future, parent=self)

        if initial:
            self._watcher.done.connect(self._on_initial_fetch_done)
        else:
            self._watcher.done.connect(self._on_poll_fetch_done)

    def _worker_fetch(self, size, seen_ids):
        page_size = 100
        max_pages = math.ceil(size / page_size)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        }

        def fetch_page(page):
            base = os.getenv("SHAREHUB_API_BASE_URL", "https://sharehubnepal.com/live/api/v2")
            url = f"{base}/floorsheet?Size={page_size}&page={page}"
            try:
                res = requests.get(url, headers=headers, timeout=15)
                res.raise_for_status()
                data = res.json()
                return data.get("data", {}).get("content", [])
            except Exception as e:
                print(f"Error on page {page}: {e}")
                return []

        all_content = []
        batch_size = 10

        for i in range(1, max_pages + 1, batch_size):
            batch = range(i, min(i + batch_size, max_pages + 1))
            batch_content = []

            with concurrent.futures.ThreadPoolExecutor(
                max_workers=len(batch)
            ) as executor:
                futures = [executor.submit(fetch_page, p) for p in batch]
                for future in concurrent.futures.as_completed(futures):
                    data = future.result()
                    if data:
                        batch_content.extend(data)

            if not batch_content:
                break

            all_content.extend(batch_content)

            if seen_ids:
                found_seen = False
                for item in batch_content:
                    try:
                        cid = int(float(item.get("contractId", 0) or 0))
                        if cid in seen_ids:
                            found_seen = True
                            break
                    except Exception:
                        pass

                if found_seen:
                    break

        df = pd.DataFrame(all_content)
        if not df.empty:
            df["contractId"] = pd.to_numeric(df["contractId"], errors="coerce")
            df = df.dropna(subset=["contractId"])
            df["contractId"] = df["contractId"].astype(np.int64)
            df = df[~df["contractId"].isin(seen_ids)].copy()

            if not df.empty:
                df.drop_duplicates(subset=["contractId"], inplace=True)
                df["contractQuantity"] = pd.to_numeric(
                    df["contractQuantity"], errors="coerce"
                )
                df["contractRate"] = pd.to_numeric(df["contractRate"], errors="coerce")
                df["contractAmount"] = pd.to_numeric(
                    df["contractAmount"], errors="coerce"
                )
                df["tradeTime"] = pd.to_datetime(df["tradeTime"], errors="coerce")
                df.sort_values("contractId", ascending=True, inplace=True)
                df.reset_index(drop=True, inplace=True)

        return df

    def _on_initial_fetch_done(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        try:
            new_df = future.result()
            if new_df is None or new_df.empty:
                QMessageBox.warning(
                    self, "No Data", "No data returned from API on initial fetch."
                )
                self._stop_polling()
                return

            self.raw_df = new_df
            self.seen_contract_ids = set(self.raw_df["contractId"].tolist())

            self._process_bulk_trades()
            self._process_circuits()

            self._update_status_label("Polling")
            self.poll_timer.start()

        except Exception as e:
            self._stop_polling()
            self._update_status_label("Error")
            QMessageBox.critical(self, "Fetch Error", str(e))

    def _on_poll_fetch_done(self, future):
        if not self.is_polling:
            return

        try:
            new_df = future.result()
            new_trades_count = 0
            if new_df is not None and not new_df.empty:
                new_trades_count = len(new_df)
                self.raw_df = pd.concat([self.raw_df, new_df], ignore_index=True)
                self.seen_contract_ids.update(new_df["contractId"].tolist())

                self._process_bulk_trades()
                self._process_circuits()

            self._update_status_label("Polling", new_trades_count=new_trades_count)

        except Exception as e:
            print(f"Polling fetch error: {e}")

    def _process_bulk_trades(self):
        if self.raw_df is None or self.raw_df.empty:
            return

        df = self.raw_df.copy()

        # Step 1: Calculate direction logic via price shift
        df["prev_rate"] = df.groupby("symbol")["contractRate"].shift(1)
        df["tick_dir"] = np.where(
            df["contractRate"] > df["prev_rate"],
            1,
            np.where(df["contractRate"] < df["prev_rate"], -1, np.nan),
        )
        # Forward fill the direction so consecutive trades inherit the trend
        df["tick_dir"] = df.groupby("symbol")["tick_dir"].ffill().fillna(0)

        # Create a grouping block that increments when symbol or rate changes.
        df["block"] = (
            (df["symbol"] != df["symbol"].shift())
            | (df["contractRate"] != df["contractRate"].shift())
        ).cumsum()

        bulk_df = (
            df.groupby(["block", "symbol", "contractRate", "tick_dir"])
            .agg(
                trade_count=("contractId", "count"),
                total_qty=("contractQuantity", "sum"),
                total_amount=("contractAmount", "sum"),
                start_time=("tradeTime", "first"),
                end_time=("tradeTime", "last"),
            )
            .reset_index()
        )

        # Filter for reconstructed trades (trade_count > 1) AND min amount
        filtered_bulk = bulk_df[
            (bulk_df["trade_count"] > 1)
            & (bulk_df["total_amount"] >= self.min_bulk_amount)
        ].copy()

        if filtered_bulk.empty:
            self._populate_bulk_table(filtered_bulk)
            self.Outputs.bulk_trades.send(None)
            return

        # Assign Buy/Sell components based on tick_dir
        filtered_bulk["buy_bulk"] = np.where(
            filtered_bulk["tick_dir"] > 0, filtered_bulk["total_amount"], 0
        )
        filtered_bulk["sell_bulk"] = np.where(
            filtered_bulk["tick_dir"] < 0, filtered_bulk["total_amount"], 0
        )
        filtered_bulk["net_bulk_amount"] = (
            filtered_bulk["buy_bulk"] - filtered_bulk["sell_bulk"]
        )

        # Group by SYMBOL to aggregate the huge trades
        grouped = (
            filtered_bulk.groupby("symbol")
            .agg(
                total_bulk_amount=("total_amount", "sum"),
                net_bulk_amount=("net_bulk_amount", "sum"),
                buy_bulk=("buy_bulk", "sum"),
                sell_bulk=("sell_bulk", "sum"),
                largest_block=("total_amount", "max"),
                block_count=("block", "count"),
            )
            .reset_index()
        )

        if self.glance_df is not None and not self.glance_df.empty:
            avail_cols = self.glance_df.columns.tolist()

            if "Symbol" in avail_cols:
                cols_to_extract = ["Symbol"]

                has_wgd = "WGD" in avail_cols
                if has_wgd:
                    cols_to_extract.append("WGD")

                has_p1 = "P1 Gini" in avail_cols
                if has_p1:
                    cols_to_extract.append("P1 Gini")

                glance_subset = self.glance_df[cols_to_extract].copy()
                glance_subset.rename(columns={"Symbol": "symbol"}, inplace=True)
                grouped = pd.merge(grouped, glance_subset, on="symbol", how="left")

                if has_wgd:
                    grouped["WGD"] = grouped["WGD"].fillna(0.0)
                else:
                    grouped["WGD"] = 0.0

                if has_p1:
                    grouped["P1 Gini"] = grouped["P1 Gini"].fillna(0.0)
                else:
                    grouped["P1 Gini"] = 0.0
            else:
                grouped["WGD"] = 0.0
                grouped["P1 Gini"] = 0.0
        else:
            grouped["WGD"] = 0.0
            grouped["P1 Gini"] = 0.0

        grouped.sort_values("total_bulk_amount", ascending=False, inplace=True)

        self._populate_bulk_table(grouped)

        if not grouped.empty:
            self.Outputs.bulk_trades.send(table_from_frame(grouped))
        else:
            self.Outputs.bulk_trades.send(None)

    def _populate_bulk_table(self, df):
        self.table_bulk.setSortingEnabled(False)
        self.table_bulk.setRowCount(0)
        if df.empty:
            self.table_bulk.setSortingEnabled(True)
            return

        cols = [
            "Symbol",
            "Net Bulk (Rs)",
            "Total Bulk (Rs)",
            "Buy Bulk (Rs)",
            "Sell Bulk (Rs)",
            "Largest Block",
            "Block Count",
            "WGD",
            "P1 Gini",
        ]
        self.table_bulk.setColumnCount(len(cols))
        self.table_bulk.setHorizontalHeaderLabels(cols)
        self.table_bulk.setRowCount(len(df))

        for row, data in df.reset_index().iterrows():
            self.table_bulk.setItem(row, 0, QTableWidgetItem(str(data["symbol"])))

            net = float(data["net_bulk_amount"])
            item_net = NumericItem(net, is_currency=True)
            if net > 0:
                item_net.setBackground(gui.QColor(200, 255, 200))
            elif net < 0:
                item_net.setBackground(gui.QColor(255, 200, 200))
            self.table_bulk.setItem(row, 1, item_net)

            self.table_bulk.setItem(
                row, 2, NumericItem(float(data["total_bulk_amount"]), is_currency=True)
            )
            self.table_bulk.setItem(
                row, 3, NumericItem(float(data["buy_bulk"]), is_currency=True)
            )
            self.table_bulk.setItem(
                row, 4, NumericItem(float(data["sell_bulk"]), is_currency=True)
            )
            self.table_bulk.setItem(
                row, 5, NumericItem(float(data["largest_block"]), is_currency=True)
            )
            self.table_bulk.setItem(
                row, 6, NumericItem(int(data["block_count"]), is_currency=False)
            )
            self.table_bulk.setItem(
                row, 7, NumericItem(float(data["WGD"]), is_currency=False)
            )
            self.table_bulk.setItem(
                row, 8, NumericItem(float(data["P1 Gini"]), is_currency=False)
            )
        self.table_bulk.setSortingEnabled(True)

    def _process_circuits(self):
        if self.raw_df is None or self.raw_df.empty:
            return

        df = self.raw_df.copy()

        # Group by symbol to find overall stats
        stats = (
            df.groupby("symbol")
            .agg(
                total_vol=("contractQuantity", "sum"),
                max_price=("contractRate", "max"),
                min_price=("contractRate", "min"),
                last_price=("contractRate", "last"),
            )
            .reset_index()
        )

        # Calculate Volatility (Max/Min ratio)
        stats["volatility_pct"] = (
            (stats["max_price"] / stats["min_price"]) - 1.0
        ) * 100.0

        # For each symbol, find how many trades happened at the maximum price today
        max_price_trades = df[
            df["contractRate"] == df.groupby("symbol")["contractRate"].transform("max")
        ]
        max_trades_count = (
            max_price_trades.groupby("symbol")
            .agg(
                trades_at_max=("contractId", "count"),
                vol_at_max=("contractQuantity", "sum"),
            )
            .reset_index()
        )

        merged = pd.merge(stats, max_trades_count, on="symbol", how="left")

        # Identify "Last Sec Circuit" candidates:
        # 1. High Volatility (price moved up significantly during the day)
        # 2. Last price IS the max price
        # 3. Trades at max price are very few (someone pumped it with a tiny amount at the end)

        candidates = merged[
            (merged["volatility_pct"] >= self.min_volatility_pct)
            & (merged["last_price"] == merged["max_price"])
            & (merged["trades_at_max"] <= self.max_circuit_trades)
        ].copy()

        candidates.sort_values("volatility_pct", ascending=False, inplace=True)

        self._populate_circuit_table(candidates)

        if not candidates.empty:
            self.Outputs.circuit_candidates.send(table_from_frame(candidates))
        else:
            self.Outputs.circuit_candidates.send(None)

    def _populate_circuit_table(self, df):
        self.table_circuit.setSortingEnabled(False)
        self.table_circuit.setRowCount(0)
        if df.empty:
            self.table_circuit.setSortingEnabled(True)
            return

        cols = [
            "Symbol",
            "Last/Max Price",
            "Min Price",
            "Volatility (%)",
            "Trades at Max",
            "Vol at Max",
            "Total Daily Vol",
        ]
        self.table_circuit.setColumnCount(len(cols))
        self.table_circuit.setHorizontalHeaderLabels(cols)
        self.table_circuit.setRowCount(len(df))

        for row, data in df.reset_index().iterrows():
            self.table_circuit.setItem(row, 0, QTableWidgetItem(str(data["symbol"])))
            self.table_circuit.setItem(
                row, 1, NumericItem(float(data["max_price"]), is_currency=False)
            )
            self.table_circuit.setItem(
                row, 2, NumericItem(float(data["min_price"]), is_currency=False)
            )
            self.table_circuit.setItem(
                row, 3, NumericItem(float(data["volatility_pct"]), is_currency=False)
            )

            item_trades = NumericItem(int(data["trades_at_max"]), is_currency=False)
            item_trades.setBackground(
                gui.QColor(255, 200, 200)
            )  # Highlight suspicious low trades
            self.table_circuit.setItem(row, 4, item_trades)

            self.table_circuit.setItem(
                row, 5, NumericItem(int(data["vol_at_max"]), is_currency=False)
            )
            self.table_circuit.setItem(
                row, 6, NumericItem(int(data["total_vol"]), is_currency=False)
            )
        self.table_circuit.setSortingEnabled(True)


if __name__ == "__main__":
    from AnyQt.QtWidgets import QApplication
    import sys

    app = QApplication(sys.argv)
    w = OWLivePlayground()
    w.show()
    sys.exit(app.exec())
