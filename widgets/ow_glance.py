import pandas as pd
import numpy as np
from datetime import datetime

from AnyQt.QtWidgets import (
    QVBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QDateEdit,
    QWidget,
    QSpinBox,
    QLineEdit,
    QComboBox,
    QSlider,
    QCompleter,
    QCheckBox,
    QApplication,
    QFileDialog,
)
from AnyQt.QtCore import Qt, QDate, QStringListModel
from AnyQt.QtGui import QColor, QFont

from orangewidget.widget import OWBaseWidget, Input, Output
from orangewidget.settings import Setting
from Orange.widgets import gui
from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame
from Orange.widgets.utils.concurrent import ThreadExecutor, FutureWatcher

from orangecontrib.nepse.utils.duckdb_helpers import (
    DuckDBConnection,
    get_trading_dates,
    get_company_map,
    get_sectors,
    get_trades,
    get_broker_map,
)
from orangecontrib.nepse.widgets.ow_analysis import compute_gini, compute_broker_aggregates

# --- Constants ---
PERIOD_ORDER = ["P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8"]
PERIOD_AGES = {"P1": 1.0, "P2": 2.0, "P3": 3.0, "P4": 4.5, "P5": 10.0, "P6": 21.5, "P7": 45.0, "P8": 90.0}
PERIOD_DAYS = {"P1": 1, "P2": 1, "P3": 1, "P4": 4, "P5": 7, "P6": 16, "P7": 30, "P8": 60}
GINI_COLS = ["WGD", "Trend Slope", "P1 Gini", "P2 Gini", "P3 Gini", "P4 Gini", "P5 Gini", "P6 Gini", "30-60D Gini", "60-120D Gini"]
BASE_DISPLAY_COLS = ["Symbol", "Sector", "Price", "WGD", "Trend Slope", "P1 Gini", "P2 Gini", "P3 Gini", "P4 Gini", "P5 Gini", "P6 Gini"]
NON_SORTABLE = {"Symbol", "Sector"}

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

class MultiCompleterLineEdit(QLineEdit):
    """A QLineEdit that allows multiple comma-separated values with autocomplete."""
    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.completer = QCompleter(items, self)
        self.completer.setWidget(self)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.activated.connect(self.insertCompletion)
        self.items = items

    def insertCompletion(self, completion):
        text = self.text()
        parts = text.split(',')
        if len(parts) > 1:
            parts[-1] = completion
            self.setText(','.join([p.strip() for p in parts]) + ', ')
        else:
            self.setText(completion + ', ')

    def textUnderCursor(self):
        text = self.text()
        return text.split(',')[-1].strip()

    def keyPressEvent(self, e):
        if self.completer and self.completer.popup().isVisible():
            if e.key() in (Qt.Key_Enter, Qt.Key_Return, Qt.Key_Escape, Qt.Key_Tab, Qt.Key_Backtab):
                e.ignore()
                return
        
        isShortcut = ((e.modifiers() & Qt.ControlModifier) and e.key() == Qt.Key_E)
        if not self.completer or not isShortcut:
            super().keyPressEvent(e)
            
        completionPrefix = self.textUnderCursor()
        if completionPrefix != self.completer.completionPrefix():
            self.completer.setCompletionPrefix(completionPrefix)
            self.completer.popup().setCurrentIndex(self.completer.completionModel().index(0, 0))
            
        cr = self.cursorRect()
        cr.setWidth(self.completer.popup().sizeHintForColumn(0) + self.completer.popup().verticalScrollBar().sizeHint().width())
        self.completer.complete(cr)


