import os
import time
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from AnyQt.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QSpinBox,
    QTextEdit,
    QDateEdit,
    QProgressBar,
    QFrame,
    QCheckBox,
    QTabWidget,
    QWidget,
)
from AnyQt.QtCore import Qt, QDate, QThread, pyqtSignal
from AnyQt.QtGui import QFont, QColor

from Orange.widgets import gui
from Orange.widgets.widget import OWBaseWidget, Input, Output
from Orange.widgets.settings import Setting

from orangecontrib.nepse.utils.duckdb_helpers import DuckDBConnection


STYLE_BOX = """
    QFrame {
        background: #f8f9fa;
        border: 1px solid #dee2e6;
        border-radius: 8px;
        padding: 12px;
    }
"""

BASE_URL = "https://sharehubnepal.com/live/api/v2/floorsheet"


def _make_session():
    s = requests.Session()
    s.mount("https://", HTTPAdapter(pool_connections=200, pool_maxsize=1000))
    return s


class FloorsheetWorker(QThread):
    log_line = pyqtSignal(str)
    progress_update = pyqtSignal(int, int)
    day_fetched = pyqtSignal(str, list)
    finished_job = pyqtSignal(bool, str)

    def __init__(
        self,
        start_date: str,
        end_date: str,
        symbols_txt: str,
        workers: int,
        overwrite: bool,
        db: DuckDBConnection,
    ):
        super().__init__()
        self.start_date = start_date
        self.end_date = end_date
        self.symbols_txt = symbols_txt
        self.workers = workers
        self.overwrite = overwrite
        self.db = db
        self._stop = False
        self.session = _make_session()

    def stop(self):
        self._stop = True

    def get_known_symbols(self):
        try:
            if not self.db:
                return []
            res = self.db.execute("SELECT DISTINCT symbol FROM trades").fetchall()
            return [r[0] for r in res]
        except:
            return []

    def check_existing(self, date_str):
        if not self.db:
            return False, 0
        try:
            res = self.db.execute(
                "SELECT COUNT(*) FROM trades WHERE trade_date = ?", (date_str,)
            ).fetchone()
            count = res[0] if res else 0
            return (count > 0, count)
        except:
            return False, 0

    def fetch_page(self, date_str, symbol="", page=1, size=100):
        # The ShareHub API often returns 500 if you pass today's date explicitly while the market is live/today.
        # It expects an empty date parameter for the current day's live data.
        today_str = datetime.now().strftime("%Y-%m-%d")
        api_date = "" if date_str == today_str else date_str

        params = {"Size": size, "date": api_date, "page": page}
        if symbol:
            params["symbol"] = symbol

        try:
            r = self.session.get(BASE_URL, params=params, timeout=15)
            if r.status_code == 200:
                data = r.json()
                # If we used the empty date trick, ensure the data actually belongs to the requested date
                if api_date == "" and data and data.get("success"):
                    content = data.get("data", {}).get("content", [])
                    if content:
                        trade_time = content[0].get("tradeTime", "")
                        if trade_time and not trade_time.startswith(date_str):
                            # The live data is actually from a previous day (e.g. checking on a weekend)
                            return None
                return data
        except:
            pass
        return None

    def scrape_market_day(self, date_str):
        first = self.fetch_page(date_str, page=1)
        if not first or not first.get("success"):
            self.log_line.emit(f"[{date_str}] API error or no data on first page.")
            return []

        total_items = first["data"]["totalItems"]
        if total_items == 0:
            self.log_line.emit(f"[{date_str}] No trades found (market likely closed).")
            return []

        exists, ex_count = self.check_existing(date_str)
        if exists and not self.overwrite:
            if ex_count >= total_items * 0.95:
                self.log_line.emit(
                    f"[{date_str}] Already in DB ({ex_count} trades). Skipping."
                )
                return []
            else:
                self.log_line.emit(
                    f"[{date_str}] Partial data detected ({ex_count}/{total_items}). Overwriting."
                )

        pages = (total_items + 99) // 100
        self.log_line.emit(
            f"[{date_str}] Fetching {total_items} trades across {pages} pages..."
        )

        all_trades = list(first["data"]["content"])

        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = {
                ex.submit(self.fetch_page, date_str, "", p): p
                for p in range(2, pages + 1)
            }

            done_pages = 1
            for f in as_completed(futures):
                if self._stop:
                    break
                res = f.result()
                if res and res.get("success"):
                    all_trades.extend(res["data"]["content"])
                done_pages += 1
                if done_pages % 20 == 0 or done_pages == pages:
                    self.progress_update.emit(done_pages, pages)

        return all_trades

    def scrape_symbol_day(self, date_str, symbols):
        self.log_line.emit(f"[{date_str}] Fetching {len(symbols)} specific symbols...")
        all_trades = []

        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = {
                ex.submit(self.fetch_symbol_all_pages, date_str, sym): sym
                for sym in symbols
            }
            done_syms = 0
            for f in as_completed(futures):
                if self._stop:
                    break
                trades = f.result()
                if trades:
                    all_trades.extend(trades)
                done_syms += 1
                self.progress_update.emit(done_syms, len(symbols))

        return all_trades

    def fetch_symbol_all_pages(self, date_str, symbol):
        first = self.fetch_page(date_str, symbol, page=1)
        if not first or not first.get("success"):
            return []

        total = first["data"]["totalItems"]
        if total == 0:
            return []

        trades = list(first["data"]["content"])
        pages = (total + 99) // 100

        for p in range(2, pages + 1):
            if self._stop:
                break
            res = self.fetch_page(date_str, symbol, p)
            if res and res.get("success"):
                trades.extend(res["data"]["content"])
        return trades

    def run(self):
        try:
            start = datetime.strptime(self.start_date, "%Y-%m-%d")
            end = datetime.strptime(self.end_date, "%Y-%m-%d")

            symbols = []
            if self.symbols_txt.strip():
                symbols = [
                    s.strip().upper() for s in self.symbols_txt.split(",") if s.strip()
                ]

            curr = start
            days_processed = 0

            while curr <= end and not self._stop:
                d_str = curr.strftime("%Y-%m-%d")
                self.progress_update.emit(0, 1)

                # --- Health Check: Validate Schema & Broker IDs ---
                check_page = self.fetch_page(d_str, page=1, size=50)
                if check_page and check_page.get("success"):
                    content = check_page.get("data", {}).get("content", [])
                    if content:
                        valid_brokers = sum(1 for r in content if str(r.get("buyerMemberId") or "").strip() not in ("", "0") or str(r.get("sellerMemberId") or "").strip() not in ("", "0"))
                        
                        today_str = datetime.now().strftime("%Y-%m-%d")
                        if valid_brokers == 0:
                            if d_str != today_str:
                                self.log_line.emit(f"[{d_str}] CRITICAL ERROR: Broker IDs are missing! Halting to prevent DB corruption.")
                                self._stop = True
                                break
                            else:
                                self.log_line.emit(f"[{d_str}] Note: Live market data (Broker IDs hidden).")
                # ---------------------------------------------------

                trades = []
                if symbols:
                    trades = self.scrape_symbol_day(d_str, symbols)
                else:
                    trades = self.scrape_market_day(d_str)

                if trades and not self._stop:
                    self.log_line.emit(
                        f"[{d_str}] Fetched {len(trades)} trades. Saving to DB..."
                    )
                    self.day_fetched.emit(d_str, trades)
                    time.sleep(0.5)

                days_processed += 1
                curr += timedelta(days=1)

            msg = (
                "Stopped by user."
                if self._stop
                else f"Completed. Processed {days_processed} day(s)."
            )
            self.finished_job.emit(not self._stop, msg)

        except Exception as e:
            self.finished_job.emit(False, f"Error: {e}")


class SharesansarWorker(QThread):
    log_line = pyqtSignal(str)
    progress_update = pyqtSignal(int, int)
    finished_job = pyqtSignal(bool, str)

    def __init__(self, db: DuckDBConnection):
        super().__init__()
        self.db = db
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            self.log_line.emit("Mocking Sharesansar update...")
            self.progress_update.emit(0, 1)

            # Mock update logic
            time.sleep(1)

            self.progress_update.emit(1, 1)
            self.finished_job.emit(True, "Sharesansar mock update completed.")

        except Exception as e:
            self.finished_job.emit(False, f"Error: {e}")


class OWDuckDBUpdater(OWBaseWidget):
    name = "DuckDB Updater"
    description = "Fetch data from ShareHub API directly into DuckDB"
    icon = "icons/loader.svg"
    priority = 15
    keywords = ["nepse", "scraper", "duckdb", "update"]
    category = "NEPSE"
    want_main_area = True
    resizing_enabled = True

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    class Outputs:
        db_connection = Output("DuckDB Connection", object)

    start_date: str = Setting("", schema_only=True)
    end_date: str = Setting("", schema_only=True)
    symbols_txt: str = Setting("", schema_only=True)
    workers: int = Setting(20, schema_only=True)
    overwrite_existing: bool = Setting(False, schema_only=True)

    def __init__(self):
        super().__init__()

        today = datetime.now()
        if not self.start_date:
            self.start_date = today.strftime("%Y-%m-%d")
        if not self.end_date:
            self.end_date = today.strftime("%Y-%m-%d")

        self.db = None
        self._worker = None

        self._build_ui()

    def _build_ui(self):
        tab_widget = QTabWidget()
        self.controlArea.layout().addWidget(tab_widget)

        tab1 = QWidget()
        tab1_layout = QVBoxLayout()
        tab1.setLayout(tab1_layout)

        status_box = gui.widgetBox(tab1, "Connection Status")
        self.conn_label = QLabel("Connect DuckDB Manager first")
        self.conn_label.setStyleSheet("color: #f57c00; font-weight: 600;")
        status_box.layout().addWidget(self.conn_label)

        date_box = gui.widgetBox(tab1, "Date Range")
        quick_dates1 = gui.hBox(date_box)
        quick_dates2 = gui.hBox(date_box)

        btn_defs = [
            (1, "1D"),
            (2, "2D"),
            (3, "3D"),
            (5, "5D"),
            (7, "7D"),
            (14, "14D"),
            (30, "30D"),
            (90, "90D"),
            (None, "MAX"),
        ]

        for i, (days, label) in enumerate(btn_defs):
            parent = quick_dates1 if i < 5 else quick_dates2
            btn = gui.button(
                parent, self, label, callback=lambda d=days: self._set_quick_date(d)
            )
            btn.setStyleSheet(
                "QPushButton { background: #e0e0e0; border-radius: 4px; padding: 4px; font-weight: bold; min-width: 28px; }"
            )

        start_row = gui.hBox(date_box)
        start_lbl = QLabel("From:")
        start_lbl.setFixedWidth(40)
        start_row.layout().addWidget(start_lbl)

        self.start_edit = QDateEdit()
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDate(QDate.fromString(self.start_date, "yyyy-MM-dd"))
        self.start_edit.dateChanged.connect(
            lambda d: setattr(self, "start_date", d.toString("yyyy-MM-dd"))
        )
        start_row.layout().addWidget(self.start_edit)

        end_row = gui.hBox(date_box)
        end_lbl = QLabel("To:")
        end_lbl.setFixedWidth(40)
        end_row.layout().addWidget(end_lbl)

        self.end_edit = QDateEdit()
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDate(QDate.fromString(self.end_date, "yyyy-MM-dd"))
        self.end_edit.dateChanged.connect(
            lambda d: setattr(self, "end_date", d.toString("yyyy-MM-dd"))
        )
        end_row.layout().addWidget(self.end_edit)

        sym_box = gui.widgetBox(tab1, "Target Scope")
        self.sym_input = QLineEdit(self.symbols_txt)
        self.sym_input.setPlaceholderText("Leave blank for ALL market (Recommended)")
        self.sym_input.textChanged.connect(lambda v: setattr(self, "symbols_txt", v))
        gui.widgetLabel(sym_box, "Symbols (comma separated):")
        sym_box.layout().addWidget(self.sym_input)

        set_box = gui.widgetBox(tab1, "Fetch Settings")

        w_row = gui.hBox(set_box)
        gui.widgetLabel(w_row, "Parallel Workers:")
        self.w_spin = QSpinBox()
        self.w_spin.setRange(1, 100)
        self.w_spin.setValue(self.workers)
        self.w_spin.valueChanged.connect(lambda v: setattr(self, "workers", v))
        w_row.layout().addWidget(self.w_spin)

        gui.checkBox(
            set_box,
            self,
            "overwrite_existing",
            "Overwrite existing data (Fix corruption)",
        )

        ctrl_box = gui.widgetBox(tab1, "Actions")
        self.run_btn = QPushButton("Run Update")
        self.run_btn.setMinimumHeight(36)
        self.run_btn.setStyleSheet(
            "background: #1976d2; color: white; font-weight: bold; border-radius: 6px;"
        )
        self.run_btn.clicked.connect(self._run)
        self.run_btn.setEnabled(False)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setMinimumHeight(36)
        self.stop_btn.clicked.connect(self._stop)
        self.stop_btn.setEnabled(False)

        ctrl_row = gui.hBox(ctrl_box)
        ctrl_row.layout().addWidget(self.run_btn, 1)
        ctrl_row.layout().addWidget(self.stop_btn)

        self.repair_btn = QPushButton("Repair DB (Fix Corruption)")
        self.repair_btn.setMinimumHeight(36)
        self.repair_btn.setStyleSheet(
            "background: #d32f2f; color: white; font-weight: bold; border-radius: 6px;"
        )
        self.repair_btn.clicked.connect(self._repair_db)

        repair_row = gui.hBox(ctrl_box)
        repair_row.layout().addWidget(self.repair_btn)

        self.pbar = QProgressBar()
        self.pbar.setVisible(False)
        tab1_layout.addWidget(self.pbar)

        gui.rubber(tab1)

        tab_widget.addTab(tab1, "Floorsheet")

        tab2 = QWidget()
        tab2_layout = QVBoxLayout()
        tab2.setLayout(tab2_layout)

        status_box2 = gui.widgetBox(tab2, "Connection Status")
        self.conn_label_s = QLabel("Connect DuckDB Manager first")
        self.conn_label_s.setStyleSheet("color: #f57c00; font-weight: 600;")
        status_box2.layout().addWidget(self.conn_label_s)

        ctrl_box2 = gui.widgetBox(tab2, "Actions")
        self.run_btn_s = QPushButton("Run Update")
        self.run_btn_s.setMinimumHeight(36)
        self.run_btn_s.setStyleSheet(
            "background: #1976d2; color: white; font-weight: bold; border-radius: 6px;"
        )
        self.run_btn_s.clicked.connect(self._run_sharesansar)
        self.run_btn_s.setEnabled(False)

        self.stop_btn_s = QPushButton("Stop")
        self.stop_btn_s.setMinimumHeight(36)
        self.stop_btn_s.clicked.connect(self._stop_sharesansar)
        self.stop_btn_s.setEnabled(False)

        ctrl_row2 = gui.hBox(ctrl_box2)
        ctrl_row2.layout().addWidget(self.run_btn_s, 1)
        ctrl_row2.layout().addWidget(self.stop_btn_s)

        self.pbar_s = QProgressBar()
        self.pbar_s.setVisible(False)
        tab2_layout.addWidget(self.pbar_s)

        gui.rubber(tab2)

        tab_widget.addTab(tab2, "Sharesansar")

        lb = gui.widgetBox(self.mainArea, "Console Log")
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setFont(QFont("Consolas", 10))
        lb.layout().addWidget(self.log_box)

        cr2 = gui.hBox(lb)
        cr2.layout().addStretch()
        gui.button(cr2, self, "Clear Log", callback=self.log_box.clear)

    @Inputs.db_connection
    def set_db_connection(self, connection):
        if connection is None:
            self.db = None
            self.conn_label.setText("No DuckDB connection")
            self.conn_label.setStyleSheet("color: #f57c00; font-weight: 600;")
            self.conn_label_s.setText("No DuckDB connection")
            self.conn_label_s.setStyleSheet("color: #f57c00; font-weight: 600;")
            self.run_btn.setEnabled(False)
            self.run_btn_s.setEnabled(False)
            self.repair_btn.setEnabled(False)
            self.Outputs.db_connection.send(None)
        else:
            self.db = connection
            self.conn_label.setText("Connected to DB")
            self.conn_label.setStyleSheet("color: #388e3c; font-weight: 600;")
            self.conn_label_s.setText("Connected to DB")
            self.conn_label_s.setStyleSheet("color: #388e3c; font-weight: 600;")
            self.run_btn.setEnabled(True)
            self.run_btn_s.setEnabled(True)
            self.repair_btn.setEnabled(True)
            
            # --- Auto-Date Update Logic ---
            try:
                res = self.db.execute("SELECT MAX(trade_date) FROM trades").fetchone()
                if res and res[0]:
                    last_date = datetime.strptime(str(res[0]), "%Y-%m-%d")
                    next_date = last_date + timedelta(days=1)
                    today = datetime.now()
                    
                    if next_date > today:
                        next_date = today

                    self.start_edit.blockSignals(True)
                    self.start_edit.setDate(QDate(next_date.year, next_date.month, next_date.day))
                    self.start_date = next_date.strftime("%Y-%m-%d")
                    self.start_edit.blockSignals(False)

                    self.end_edit.blockSignals(True)
                    self.end_edit.setDate(QDate(today.year, today.month, today.day))
                    self.end_date = today.strftime("%Y-%m-%d")
                    self.end_edit.blockSignals(False)
            except Exception as e:
                pass
            # ------------------------------
            
            self.Outputs.db_connection.send(self.db)

    def _set_quick_date(self, days):
        today = datetime.now()

        self.end_edit.blockSignals(True)
        self.start_edit.blockSignals(True)

        self.end_edit.setDate(QDate(today.year, today.month, today.day))
        self.end_date = self.end_edit.date().toString("yyyy-MM-dd")

        if days is not None:
            start = today - timedelta(days=max(0, days - 1))
            self.start_edit.setDate(QDate(start.year, start.month, start.day))
        else:
            min_date = "2023-01-01"
            if self.db:
                try:
                    res = self.db.execute(
                        "SELECT MIN(trade_date) FROM trades"
                    ).fetchone()
                    if res and res[0]:
                        min_date = str(res[0])
                except:
                    pass
            self.start_edit.setDate(QDate.fromString(min_date, "yyyy-MM-dd"))

        self.start_date = self.start_edit.date().toString("yyyy-MM-dd")

        self.end_edit.blockSignals(False)
        self.start_edit.blockSignals(False)

    def _log(self, msg):
        self.log_box.append(msg)
        self.log_box.verticalScrollBar().setValue(
            self.log_box.verticalScrollBar().maximum()
        )

    def _repair_db(self):
        if not self.db:
            return
        self._log("\n" + "=" * 40)
        self._log("Attempting database and ART index repair...")
        self._log("Deduplicating tables and rebuilding indices. Please wait.")
        self.repair_btn.setEnabled(False)
        self.run_btn.setEnabled(False)

        try:
            self.db.repair_database()
            self._log("Repair successful! ART indices rebuilt.")
        except Exception as e:
            self._log(f"Repair failed: {e}")

        self.repair_btn.setEnabled(True)
        self.run_btn.setEnabled(True)

    def _run(self):
        if not self.db:
            self._log("Error: DB Connection lost.")
            return

        self._log(
            f"\n{'=' * 40}\nStarting Update: {self.start_date} to {self.end_date}"
        )
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.pbar.setVisible(True)
        self.pbar.setValue(0)

        self._worker = FloorsheetWorker(
            self.start_date,
            self.end_date,
            self.symbols_txt,
            self.workers,
            self.overwrite_existing,
            self.db,
        )
        self._worker.log_line.connect(self._log)
        self._worker.progress_update.connect(
            lambda d, t: (self.pbar.setMaximum(t), self.pbar.setValue(d))
        )
        self._worker.day_fetched.connect(self._on_day_fetched)
        self._worker.finished_job.connect(self._on_finished)
        self._worker.start()

    def _stop(self):
        if self._worker:
            self._worker.stop()
            self._log("Stopping gracefully...")
            self.stop_btn.setEnabled(False)

    def _run_sharesansar(self):
        if not self.db:
            self._log("Error: DB Connection lost.")
            return

        self._log("\n" + "=" * 40 + "\nStarting Sharesansar Update")
        self.run_btn_s.setEnabled(False)
        self.stop_btn_s.setEnabled(True)
        self.pbar_s.setVisible(True)
        self.pbar_s.setValue(0)

        self._worker = SharesansarWorker(self.db)
        self._worker.log_line.connect(self._log)
        self._worker.progress_update.connect(
            lambda d, t: (self.pbar_s.setMaximum(t), self.pbar_s.setValue(d))
        )
        self._worker.finished_job.connect(self._on_finished_sharesansar)
        self._worker.start()

    def _stop_sharesansar(self):
        if self._worker:
            self._worker.stop()
            self._log("Stopping gracefully...")
            self.stop_btn_s.setEnabled(False)

    def _on_finished_sharesansar(self, ok, msg):
        self._log(f"\n{msg}")
        self.run_btn_s.setEnabled(True)
        self.stop_btn_s.setEnabled(False)
        self.pbar_s.setVisible(False)

        self.Outputs.db_connection.send(self.db)

    def _on_day_fetched(self, date_str: str, trades: list):
        if not trades or not self.db:
            return

        try:
            df = pd.DataFrame(trades)
            df["trade_date"] = date_str
            df["source_file"] = "api_fetch"

            if "symbol" not in df.columns:
                self._log(f"[{date_str}] Error: No symbol column in data.")
                return

            req_cols = [
                "symbol",
                "trade_date",
                "contractId",
                "buyerMemberId",
                "sellerMemberId",
                "contractQuantity",
                "contractRate",
                "contractAmount",
                "tradeTime",
                "source_file",
            ]

            for col in req_cols:
                if col not in df.columns:
                    df[col] = None

            insert_df = df[req_cols].copy()
            insert_df = insert_df.dropna(subset=["contractId"])
            insert_df = insert_df.drop_duplicates(
                subset=["contractId", "symbol", "trade_date"]
            )

            cursor = self.db.get_cursor()
            cursor.execute("BEGIN TRANSACTION")

            cursor.register("temp_df", insert_df)

            if self.symbols_txt.strip():
                symbols = [
                    s.strip().upper() for s in self.symbols_txt.split(",") if s.strip()
                ]
                sym_list_str = ", ".join([f"'{sym}'" for sym in symbols])
                # Delete existing records for these symbols on this date
                cursor.execute(f"DELETE FROM trades WHERE trade_date = '{date_str}' AND symbol IN ({sym_list_str})")
            else:
                # Delete all existing records for this date
                cursor.execute(f"DELETE FROM trades WHERE trade_date = '{date_str}'")

            # Insert the new rows directly
            cursor.execute(
                "INSERT INTO trades (symbol, trade_date, contractId, buyerMemberId, sellerMemberId, contractQuantity, contractRate, contractAmount, tradeTime, source_file) "
                "SELECT symbol, trade_date, contractId, buyerMemberId, sellerMemberId, contractQuantity, contractRate, contractAmount, tradeTime, source_file "
                "FROM temp_df"
            )

            cursor.execute("COMMIT")

            try:
                df_brokers = (
                    df[["buyerMemberId", "buyerBrokerName"]]
                    .dropna()
                    .rename(
                        columns={
                            "buyerMemberId": "broker_id",
                            "buyerBrokerName": "broker_name",
                        }
                    )
                )
                df_brokers_s = (
                    df[["sellerMemberId", "sellerBrokerName"]]
                    .dropna()
                    .rename(
                        columns={
                            "sellerMemberId": "broker_id",
                            "sellerBrokerName": "broker_name",
                        }
                    )
                )

                all_b = pd.concat([df_brokers, df_brokers_s])
                all_b["broker_id"] = (
                    pd.to_numeric(all_b["broker_id"], errors="coerce")
                    .fillna(-1)
                    .astype(int)
                )
                all_b = all_b[all_b["broker_id"] != -1]
                all_b = all_b.drop_duplicates(subset=["broker_id"])

                if not all_b.empty:
                    cursor.register("temp_brokers", all_b)
                    cursor.execute("""
                        INSERT INTO brokers (broker_id, broker_name)
                        SELECT CAST(broker_id AS INTEGER), broker_name FROM temp_brokers
                        ON CONFLICT (broker_id) DO UPDATE SET broker_name = excluded.broker_name
                    """)
            except Exception as e:
                pass

        except Exception as e:
            err_str = str(e).lower()
            try:
                self.db.get_cursor().execute("ROLLBACK")
            except:
                pass
            if any(
                k in err_str
                for k in [
                    "art",
                    "radix",
                    "corrupt",
                    "failed to delete all rows from index",
                    "invalidated",
                    "fatal",
                ]
            ):
                self._log(
                    f"[{date_str}] ART Index corruption detected! Original error: {e}"
                )
                self._log("Attempting auto-repair...")
                try:
                    self.db.repair_database()
                    self._log(
                        "Auto-repair complete. Skipping this batch, please re-run."
                    )
                except Exception as rep_e:
                    self._log(f"Auto-repair failed: {rep_e}")
            else:
                self._log(f"[{date_str}] DB Insert Error: {e}")

    def _on_finished(self, ok, msg):
        self._log(f"\n{msg}")
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.pbar.setVisible(False)

        self.Outputs.db_connection.send(self.db)