class OWGlance(OWBaseWidget):
    name = "Market Glance"
    description = "Analyze all stocks and compute Gini metrics across multiple timeframes"
    icon = "icons/glance.svg"
    priority = 15
    keywords = ["nepse", "glance", "market", "gini", "scanner"]
    category = "NEPSE"
    want_main_area = True
    resizing_enabled = True

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    class Outputs:
        data = Output("Glance Data", Table)

    reference_date: str = Setting("", schema_only=True)
    min_sell_units: int = Setting(10, schema_only=True)
    top_pct: int = Setting(100, schema_only=True)

    # New filter settings
    symbol_filter_mode: str = Setting("Hide", schema_only=True)
    symbol_filter_text: str = Setting("", schema_only=True)
    sector_filter_mode: str = Setting("Hide", schema_only=True)
    sector_filter_text: str = Setting("", schema_only=True)
    
    hide_illiquid: bool = Setting(True, schema_only=True)
    illiquid_volume_threshold: int = Setting(1000, schema_only=True)
    
    min_price: int = Setting(0, schema_only=True)
    max_price: int = Setting(100000, schema_only=True)
    
    show_30_60: bool = Setting(False, schema_only=True)
    show_60_120: bool = Setting(False, schema_only=True)

    def __init__(self):
        super().__init__()

        if not self.reference_date:
            self.reference_date = datetime.now().strftime("%Y-%m-%d")

        self.db = None
        self._df = None
        self._base_df = None
        self._delta_g_df = None
        self.executor = ThreadExecutor(parent=self)
        self.all_symbols = []
        self.all_sectors = []
        
        self._sort_col = "WGD"
        self._sort_asc = False
        self._multi_sort_cols = []
        self._df_columns = []
        self._filtered_df = None

        self._build_control_area()
        self._build_main_area()

    def _build_control_area(self):
        box = gui.widgetBox(self.controlArea, "Date Settings")

        ref_row = gui.hBox(box)
        gui.label(ref_row, self, "Reference Date:")
        self.ref_edit = QDateEdit()
        self.ref_edit.setCalendarPopup(True)
        self.ref_edit.setDate(QDate.fromString(self.reference_date, "yyyy-MM-dd"))
        self.ref_edit.dateChanged.connect(self._on_date_changed)
        ref_row.layout().addWidget(self.ref_edit)

        gui.button(
            box, self, "Set to Latest Trading Day", callback=self._set_latest_date,
        ).setStyleSheet("background: #e0e0e0; border-radius: 4px; padding: 4px;")

        settings_box = gui.widgetBox(self.controlArea, "Gini Settings")
        row1 = gui.hBox(settings_box)
        gui.label(row1, self, "Min sell units:")
        self.sell_spin = QSpinBox()
        self.sell_spin.setRange(0, 10000)
        self.sell_spin.setValue(self.min_sell_units)
        self.sell_spin.valueChanged.connect(self._on_sell_units_changed)
        row1.layout().addWidget(self.sell_spin)

        row2 = gui.hBox(settings_box)
        gui.label(row2, self, "Top brokers:")
        self.pct_slider = QSlider(Qt.Horizontal)
        self.pct_slider.setRange(50, 100)
        self.pct_slider.setValue(self.top_pct)
        self.pct_slider.valueChanged.connect(self._on_top_pct_changed)
        row2.layout().addWidget(self.pct_slider)
        self.pct_label = QLabel(f"{self.top_pct}%")
        row2.layout().addWidget(self.pct_label)

        filter_box = gui.widgetBox(self.controlArea, "Filters")

        # Illiquid
        illiquid_row = gui.hBox(filter_box)
        self.cb_illiquid = QCheckBox("Hide Illiquid Stocks (Latest Turnover <)")
        self.cb_illiquid.setChecked(self.hide_illiquid)
        self.cb_illiquid.toggled.connect(self._on_illiquid_toggled)
        illiquid_row.layout().addWidget(self.cb_illiquid)
        
        self.spin_illiquid = QSpinBox()
        self.spin_illiquid.setRange(0, 1000000000)
        self.spin_illiquid.setSingleStep(500000)
        if self.illiquid_volume_threshold < 10000:
            self.illiquid_volume_threshold = 1000000
        self.spin_illiquid.setValue(self.illiquid_volume_threshold)
        self.spin_illiquid.valueChanged.connect(self._on_illiquid_vol_changed)
        illiquid_row.layout().addWidget(self.spin_illiquid)

        # Sectors
        sec_row1 = gui.hBox(filter_box)
        gui.label(sec_row1, self, "Sectors:")
        self.sec_mode_combo = QComboBox()
        self.sec_mode_combo.addItems(["Hide", "Show Only"])
        self.sec_mode_combo.setCurrentText(self.sector_filter_mode)
        self.sec_mode_combo.currentTextChanged.connect(self._on_sec_mode_changed)
        sec_row1.layout().addWidget(self.sec_mode_combo)
        
        self.sec_input = MultiCompleterLineEdit([])
        self.sec_input.setText(self.sector_filter_text)
        self.sec_input.setPlaceholderText("Sector1, Sector2... (Enter to apply)")
        self.sec_input.returnPressed.connect(self._on_sec_text_changed)
        filter_box.layout().addWidget(self.sec_input)

        # Symbols
        sym_row1 = gui.hBox(filter_box)
        gui.label(sym_row1, self, "Symbols:")
        self.sym_mode_combo = QComboBox()
        self.sym_mode_combo.addItems(["Hide", "Show Only"])
        self.sym_mode_combo.setCurrentText(self.symbol_filter_mode)
        self.sym_mode_combo.currentTextChanged.connect(self._on_sym_mode_changed)
        sym_row1.layout().addWidget(self.sym_mode_combo)
        
        self.sym_input = MultiCompleterLineEdit([])
        self.sym_input.setText(self.symbol_filter_text)
        self.sym_input.setPlaceholderText("SYM1, SYM2... (Enter to apply)")
        self.sym_input.returnPressed.connect(self._on_sym_text_changed)
        filter_box.layout().addWidget(self.sym_input)

        # Price
        price_row = gui.hBox(filter_box)
        gui.label(price_row, self, "Price:")
        self.min_spin = QSpinBox()
        self.min_spin.setRange(0, 100000)
        self.min_spin.setValue(self.min_price)
        self.min_spin.valueChanged.connect(self._on_min_price_changed)
        price_row.layout().addWidget(self.min_spin)

        gui.label(price_row, self, "-")
        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 100000)
        self.max_spin.setValue(self.max_price)
        self.max_spin.valueChanged.connect(self._on_max_price_changed)
        price_row.layout().addWidget(self.max_spin)
        
        # Timeframes Toggles
        tf_box = gui.widgetBox(self.controlArea, "Columns")
        self.cb_30_60 = QCheckBox("Show 30-60D Gini")
        self.cb_30_60.setChecked(self.show_30_60)
        self.cb_30_60.toggled.connect(self._on_tf_toggled)
        tf_box.layout().addWidget(self.cb_30_60)
        
        self.cb_60_120 = QCheckBox("Show 60-120D Gini")
        self.cb_60_120.setChecked(self.show_60_120)
        self.cb_60_120.toggled.connect(self._on_tf_toggled)
        tf_box.layout().addWidget(self.cb_60_120)

        export_box = gui.widgetBox(self.controlArea, "Export Data")
        exp_row = gui.hBox(export_box)
        gui.label(exp_row, self, "Trading days to tally:")
        self.dump_days_spin = QSpinBox()
        self.dump_days_spin.setRange(1, 365)
        self.dump_days_spin.setValue(30)
        exp_row.layout().addWidget(self.dump_days_spin)
        
        self.dump_btn = gui.button(
            export_box, self, "Dump Selected Stocks", callback=self._dump_selected, autoDefault=False
        )
        self.dump_btn.setMinimumHeight(32)
        self.dump_btn.setEnabled(False)
        self.dump_btn.setStyleSheet("background: #f57c00; color: white; font-weight: bold; border-radius: 4px;")

        self.scan_btn = gui.button(
            self.controlArea, self, "Scan Market", callback=self._scan, autoDefault=False
        )
        self.scan_btn.setMinimumHeight(40)
        self.scan_btn.setEnabled(False)
        self.scan_btn.setStyleSheet("background: #1976d2; color: white; font-weight: bold; border-radius: 4px;")

        gui.rubber(self.controlArea)

        self.status_label = gui.label(self.controlArea, self, "Connect to database")

    def _build_main_area(self):
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget()
        self.table.setStyleSheet(STYLE_TABLE)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSectionsMovable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        layout.addWidget(self.table)

        central = QWidget()
        central.setLayout(layout)
        self.mainArea.layout().addWidget(central)

    def _set_latest_date(self):
        if not self.db: return
        dates = get_trading_dates(self.db)
        if dates:
            self.ref_edit.setDate(QDate.fromString(dates[0], "yyyy-MM-dd"))
            self._on_date_changed()

    # --- Callbacks (filter changes → refresh view, scan params → no refresh) ---

    def _on_sell_units_changed(self, val): self.min_sell_units = val

    def _on_top_pct_changed(self, val):
        self.top_pct = val
        self.pct_label.setText(f"{val}%")

    def _on_sym_mode_changed(self, val):
        self.symbol_filter_mode = val
        self._refresh_view()

    def _on_sym_text_changed(self):
        self.symbol_filter_text = self.sym_input.text()
        self._refresh_view()

    def _on_sec_mode_changed(self, val):
        self.sector_filter_mode = val
        self._refresh_view()

    def _on_sec_text_changed(self):
        self.sector_filter_text = self.sec_input.text()
        self._refresh_view()

    def _on_illiquid_toggled(self, checked):
        self.hide_illiquid = checked
        self._refresh_view()

    def _on_illiquid_vol_changed(self, val):
        self.illiquid_volume_threshold = val
        self._refresh_view()

    def _on_min_price_changed(self, val):
        self.min_price = val
        self._refresh_view()

    def _on_max_price_changed(self, val):
        self.max_price = val
        self._refresh_view()
        
    def _on_tf_toggled(self):
        self.show_30_60 = self.cb_30_60.isChecked()
        self.show_60_120 = self.cb_60_120.isChecked()
        self._recalc_wgd()

    def _on_date_changed(self):
        self.reference_date = self.ref_edit.date().toString("yyyy-MM-dd")

    @Inputs.db_connection
    def set_db_connection(self, connection):
        self.db = connection
        if self.db:
            self.status_label.setText("Ready to scan")
            self.scan_btn.setEnabled(True)
            self.dump_btn.setEnabled(True)
            self._set_latest_date()

            # Populate completers
            try:
                self.all_sectors = get_sectors(self.db)
                if "Unknown" not in self.all_sectors:
                    self.all_sectors.append("Unknown")
                self.sec_input.completer.setModel(QStringListModel(self.all_sectors))
                
                symbols_df = self.db.query_df("SELECT DISTINCT symbol FROM trades")
                if not symbols_df.empty:
                    self.all_symbols = symbols_df['symbol'].tolist()
                    self.sym_input.completer.setModel(QStringListModel(self.all_symbols))
            except Exception as e:
                print(f"Error loading completer data: {e}")

        else:
            self.status_label.setText("No database connection")
            self.scan_btn.setEnabled(False)
            self.dump_btn.setEnabled(False)
            self.table.clear()
            self.table.setRowCount(0)

    def _scan(self):
        if not self.db: return

        trading_dates = get_trading_dates(self.db)
        if not trading_dates:
            self.status_label.setText("No trading dates found in DB.")
            return

        valid_dates = [d for d in trading_dates if d <= self.reference_date]
        if not valid_dates:
            self.status_label.setText("No data on or before reference date.")
            return

        self.scan_btn.setEnabled(False)
        self.status_label.setText("Scanning all stocks...")
        self.progressBarInit()
        self.setBlocking(True)

        try:
            company_map = get_company_map(self.db)
            future = self.executor.submit(
                self._scan_worker,
                self.db, valid_dates, self.min_sell_units,
                self.top_pct, company_map
            )
            watcher = FutureWatcher(future, parent=self)
            watcher.done.connect(self._on_scan_done)
        except Exception as e:
            self.progressBarFinished()
            self.setBlocking(False)
            self.scan_btn.setEnabled(True)
            self.status_label.setText(f"Error: {e}")

    def _scan_worker(self, db, valid_dates, min_sell, top_pct, company_map):
        all_symbols_sql = "SELECT DISTINCT symbol FROM trades ORDER BY symbol"
        symbols_df = db.query_df(all_symbols_sql)
        if symbols_df.empty:
            return pd.DataFrame(), pd.DataFrame()

        end_date = valid_dates[0]

        price_sql = """
            SELECT symbol, arg_max(contractRate, tradeTime) as latest_price
            FROM trades
            WHERE trade_date <= ?
            GROUP BY symbol
        """
        price_df = db.query_df(price_sql, (end_date,))
        price_dict = price_df.set_index("symbol")["latest_price"].to_dict()

        turnover_sql = """
            SELECT symbol, SUM(contractAmount) as latest_turnover
            FROM trades
            WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
            GROUP BY symbol
        """
        turnover_df = db.query_df(turnover_sql, (end_date, end_date))
        turnover_dict = turnover_df.set_index("symbol")["latest_turnover"].to_dict()

        base_df = pd.DataFrame({"Symbol": symbols_df["symbol"]})
        base_df["Sector"] = base_df["Symbol"].map(
            lambda sym: company_map.get(sym, {}).get("sector", "Unknown")
        )
        base_df["Price"] = base_df["Symbol"].map(price_dict).fillna(0).round(2)
        base_df["Latest Turnover"] = base_df["Symbol"].map(turnover_dict).fillna(0)

        def get_period_dates(valid_dates, ref_date):
            periods = {}
            dates = [d for d in valid_dates if d <= ref_date]
            if len(dates) >= 1: periods["P1"] = (dates[0], dates[0])
            if len(dates) >= 2: periods["P2"] = (dates[1], dates[1])
            if len(dates) >= 3: periods["P3"] = (dates[2], dates[2])
            if len(dates) >= 7: periods["P4"] = (dates[6], dates[3])
            if len(dates) >= 14: periods["P5"] = (dates[13], dates[7])
            if len(dates) >= 30: periods["P6"] = (dates[29], dates[14])
            if len(dates) >= 60: periods["P7"] = (dates[59], dates[30])
            if len(dates) >= 120: periods["P8"] = (dates[119], dates[60])
            return periods

        period_dates = get_period_dates(valid_dates, end_date)
        if not period_dates:
            return base_df, pd.DataFrame(columns=["Symbol"] + PERIOD_ORDER)

        all_dates = [end_date]
        for period_start, period_end in period_dates.values():
            all_dates.extend([period_start, period_end])
        min_date = min(all_dates)

        period_cases = []
        params = []
        for period in PERIOD_ORDER:
            if period in period_dates:
                period_start, period_end = period_dates[period]
                period_cases.append(f"WHEN trade_date BETWEEN ? AND ? THEN '{period}'")
                params.extend([period_start, period_end])

        period_case_sql = "\n                        ".join(period_cases)
        sell_filter = ""
        params.extend([min_date, end_date])
        if min_sell > 0:
            sell_filter = "AND contractQuantity > ?"
            params.append(min_sell)

        volume_sql = f"""
            WITH periodized AS (
                SELECT
                    symbol,
                    CASE {period_case_sql} ELSE NULL END AS period,
                    buyerMemberId AS buyer_broker_id,
                    sellerMemberId AS seller_broker_id,
                    contractQuantity
                FROM trades
                WHERE trade_date BETWEEN ? AND ?
            ),
            buy AS (
                SELECT symbol, period, 'buy' AS side, buyer_broker_id AS broker_id, SUM(contractQuantity) AS volume
                FROM periodized WHERE period IS NOT NULL GROUP BY symbol, period, broker_id
            ),
            sell AS (
                SELECT symbol, period, 'sell' AS side, seller_broker_id AS broker_id, SUM(contractQuantity) AS volume
                FROM periodized WHERE period IS NOT NULL {sell_filter} GROUP BY symbol, period, broker_id
            )
            SELECT * FROM buy UNION ALL SELECT * FROM sell
        """

        volume_df = db.query_df(volume_sql, tuple(params))
        if volume_df.empty:
            return base_df, pd.DataFrame(columns=["Symbol"] + PERIOD_ORDER)

        volume_df["volume"] = pd.to_numeric(volume_df["volume"], errors="coerce").fillna(0).astype(float)
        
        if top_pct < 100:
            cutoff_pct = (100 - top_pct) / 100.0
            thresholds = volume_df.groupby(["symbol", "period", "side"])["volume"].quantile(cutoff_pct).rename("threshold")
            volume_df = volume_df.join(thresholds, on=["symbol", "period", "side"])
            volume_df = volume_df[volume_df["volume"] >= volume_df["threshold"]]

        if volume_df.empty:
            return base_df, pd.DataFrame(columns=["Symbol"] + PERIOD_ORDER)

        gini_series = volume_df.groupby(["symbol", "period", "side"])["volume"].apply(
            lambda s: compute_gini(s.values) if len(s) else 0.0
        )
        gini_raw = gini_series.reset_index(name="gini")
        gini_pivot = gini_raw.pivot_table(index=["symbol", "period"], columns="side", values="gini", fill_value=0.0).reset_index()

        for side in ["buy", "sell"]:
            if side not in gini_pivot.columns: gini_pivot[side] = 0.0

        gini_pivot["delta_g"] = gini_pivot["buy"] - gini_pivot["sell"]
        delta_pivot = gini_pivot.pivot_table(index="symbol", columns="period", values="delta_g", fill_value=0.0)
        delta_pivot = delta_pivot.reindex(columns=PERIOD_ORDER, fill_value=0.0).reset_index().rename(columns={"symbol": "Symbol"})

        return base_df, delta_pivot

    def _on_scan_done(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        self.scan_btn.setEnabled(True)

        try:
            base_df, delta_g_df = future.result()
            self._base_df = base_df
            self._delta_g_df = delta_g_df

            if base_df is None or base_df.empty:
                self.status_label.setText("No data found")
                self.table.clear()
                self.table.setRowCount(0)
                self.Outputs.data.send(None)
                return

            self.status_label.setText(f"Scanned {len(base_df)} symbols")
            self._recalc_wgd()

        except Exception as e:
            self.status_label.setText(f"Error: {e}")

    # --- Stage 2: WGD Recalculation (triggered by scan, halflife, timeframe changes) ---

    def _recalc_wgd(self):
        """Recompute WGD from raw scan data, then refresh view."""
        if self._base_df is None or self._delta_g_df is None: return

        df = self._base_df.copy()
        delta_df = self._delta_g_df.copy()
        # Map period names to display names
        period_to_display = {
            "P1": "P1 Gini", "P2": "P2 Gini", "P3": "P3 Gini",
            "P4": "P4 Gini", "P5": "P5 Gini", "P6": "P6 Gini",
            "P7": "30-60D Gini", "P8": "60-120D Gini",
        }

        if delta_df.empty or "Symbol" not in delta_df.columns:
            for col in GINI_COLS:
                df[col] = 0.0
        else:
            # Fixed weight strategy for WGD
            PERIOD_WEIGHTS = {
                "P1": 0.10, "P2": 0.10, "P3": 0.10, 
                "P4": 0.15, "P5": 0.15, "P6": 0.15, 
                "P7": 0.15, "P8": 0.10
            }

            wgd_values = {}
            for _, row in delta_df.iterrows():
                symbol = row["Symbol"]
                
                wgd_sum = 0.0
                total_weight = 0.0
                
                for period, weight in PERIOD_WEIGHTS.items():
                    if period in row and pd.notna(row[period]):
                        # Respect timeframe visibility settings
                        if not self.show_30_60 and period == "P7": continue
                        if not self.show_60_120 and period == "P8": continue
                        
                        wgd_sum += row[period] * weight
                        total_weight += weight
                
                # Normalize WGD back to typical Gini scale (-1.0 to 1.0)
                wgd_values[symbol] = wgd_sum / total_weight if total_weight > 0 else 0.0

            delta_df["WGD"] = delta_df["Symbol"].map(wgd_values).fillna(0.0)
            
            # --- Trend Slope Calculation (Weighted Least Squares) ---
            periods_present = [p for p in PERIOD_ORDER if p in delta_df.columns]
            
            def calc_wls_slope(row):
                xs = []
                ys = []
                ws = []
                for p in periods_present:
                    if pd.notna(row[p]):
                        xs.append(-PERIOD_AGES[p]) # Negative age so positive slope = increasing recently
                        ys.append(row[p])
                        # Weight balances duration (days) and recency (1/age)
                        ws.append(PERIOD_DAYS[p] / PERIOD_AGES[p])
                        
                if len(xs) > 1:
                    xs = np.array(xs)
                    ys = np.array(ys)
                    ws = np.array(ws)
                    
                    w_sum = np.sum(ws)
                    if w_sum > 0:
                        x_wmean = np.sum(ws * xs) / w_sum
                        y_wmean = np.sum(ws * ys) / w_sum
                        
                        num = np.sum(ws * (xs - x_wmean) * (ys - y_wmean))
                        den = np.sum(ws * (xs - x_wmean)**2)
                        
                        if den != 0:
                            # Normalize slope (Change in Gini per 30 days) to make it readable
                            return (num / den) * 30.0 
                return 0.0
                
            delta_df["Trend Slope"] = delta_df.apply(calc_wls_slope, axis=1)
            # --------------------------------------------------------

            for p_key, d_name in period_to_display.items():
                if p_key in delta_df.columns:
                    delta_df[d_name] = delta_df[p_key]

            merge_cols = ["Symbol"] + [c for c in GINI_COLS if c in delta_df.columns]
            df = df.merge(delta_df[merge_cols], on="Symbol", how="left")

        for col in GINI_COLS:
            if col not in df.columns: df[col] = 0.0
            else: df[col] = df[col].fillna(0.0).round(4)

        self._df = df
        self._refresh_view()

    # --- Stage 3: Filter → Sort → Display (central refresh) ---

    def _refresh_view(self):
        """Central method: filter → sort → populate. All sorting is backend (pandas)."""
        if self._df is None or self._df.empty: return

        df = self._df.copy()

        self.symbol_filter_text = self.sym_input.text()
        self.sector_filter_text = self.sec_input.text()

        if self.min_price > 0: df = df[df["Price"] >= self.min_price]
        if self.max_price < 100000: df = df[df["Price"] <= self.max_price]

        if self.hide_illiquid:
            df = df[df["Latest Turnover"] >= self.illiquid_volume_threshold]

        # Symbols Filter
        sym_text = self.symbol_filter_text.strip()
        if sym_text:
            sym_list = [s.strip().upper() for s in sym_text.split(",") if s.strip()]
            if sym_list:
                if self.symbol_filter_mode == "Hide":
                    df = df[~df["Symbol"].isin(sym_list)]
                else:
                    df = df[df["Symbol"].isin(sym_list)]

        # Sectors Filter
        sec_text = self.sector_filter_text.strip()
        if sec_text:
            sec_list = [s.strip() for s in sec_text.split(",") if s.strip()]
            if sec_list:
                sec_lower = [s.lower() for s in sec_list]
                mask = df["Sector"].str.lower().isin(sec_lower)
                if self.sector_filter_mode == "Hide":
                    df = df[~mask]
                else:
                    df = df[mask]

        # Column selection
        cols_to_show = list(BASE_DISPLAY_COLS)
        if self.show_30_60: cols_to_show.append("30-60D Gini")
        if self.show_60_120: cols_to_show.append("60-120D Gini")

        df_show = df[cols_to_show].copy()
        self._df_columns = list(df_show.columns)

        # Backend sorting
        df_show = self._apply_sort(df_show)
        self._filtered_df = df_show

        if df_show.empty:
            self.status_label.setText("No data matches filters")
            self.table.clear()
            self.table.setRowCount(0)
            self.Outputs.data.send(None)
        else:
            sort_info = ""
            if self._multi_sort_cols:
                direction = "ASC" if self._sort_asc else "DESC"
                sort_info = f" | Sort: avg({', '.join(self._multi_sort_cols)}) {direction}"
            elif self._sort_col:
                direction = "ASC" if self._sort_asc else "DESC"
                sort_info = f" | Sort: {self._sort_col} {direction}"
            self.status_label.setText(f"Displaying {len(df_show)} symbols (filtered){sort_info}")
            self._populate_table(df_show)
            self.Outputs.data.send(table_from_frame(df_show))

    def _dump_selected(self):
        if not self.db:
            return
            
        selected_rows = set()
        for item in self.table.selectedItems():
            selected_rows.add(item.row())
            
        if not selected_rows:
            self.status_label.setText("No stocks selected for dumping.")
            return
            
        symbols_to_dump = []
        try:
            sym_col_idx = self._df_columns.index("Symbol")
            for row in selected_rows:
                sym_item = self.table.item(row, sym_col_idx)
                if sym_item:
                    symbols_to_dump.append(sym_item.text())
        except ValueError:
            self.status_label.setText("Symbol column not found.")
            return

        if not symbols_to_dump:
            self.status_label.setText("No symbols found in selection.")
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Data Dump",
            f"broker_dump_{datetime.now().strftime('%Y%m%d')}.csv",
            "CSV Files (*.csv)"
        )

        if not file_path:
            return

        days = self.dump_days_spin.value()
        
        trading_dates = get_trading_dates(self.db)
        valid_dates = [d for d in trading_dates if d <= self.reference_date]
        if not valid_dates:
            self.status_label.setText("No trading dates available.")
            return
            
        end_date = valid_dates[0]
        start_date_idx = min(len(valid_dates) - 1, max(0, days - 1))
        start_date = valid_dates[start_date_idx]

        self.status_label.setText(f"Dumping data for {len(symbols_to_dump)} stocks...")
        self.progressBarInit()
        self.setBlocking(True)
        self.dump_btn.setEnabled(False)
        self.scan_btn.setEnabled(False)

        future = self.executor.submit(
            self._dump_worker,
            self.db,
            symbols_to_dump,
            start_date,
            end_date,
            file_path,
            self.min_sell_units
        )
        watcher = FutureWatcher(future, parent=self)
        watcher.done.connect(self._on_dump_done)

    def _dump_worker(self, db, symbols, start_date, end_date, file_path, min_sell_units):
        broker_map = get_broker_map(db)
        
        all_dfs = []
        
        for symbol in symbols:
            df = get_trades(db, symbol, start_date, end_date)
            if df.empty:
                continue
                
            if broker_map:
                df["buyerBrokerName"] = df["buyerMemberId"].astype(str).map(broker_map).fillna("")
                df["sellerBrokerName"] = df["sellerMemberId"].astype(str).map(broker_map).fillna("")

            buy_agg = compute_broker_aggregates(df, "buy", 0)
            sell_for_holding = compute_broker_aggregates(df, "sell", 0)
            sell_for_released = compute_broker_aggregates(df, "sell", min_sell_units)
            
            def calc_net_positions(b_df, s_df):
                buy_merge = (
                    b_df[["broker_id", "broker_name", "qty", "amount"]].rename(
                        columns={"qty": "buy_qty", "amount": "buy_amount"}
                    ) if not b_df.empty else pd.DataFrame(columns=["broker_id", "broker_name", "buy_qty", "buy_amount"])
                )
                sell_merge = (
                    s_df[["broker_id", "broker_name", "qty", "amount"]].rename(
                        columns={"qty": "sell_qty", "amount": "sell_amount"}
                    ) if not s_df.empty else pd.DataFrame(columns=["broker_id", "broker_name", "sell_qty", "sell_amount"])
                )
                if buy_merge.empty and sell_merge.empty:
                    return pd.DataFrame(columns=["broker_id", "broker_name", "buy_qty", "buy_amount", "sell_qty", "sell_amount", "net_qty", "net_amount"])
                
                merged = pd.merge(buy_merge, sell_merge, on=["broker_id", "broker_name"], how="outer").fillna(0)
                merged["net_qty"] = merged["buy_qty"] - merged["sell_qty"]
                merged["net_amount"] = merged["buy_amount"] - merged["sell_amount"]
                return merged

            buy_final = compute_broker_aggregates(df, "buy", 0)
            if not buy_final.empty:
                buy_final["Symbol"] = symbol
                buy_final["Category"] = "Buy"
                all_dfs.append(buy_final)
                
            sell_final = compute_broker_aggregates(df, "sell", 0)
            if not sell_final.empty:
                sell_final["Symbol"] = symbol
                sell_final["Category"] = "Sell"
                all_dfs.append(sell_final)
                
            holding_merged = calc_net_positions(buy_agg, sell_for_holding)
            holding_agg = holding_merged[holding_merged["net_qty"] > 0].copy()
            if not holding_agg.empty:
                holding_agg["qty"] = holding_agg["net_qty"]
                holding_agg["amount"] = holding_agg["net_amount"]
                holding_agg["rate"] = (holding_agg["amount"] / holding_agg["qty"]).round(2)
                tot = holding_agg["amount"].sum()
                holding_agg["weight_pct"] = (((holding_agg["amount"] / tot) * 100).round(2) if tot > 0 else 0)
                holding_agg = holding_agg.sort_values("qty", ascending=False).reset_index(drop=True)
                holding_final = holding_agg[["broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]].copy()
                holding_final["Symbol"] = symbol
                holding_final["Category"] = "Holding"
                all_dfs.append(holding_final)
                
            released_merged = calc_net_positions(buy_agg, sell_for_released)
            released_agg = released_merged[released_merged["net_qty"] < 0].copy()
            if not released_agg.empty:
                released_agg["qty"] = -released_agg["net_qty"]
                released_agg["amount"] = -released_agg["net_amount"]
                released_agg["rate"] = (released_agg["amount"] / released_agg["qty"]).round(2)
                tot = released_agg["amount"].sum()
                released_agg["weight_pct"] = (((released_agg["amount"] / tot) * 100).round(2) if tot > 0 else 0)
                released_agg = released_agg.sort_values("qty", ascending=False).reset_index(drop=True)
                released_final = released_agg[["broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]].copy()
                released_final["Symbol"] = symbol
                released_final["Category"] = "Released"
                all_dfs.append(released_final)

        if all_dfs:
            master_df = pd.concat(all_dfs, ignore_index=True)
            cols = ["Symbol", "Category", "broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]
            master_df = master_df[[c for c in cols if c in master_df.columns]]
            master_df.to_csv(file_path, index=False)
            return True, file_path, len(symbols)
        else:
            return False, "No data found to dump.", 0

    def _on_dump_done(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        self.dump_btn.setEnabled(True)
        self.scan_btn.setEnabled(True)
        try:
            success, result, count = future.result()
            if success:
                self.status_label.setText(f"Successfully dumped data for {count} stocks to {result}")
            else:
                self.status_label.setText(f"Dump failed: {result}")
        except Exception as e:
            self.status_label.setText(f"Dump Error: {e}")

    def _apply_sort(self, df):
        """Sort dataframe by single column or averaged multi-columns."""
        if df.empty:
            return df

        if self._multi_sort_cols:
            # Multi-column sort: average the selected numeric columns, then sort
            valid_cols = [c for c in self._multi_sort_cols if c in df.columns]
            if valid_cols:
                df["_sort_avg"] = df[valid_cols].mean(axis=1)
                df = df.sort_values("_sort_avg", ascending=self._sort_asc)
                df = df.drop(columns=["_sort_avg"])
        elif self._sort_col and self._sort_col in df.columns:
            df = df.sort_values(self._sort_col, ascending=self._sort_asc)
        else:
            # Default: sort by WGD descending
            if "WGD" in df.columns:
                df = df.sort_values("WGD", ascending=False)

        return df

    def _on_header_clicked(self, logical_index):
        """Handle header clicks with modifier detection for multi-column sorting.
        
        Normal click     → single-column descending sort
        Ctrl+click       → accumulate columns, sort descending by average
        Ctrl+Shift+click → accumulate columns, sort ascending by average
        """
        if logical_index < 0 or logical_index >= len(self._df_columns):
            return

        col_name = self._df_columns[logical_index]

        # Skip non-numeric columns for sorting
        if col_name in NON_SORTABLE:
            return

        modifiers = QApplication.keyboardModifiers()
        ctrl = bool(modifiers & Qt.ControlModifier)
        shift = bool(modifiers & Qt.ShiftModifier)

        if ctrl:
            # Multi-column mode: toggle column in selection
            if col_name in self._multi_sort_cols:
                self._multi_sort_cols.remove(col_name)
            else:
                self._multi_sort_cols.append(col_name)

            if shift:
                self._sort_asc = True   # Ctrl+Shift = ascending
            else:
                self._sort_asc = False  # Ctrl only = descending

            self._sort_col = None
        else:
            # Normal click: single-column descending sort, clear multi-select
            self._multi_sort_cols = []
            if self._sort_col == col_name:
                # Toggle direction on repeated click
                self._sort_asc = not self._sort_asc
            else:
                self._sort_col = col_name
                self._sort_asc = False

        self._refresh_view()

    def _populate_table(self, df):
        self.table.setSortingEnabled(False)
        self.table.clear()

        cols = list(df.columns)
        self.table.setColumnCount(len(cols))
        self.table.setRowCount(len(df))

        # Build header labels with sort indicators
        active_sort_cols = set(self._multi_sort_cols) if self._multi_sort_cols else set()
        single_sort = self._sort_col if not self._multi_sort_cols else None
        arrow = " ▲" if self._sort_asc else " ▼"

        header_labels = []
        for col in cols:
            if col in active_sort_cols:
                header_labels.append(f"★ {col}{arrow}")
            elif col == single_sort:
                header_labels.append(f"{col}{arrow}")
            else:
                header_labels.append(col)
        self.table.setHorizontalHeaderLabels(header_labels)

        # Bold the headers of active sort columns
        header = self.table.horizontalHeader()
        bold_font = QFont("Segoe UI", 10)
        bold_font.setBold(True)
        normal_font = QFont("Segoe UI", 10)
        for j, col in enumerate(cols):
            item = self.table.horizontalHeaderItem(j)
            if item:
                if col in active_sort_cols or col == single_sort:
                    item.setFont(bold_font)
                    item.setForeground(QColor("#1565c0"))
                else:
                    item.setFont(normal_font)

        for i, (_, row) in enumerate(df.iterrows()):
            for j, col in enumerate(cols):
                val = row[col]
                try:
                    if pd.isna(val) or val == "": text = ""
                    elif "Gini" in col or col == "WGD" or col == "Trend Slope": text = f"{float(val):.4f}"
                    elif col == "Price": text = f"{float(val):,.2f}"
                    else: text = str(val)
                except:
                    text = str(val) if val is not None else ""

                item = QTableWidgetItem(text)
                if col not in ["Symbol", "Sector"]:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                if ("Gini" in col or col == "Trend Slope") and isinstance(val, (int, float)) and not pd.isna(val):
                    if val > 0: item.setForeground(QColor("#388e3c"))
                    elif val < 0: item.setForeground(QColor("#d32f2f"))
                elif col == "WGD" and isinstance(val, (int, float)) and not pd.isna(val):
                    if val > 0.1:
                        item.setForeground(QColor("#1b5e20"))
                        font = QFont("Segoe UI", 12)
                        font.setBold(True)
                        item.setFont(font)
                    elif val > 0: item.setForeground(QColor("#388e3c"))
                    elif val < -0.1: item.setForeground(QColor("#b71c1c"))
                    elif val < 0: item.setForeground(QColor("#d32f2f"))

                self.table.setItem(i, j, item)

        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

    def onDeleteWidget(self):
        self.executor.shutdown(wait=True)
        super().onDeleteWidget()
