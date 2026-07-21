import numpy as np
import pandas as pd
from datetime import datetime
from typing import Optional, List

from AnyQt.QtWidgets import (
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
    QLabel,
    QFrame,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
    QSpinBox,
    QCheckBox,
    QGroupBox,
    QComboBox,
    QLineEdit,
    QDateEdit,
    QCompleter,
)
from AnyQt.QtCore import Qt, QDate, QTimer
from AnyQt.QtGui import QFont, QColor, QBrush

from orangewidget.widget import OWBaseWidget, Input, Output
from orangewidget.settings import Setting
from Orange.widgets import gui
from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame
from orangecontrib.nepse.utils.duckdb_helpers import (
    get_trades,
    get_broker_map,
    get_symbols,
    get_date_range,
    get_trading_dates,
)
from Orange.widgets.utils.concurrent import ThreadExecutor, FutureWatcher


STYLE_STATS_BOX = """
    QFrame#statsFrame {
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                                    stop:0 #1e3c72, stop:1 #2a5298);
        border-radius: 8px;
    }
"""

STYLE_STATS_LABEL = "color: rgba(255,255,255,0.7); font-size: 10px; font-weight: 500;"
STYLE_STATS_VALUE = "color: white; font-size: 16px; font-weight: 700;"

STYLE_INPUT = """
    QLineEdit, QComboBox {
        font-family: 'Segoe UI', sans-serif;
        font-size: 13px;
        padding: 8px 12px;
        border: 2px solid #e0e0e0;
        border-radius: 6px;
        background: white;
    }
    QLineEdit:focus, QComboBox:focus {
        border-color: #1976d2;
    }
"""

STYLE_DATE = """
    QDateEdit {
        font-family: 'Segoe UI', sans-serif;
        font-size: 12px;
        padding: 6px 10px;
        border: 1px solid #dee2e6;
        border-radius: 4px;
        background: white;
    }
"""

STYLE_GINI_BOX = """
    QGroupBox {
        font-weight: 600;
        font-size: 12px;
        border: 1px solid #e0e0e0;
        border-radius: 6px;
        margin-top: 12px;
        padding-top: 8px;
    }
    QGroupBox::title {
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 6px;
    }
"""

STYLE_TABLE_BUY = """
    QTableWidget {
        font-family: 'Consolas', 'Monaco', monospace;
        font-size: 11px;
        border: none;
        gridline-color: #e8f5e9;
        selection-background-color: #c8e6c9;
    }
    QTableWidget::item {
        padding: 6px 10px;
        border-bottom: 1px solid #e8f5e9;
    }
    QHeaderView::section {
        background: #43a047;
        color: white;
        font-weight: 600;
        font-size: 11px;
        padding: 8px 10px;
        border: none;
    }
"""

STYLE_TABLE_SELL = """
    QTableWidget {
        font-family: 'Consolas', 'Monaco', monospace;
        font-size: 11px;
        border: none;
        gridline-color: #ffebee;
        selection-background-color: #ffcdd2;
    }
    QTableWidget::item {
        padding: 6px 10px;
        border-bottom: 1px solid #ffebee;
    }
    QHeaderView::section {
        background: #e53935;
        color: white;
        font-weight: 600;
        font-size: 11px;
        padding: 8px 10px;
        border: none;
    }
"""

STYLE_TABLE_CONTAINER = """
    QFrame {
        background: white;
        border: 1px solid #e0e0e0;
        border-radius: 6px;
    }
"""


def compute_gini(values):
    """Gini coefficient: 0 = perfect equality, 1 = perfect inequality."""
    v = np.array(values, dtype=float)
    v = v[v > 0]
    if len(v) == 0:
        return 0.0
    v = np.sort(v)
    n = len(v)
    cumsum = np.cumsum(v)
    return float(
        (2 * np.sum((np.arange(1, n + 1)) * v) - (n + 1) * cumsum[-1])
        / (n * cumsum[-1])
    )


def compute_broker_aggregates(df: pd.DataFrame, side: str, min_qty: int = 0):
    if df.empty:
        return pd.DataFrame()

    df = df.copy()

    for col in ["contractQuantity", "contractRate", "contractAmount"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    if min_qty > 0:
        df = df[df["contractQuantity"] > min_qty]

    if df.empty:
        return pd.DataFrame()

    id_col = "buyerMemberId" if side == "buy" else "sellerMemberId"
    name_col = "buyerBrokerName" if side == "buy" else "sellerBrokerName"
    name_col = name_col if name_col in df.columns else None

    if id_col not in df.columns:
        return pd.DataFrame()

    df[id_col] = pd.to_numeric(df[id_col], errors="coerce")

    agg = (
        df.groupby(id_col)
        .agg({"contractQuantity": "sum", "contractAmount": "sum"})
        .reset_index()
    )

    agg.columns = ["broker_id", "qty", "amount"]
    agg["rate"] = (agg["amount"] / agg["qty"]).round(2)

    total_amount = agg["amount"].sum()
    agg["weight_pct"] = (
        ((agg["amount"] / total_amount) * 100).round(2) if total_amount > 0 else 0
    )

    if name_col and name_col in df.columns:
        name_map = df.drop_duplicates(id_col).set_index(id_col)[name_col].to_dict()
        agg["broker_name"] = agg["broker_id"].map(name_map).fillna("")
    else:
        agg["broker_name"] = ""

    agg = agg.sort_values("amount", ascending=False).reset_index(drop=True)
    agg["broker_id"] = agg["broker_id"].astype(int).astype(str)

    return agg[["broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]]


def compute_gini_metrics(df: pd.DataFrame, min_sell_units: int = 0, top_pct: int = 100):
    if df.empty:
        return {}

    df = df.copy()
    for col in ["contractQuantity", "buyerMemberId", "sellerMemberId"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    buy = df.groupby("buyerMemberId")["contractQuantity"].sum()

    sell_df = df[df["contractQuantity"] > min_sell_units] if min_sell_units > 0 else df
    sell = sell_df.groupby("sellerMemberId")["contractQuantity"].sum()

    def top_filter(series, pct):
        if series is None or len(series) == 0:
            return series
        if pct >= 100:
            return series
        threshold = np.percentile(series.values, 100 - pct)
        return series[series >= threshold]

    buy_f = top_filter(buy, top_pct)
    sell_f = top_filter(sell, top_pct)

    gini_buy = compute_gini(buy_f.values) if len(buy_f) > 1 else 0.0
    gini_sell = compute_gini(sell_f.values) if len(sell_f) > 1 else 0.0

    return {
        "gini_buy": round(gini_buy, 4),
        "gini_sell": round(gini_sell, 4),
        "gini_avg": round((gini_buy + gini_sell) / 2, 4),
        "n_buy_brokers": len(buy_f),
        "n_sell_brokers": len(sell_f),
    }


class OWAnalysis(OWBaseWidget):
    name = "Analysis"
    description = "Standalone broker concentration analysis with symbol/date controls"
    icon = "icons/analysis.svg"
    priority = 30
    keywords = ["nepse", "analysis", "gini", "broker", "holdings", "concentration"]
    category = "NEPSE"
    want_main_area = True
    resizing_enabled = True

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    class Outputs:
        buy_data = Output("Buy Data", Table)
        sell_data = Output("Sell Data", Table)
        holding_data = Output("Holding Data", Table)
        released_data = Output("Released Data", Table)

    # Settings
    symbol: str = Setting("", schema_only=True)
    start_date: str = Setting("", schema_only=True)
    end_date: str = Setting("", schema_only=True)
    min_trade_qty: int = Setting(0, schema_only=True)
    min_sell_units: int = Setting(10, schema_only=True)
    top_pct: int = Setting(100, schema_only=True)
    show_gini: bool = Setting(True, schema_only=True)
    show_broker_names: bool = Setting(True, schema_only=True)
    rows_to_show: int = Setting(50, schema_only=True)
    include_broker_names: bool = Setting(True, schema_only=True)

    def __init__(self):
        super().__init__()

        today = datetime.now().strftime("%Y-%m-%d")
        if not self.start_date:
            self.start_date = "2025-01-01"
        if not self.end_date:
            self.end_date = today

        self.db = None
        self.symbols: List[str] = []
        self._df: Optional[pd.DataFrame] = None
        self._buy_agg: Optional[pd.DataFrame] = None
        self._sell_agg: Optional[pd.DataFrame] = None
        self._holding_agg: Optional[pd.DataFrame] = None
        self._released_agg: Optional[pd.DataFrame] = None
        self._gini_metrics: dict = {}
        self.executor = ThreadExecutor(parent=self)

        self.debounce_timer = QTimer(self)
        self.debounce_timer.setSingleShot(True)
        self.debounce_timer.setInterval(500)
        self.debounce_timer.timeout.connect(self._compute)

        self._build_control_area()
        self._build_main_area()

    def _build_control_area(self):
        # Connection Status
        conn_box = gui.widgetBox(self.controlArea, "Connection")
        self.conn_label = QLabel("Connect DuckDB Manager")
        self.conn_label.setStyleSheet("color: #666; font-size: 11px; padding: 4px;")
        conn_box.layout().addWidget(self.conn_label)

        # Symbol Input
        symbol_box = gui.widgetBox(self.controlArea, "Symbol")
        self.symbol_input = QLineEdit()
        self.symbol_input.setPlaceholderText("Type symbol (e.g., NABIL, NICA)...")
        self.symbol_input.setStyleSheet(STYLE_INPUT)
        self.symbol_input.textChanged.connect(self._on_symbol_changed)
        self.symbol_input.returnPressed.connect(self._compute)
        symbol_box.layout().addWidget(self.symbol_input)

        self.symbol_completer = QCompleter([])
        self.symbol_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.symbol_completer.setFilterMode(Qt.MatchContains)
        self.symbol_input.setCompleter(self.symbol_completer)

        # Date Range
        date_box = gui.widgetBox(self.controlArea, "Date Range")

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

        btns = []
        for i, (days, label) in enumerate(btn_defs):
            parent = quick_dates1 if i < 5 else quick_dates2
            btn = gui.button(
                parent, self, label, callback=lambda _, d=days: self._set_quick_date(d)
            )
            btns.append(btn)

        for btn in btns:
            btn.setStyleSheet("""
                QPushButton { background: #e0e0e0; color: #333; border-radius: 4px; padding: 4px; font-weight: bold; min-width: 28px; }
                QPushButton:hover { background: #bdbdbd; }
            """)

        start_row = gui.hBox(date_box)
        start_lbl = QLabel("From:")
        start_lbl.setFixedWidth(40)
        start_row.layout().addWidget(start_lbl)

        self.start_edit = QDateEdit()
        self.start_edit.setStyleSheet(STYLE_DATE)
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDate(QDate.fromString(self.start_date, "yyyy-MM-dd"))
        self.start_edit.dateChanged.connect(self._on_start_date_changed)
        start_row.layout().addWidget(self.start_edit)

        end_row = gui.hBox(date_box)
        end_lbl = QLabel("To:")
        end_lbl.setFixedWidth(40)
        end_row.layout().addWidget(end_lbl)

        self.end_edit = QDateEdit()
        self.end_edit.setStyleSheet(STYLE_DATE)
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDate(QDate.fromString(self.end_date, "yyyy-MM-dd"))
        self.end_edit.dateChanged.connect(self._on_end_date_changed)
        end_row.layout().addWidget(self.end_edit)

        # Gini Analysis
        gini_box = gui.widgetBox(self.controlArea, "Gini Analysis")
        gini_box.setStyleSheet(STYLE_GINI_BOX)

        gui.checkBox(
            gini_box,
            self,
            "show_gini",
            "Show Gini metrics",
            callback=self._on_settings_changed,
        )

        row1 = gui.hBox(gini_box)
        gui.label(row1, self, "Min sell units:")
        self.sell_spin = QSpinBox()
        self.sell_spin.setRange(0, 10000)
        self.sell_spin.setValue(self.min_sell_units)
        self.sell_spin.setToolTip(
            "Sell transactions with qty ≤ this are excluded from sell-side Gini.\n"
            "Buy side always included (retail exit filter)."
        )
        self.sell_spin.valueChanged.connect(self._on_sell_units_changed)
        row1.layout().addWidget(self.sell_spin)
        row1.layout().addStretch()

        row2 = gui.hBox(gini_box)
        gui.label(row2, self, "Top %% brokers:")
        self.pct_spin = QSpinBox()
        self.pct_spin.setRange(1, 100)
        self.pct_spin.setValue(self.top_pct)
        self.pct_spin.setSuffix("%")
        self.pct_spin.valueChanged.connect(self._on_top_pct_changed)
        row2.layout().addWidget(self.pct_spin)
        row2.layout().addStretch()

        # Table Options
        table_box = gui.widgetBox(self.controlArea, "Table Options")

        row3 = gui.hBox(table_box)
        gui.label(row3, self, "Min trade qty:")
        self.qty_spin = QSpinBox()
        self.qty_spin.setRange(0, 100000)
        self.qty_spin.setValue(self.min_trade_qty)
        self.qty_spin.valueChanged.connect(self._on_min_qty_changed)
        row3.layout().addWidget(self.qty_spin)
        row3.layout().addStretch()

        row4 = gui.hBox(table_box)
        gui.label(row4, self, "Show rows:")
        self.rows_combo = QComboBox()
        self.rows_combo.addItems(["10", "25", "50", "100", "All"])
        self.rows_combo.setCurrentText(
            str(self.rows_to_show) if self.rows_to_show <= 100 else "All"
        )
        self.rows_combo.currentTextChanged.connect(self._on_rows_changed)
        row4.layout().addWidget(self.rows_combo)
        row4.layout().addStretch()

        gui.checkBox(
            table_box,
            self,
            "show_broker_names",
            "Show broker names",
            callback=self._on_settings_changed,
        )

        gui.checkBox(
            table_box, self, "include_broker_names", "Include broker names in data"
        )

        # Analyze Button
        self.compute_btn = gui.button(
            self.controlArea, self, "Analyze", callback=self._compute, autoDefault=False
        )
        self.compute_btn.setMinimumHeight(40)
        self.compute_btn.setEnabled(False)
        self.compute_btn.setStyleSheet("""
            QPushButton {
                background: #1976d2;
                color: white;
                font-weight: 600;
                font-size: 13px;
                border: none;
                border-radius: 6px;
            }
            QPushButton:hover { background: #1565c0; }
            QPushButton:disabled { background: #bdbdbd; }
        """)

        gui.rubber(self.controlArea)

        self.status_label = gui.label(self.controlArea, self, "Connect to database")
        self.status_label.setStyleSheet("color: #666; font-size: 11px; padding: 8px;")

    def _create_table_section(self, title, color):
        container = QFrame()
        container.setStyleSheet(STYLE_TABLE_CONTAINER)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        lbl = QLabel(title)
        lbl.setStyleSheet(f"""
            QLabel {{
                background: {color};
                color: white;
                font-weight: 600;
                font-size: 13px;
                padding: 8px 12px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }}
        """)
        layout.addWidget(lbl)

        table = QTableWidget()
        if color == "#43a047":
            table.setStyleSheet(STYLE_TABLE_BUY)
        else:
            table.setStyleSheet(STYLE_TABLE_SELL)

        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.setSortingEnabled(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.verticalHeader().setVisible(False)
        layout.addWidget(table)

        return container, table

    def _build_main_area(self):
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(12)

        self.stats_frame = QFrame()
        self.stats_frame.setObjectName("statsFrame")
        self.stats_frame.setStyleSheet(STYLE_STATS_BOX)
        self.stats_frame.setMinimumHeight(90)

        stats_layout = QHBoxLayout(self.stats_frame)
        stats_layout.setContentsMargins(20, 12, 20, 12)
        stats_layout.setSpacing(32)

        self.stat_widgets = {}
        stat_items = [
            ("symbol", "SYMBOL"),
            ("trades", "TRADES"),
            ("volume", "VOLUME"),
            ("turnover", "TURNOVER"),
            ("gini_buy", "GINI BUY"),
            ("gini_sell", "GINI SELL"),
        ]

        for key, label in stat_items:
            container = QVBoxLayout()
            container.setSpacing(2)

            lbl = QLabel(label)
            lbl.setStyleSheet(STYLE_STATS_LABEL)

            val = QLabel("—")
            val.setStyleSheet(STYLE_STATS_VALUE)

            container.addWidget(lbl)
            container.addWidget(val)
            stats_layout.addLayout(container)

            self.stat_widgets[key] = val

        stats_layout.addStretch()
        main_layout.addWidget(self.stats_frame)

        self.main_splitter = QSplitter(Qt.Vertical)
        self.main_splitter.setHandleWidth(8)
        self.main_splitter.setStyleSheet("""
            QSplitter::handle {
                background: #e0e0e0;
                border-radius: 4px;
            }
        """)

        # Top half (Buy / Sell)
        self.top_splitter = QSplitter(Qt.Horizontal)
        self.top_splitter.setHandleWidth(8)
        self.top_splitter.setStyleSheet(
            "QSplitter::handle { background: transparent; }"
        )

        buy_container, self.buy_table = self._create_table_section(
            "BUY (Accumulation)", "#43a047"
        )
        sell_container, self.sell_table = self._create_table_section(
            "SELL (Distribution)", "#e53935"
        )

        self.top_splitter.addWidget(buy_container)
        self.top_splitter.addWidget(sell_container)
        self.top_splitter.setSizes([500, 500])

        # Bottom half (Holding / Released)
        self.bottom_splitter = QSplitter(Qt.Horizontal)
        self.bottom_splitter.setHandleWidth(8)
        self.bottom_splitter.setStyleSheet(
            "QSplitter::handle { background: transparent; }"
        )

        holding_container, self.holding_table = self._create_table_section(
            "HOLDING (Net Buy)", "#43a047"
        )
        released_container, self.released_table = self._create_table_section(
            "RELEASED (Net Sell)", "#e53935"
        )

        self.bottom_splitter.addWidget(holding_container)
        self.bottom_splitter.addWidget(released_container)
        self.bottom_splitter.setSizes([500, 500])

        self.main_splitter.addWidget(self.top_splitter)
        self.main_splitter.addWidget(self.bottom_splitter)
        self.main_splitter.setSizes([400, 400])

        main_layout.addWidget(self.main_splitter, 1)

        central = QWidget()
        central.setLayout(main_layout)
        self.mainArea.layout().addWidget(central)

    @Inputs.db_connection
    def set_db_connection(self, connection):
        if connection is None:
            self.db = None
            self.symbols = []
            self.conn_label.setText("No connection")
            self.conn_label.setStyleSheet(
                "color: #f57c00; font-size: 11px; padding: 4px;"
            )
            self.compute_btn.setEnabled(False)
            self.symbol_completer.setModel(None)
            self._clear_all()
            return

        self.db = connection
        self.conn_label.setText("Connected")
        self.conn_label.setStyleSheet("color: #388e3c; font-size: 11px; padding: 4px;")
        self._load_symbols()

    def _load_symbols(self):
        if not self.db:
            return

        self.status_label.setText("Loading symbols...")

        future = self.executor.submit(get_symbols, self.db)
        watcher = FutureWatcher(future, parent=self)
        watcher.done.connect(self._on_symbols_loaded)

    def _on_symbols_loaded(self, future):
        try:
            self.symbols = future.result()

            from AnyQt.QtCore import QStringListModel

            model = QStringListModel(self.symbols)
            self.symbol_completer.setModel(model)

            self.status_label.setText(
                f"{len(self.symbols)} symbols available. Type to search."
            )

            if self.symbol and self.symbol in self.symbols:
                self.symbol_input.setText(self.symbol)
                self._update_date_range()

        except Exception as e:
            self.status_label.setText(f"Error loading symbols: {e}")

    def _on_symbol_changed(self, text):
        self.symbol = text.upper().strip()

        is_valid = self.symbol in self.symbols
        self.compute_btn.setEnabled(is_valid and self.db is not None)

        if is_valid:
            self._update_date_range()
            self.debounce_timer.start()

    def _on_start_date_changed(self, d):
        self.start_date = d.toString("yyyy-MM-dd")
        if self.symbol in self.symbols:
            self.debounce_timer.start()

    def _on_end_date_changed(self, d):
        self.end_date = d.toString("yyyy-MM-dd")
        if self.symbol in self.symbols:
            self.debounce_timer.start()

    def _set_quick_date(self, days):
        if not self.db or not self.symbol:
            return

        trading_dates = get_trading_dates(self.db, self.symbol)
        if not trading_dates:
            return

        self.end_edit.blockSignals(True)
        self.start_edit.blockSignals(True)

        latest_date = trading_dates[0]
        self.end_edit.setDate(QDate.fromString(latest_date, "yyyy-MM-dd"))
        self.end_date = latest_date

        if days is not None:
            target_idx = min(max(0, days - 1), len(trading_dates) - 1)
            start_date_str = trading_dates[target_idx]
            self.start_edit.setDate(QDate.fromString(start_date_str, "yyyy-MM-dd"))
        else:
            start_date_str = trading_dates[-1]  # oldest trading date
            self.start_edit.setDate(QDate.fromString(start_date_str, "yyyy-MM-dd"))

        self.start_date = self.start_edit.date().toString("yyyy-MM-dd")

        self.end_edit.blockSignals(False)
        self.start_edit.blockSignals(False)

        if self.symbol in self.symbols:
            self.debounce_timer.start()

    def _update_date_range(self):
        if not self.symbol or not self.db:
            return

        future = self.executor.submit(get_date_range, self.db, self.symbol)
        watcher = FutureWatcher(future, parent=self)
        watcher.done.connect(self._on_date_range_loaded)

    def _on_date_range_loaded(self, future):
        try:
            min_date, max_date = future.result()

            self.start_edit.setMinimumDate(QDate.fromString(min_date, "yyyy-MM-dd"))
            self.start_edit.setMaximumDate(QDate.fromString(max_date, "yyyy-MM-dd"))
            self.end_edit.setMinimumDate(QDate.fromString(min_date, "yyyy-MM-dd"))
            self.end_edit.setMaximumDate(QDate.fromString(max_date, "yyyy-MM-dd"))

            if self.start_date < min_date:
                self.start_date = min_date
                self.start_edit.setDate(QDate.fromString(min_date, "yyyy-MM-dd"))
            if self.end_date > max_date:
                self.end_date = max_date
                self.end_edit.setDate(QDate.fromString(max_date, "yyyy-MM-dd"))

            self.status_label.setText(f"Data available: {min_date} to {max_date}")

        except Exception:
            pass

    def _on_sell_units_changed(self, value):
        self.min_sell_units = value
        if self._buy_agg is not None:
            self._compute()

    def _on_top_pct_changed(self, value):
        self.top_pct = value
        if self._buy_agg is not None:
            self._compute()

    def _on_min_qty_changed(self, value):
        self.min_trade_qty = value
        if self._buy_agg is not None:
            self._compute()

    def _on_rows_changed(self, text):
        if text == "All":
            self.rows_to_show = 9999
        else:
            self.rows_to_show = int(text)
        if getattr(self, "_buy_agg", None) is not None:
            self._update_tables()

    def _on_settings_changed(self):
        if self._buy_agg is not None:
            self._update_tables()

    def _compute(self):
        if not self.db or not self.symbol:
            return

        self.compute_btn.setEnabled(False)
        self.status_label.setText(f"Analyzing {self.symbol}...")
        self.progressBarInit()
        self.setBlocking(True)

        try:
            future = self.executor.submit(
                self._compute_worker,
                self.db,
                self.symbol,
                self.start_date,
                self.end_date,
                self.min_trade_qty,
                self.min_sell_units,
                self.top_pct,
                self.include_broker_names,
            )
            watcher = FutureWatcher(future, parent=self)
            watcher.done.connect(self._on_computed)
        except Exception as e:
            self.progressBarFinished()
            self.setBlocking(False)
            self.compute_btn.setEnabled(True)
            self.status_label.setText(f"Error: {e}")
            self._clear_all()

    def _compute_worker(
        self,
        db,
        symbol,
        start_date,
        end_date,
        min_qty,
        min_sell_units,
        top_pct,
        include_broker_names,
    ):
        df = get_trades(db, symbol, start_date, end_date)

        if df.empty:
            return (
                {},
                {},
                {"trades": 0, "volume": 0, "turnover": 0},
            )

        if include_broker_names:
            broker_map = get_broker_map(db)
            if broker_map:
                df["buyerBrokerName"] = (
                    df["buyerMemberId"].astype(str).map(broker_map).fillna("")
                )
                df["sellerBrokerName"] = (
                    df["sellerMemberId"].astype(str).map(broker_map).fillna("")
                )

        buy_agg = compute_broker_aggregates(df, "buy", min_qty)
        sell_agg = compute_broker_aggregates(df, "sell", min_qty)

        buy_for_net = compute_broker_aggregates(df, "buy", 0)
        sell_for_holding = compute_broker_aggregates(df, "sell", 0)
        sell_for_released = compute_broker_aggregates(df, "sell", min_sell_units)

        def calc_net_positions(buy_df, sell_df):
            buy_merge = (
                buy_df[["broker_id", "broker_name", "qty", "amount"]].rename(
                    columns={"qty": "buy_qty", "amount": "buy_amount"}
                )
                if not buy_df.empty
                else pd.DataFrame(
                    columns=["broker_id", "broker_name", "buy_qty", "buy_amount"]
                )
            )
            sell_merge = (
                sell_df[["broker_id", "broker_name", "qty", "amount"]].rename(
                    columns={"qty": "sell_qty", "amount": "sell_amount"}
                )
                if not sell_df.empty
                else pd.DataFrame(
                    columns=["broker_id", "broker_name", "sell_qty", "sell_amount"]
                )
            )

            if buy_merge.empty and sell_merge.empty:
                return pd.DataFrame(
                    columns=[
                        "broker_id",
                        "broker_name",
                        "buy_qty",
                        "buy_amount",
                        "sell_qty",
                        "sell_amount",
                        "net_qty",
                        "net_amount",
                    ]
                )

            merged = pd.merge(
                buy_merge, sell_merge, on=["broker_id", "broker_name"], how="outer"
            ).fillna(0)
            merged["net_qty"] = merged["buy_qty"] - merged["sell_qty"]
            merged["net_amount"] = merged["buy_amount"] - merged["sell_amount"]
            return merged

        holding_merged = calc_net_positions(buy_for_net, sell_for_holding)
        holding_agg = holding_merged[holding_merged["net_qty"] > 0].copy()
        if not holding_agg.empty:
            holding_agg["qty"] = holding_agg["net_qty"]
            holding_agg["amount"] = holding_agg["net_amount"]
            holding_agg["rate"] = (holding_agg["amount"] / holding_agg["qty"]).round(2)
            tot = holding_agg["amount"].sum()
            holding_agg["weight_pct"] = (
                ((holding_agg["amount"] / tot) * 100).round(2) if tot > 0 else 0
            )
            holding_agg = holding_agg.sort_values("qty", ascending=False).reset_index(
                drop=True
            )
            holding_agg = holding_agg[
                ["broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]
            ]

        released_merged = calc_net_positions(buy_for_net, sell_for_released)
        released_agg = released_merged[released_merged["net_qty"] < 0].copy()
        if not released_agg.empty:
            released_agg["qty"] = -released_agg["net_qty"]
            released_agg["amount"] = -released_agg["net_amount"]
            released_agg["rate"] = (released_agg["amount"] / released_agg["qty"]).round(
                2
            )
            tot = released_agg["amount"].sum()
            released_agg["weight_pct"] = (
                ((released_agg["amount"] / tot) * 100).round(2) if tot > 0 else 0
            )
            released_agg = released_agg.sort_values("qty", ascending=False).reset_index(
                drop=True
            )
            released_agg = released_agg[
                ["broker_id", "broker_name", "qty", "rate", "amount", "weight_pct"]
            ]

        gini = compute_gini_metrics(df, min_sell_units, top_pct)

        stats = {
            "trades": len(df),
            "volume": int(df["contractQuantity"].sum())
            if "contractQuantity" in df.columns
            else 0,
            "turnover": df["contractAmount"].sum()
            if "contractAmount" in df.columns
            else 0,
        }

        return (
            {
                "buy": buy_agg,
                "sell": sell_agg,
                "holding": holding_agg,
                "released": released_agg,
            },
            gini,
            stats,
        )

    def _on_computed(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        self.compute_btn.setEnabled(True)

        try:
            self._metrics, self._gini_metrics, stats = future.result()
            self._buy_agg = self._metrics["buy"]
            self._sell_agg = self._metrics["sell"]
            self._holding_agg = self._metrics["holding"]
            self._released_agg = self._metrics["released"]

            self.stat_widgets["symbol"].setText(self.symbol)
            self.stat_widgets["trades"].setText(f"{stats['trades']:,}")
            self.stat_widgets["volume"].setText(f"{stats['volume']:,}")

            turnover = stats["turnover"]
            if turnover >= 1e9:
                self.stat_widgets["turnover"].setText(f"Rs {turnover / 1e9:.2f}B")
            elif turnover >= 1e6:
                self.stat_widgets["turnover"].setText(f"Rs {turnover / 1e6:.1f}M")
            else:
                self.stat_widgets["turnover"].setText(f"Rs {turnover:,.0f}")

            if self.show_gini:
                self.stat_widgets["gini_buy"].setText(
                    f"{self._gini_metrics.get('gini_buy', 0):.4f}"
                )
                self.stat_widgets["gini_sell"].setText(
                    f"{self._gini_metrics.get('gini_sell', 0):.4f}"
                )
            else:
                self.stat_widgets["gini_buy"].setText("—")
                self.stat_widgets["gini_sell"].setText("—")

            self._update_tables()
            self._send_outputs()

            n_buy = len(self._buy_agg) if self._buy_agg is not None else 0
            n_sell = len(self._sell_agg) if self._sell_agg is not None else 0
            self.status_label.setText(f"{n_buy} buyers, {n_sell} sellers")

        except Exception as e:
            self.status_label.setText(f"Error: {e}")
            self._clear_all()

    def _update_tables(self):
        self._populate_table(
            self.buy_table, getattr(self, "_buy_agg", None), is_buy=True
        )
        self._populate_table(
            self.sell_table, getattr(self, "_sell_agg", None), is_buy=False
        )
        self._populate_table(
            self.holding_table, getattr(self, "_holding_agg", None), is_buy=True
        )
        self._populate_table(
            self.released_table, getattr(self, "_released_agg", None), is_buy=False
        )

    def _populate_table(
        self, table: QTableWidget, df: Optional[pd.DataFrame], is_buy: bool
    ):
        table.setSortingEnabled(False)
        table.clear()

        if df is None or df.empty:
            table.setRowCount(0)
            table.setColumnCount(0)
            return

        display_df = df.head(self.rows_to_show) if self.rows_to_show < len(df) else df

        if self.show_broker_names:
            columns = ["Broker", "Name", "Qty", "Avg Rate", "Amount", "Weight %"]
            col_keys = [
                "broker_id",
                "broker_name",
                "qty",
                "rate",
                "amount",
                "weight_pct",
            ]
        else:
            columns = ["Broker", "Qty", "Avg Rate", "Amount", "Weight %"]
            col_keys = ["broker_id", "qty", "rate", "amount", "weight_pct"]

        table.setRowCount(len(display_df))
        table.setColumnCount(len(columns))
        table.setHorizontalHeaderLabels(columns)

        accent_color = QColor("#e8f5e9") if is_buy else QColor("#ffebee")

        for i, (_, row) in enumerate(display_df.iterrows()):
            for j, key in enumerate(col_keys):
                val = row.get(key, "")

                try:
                    if pd.isna(val) or val == "" or val is None:
                        text = ""
                    elif key == "qty":
                        text = f"{int(float(val)):,}"
                    elif key == "rate":
                        text = f"{float(val):,.2f}"
                    elif key == "amount":
                        text = f"{int(float(val)):,}"
                    elif key == "weight_pct":
                        text = f"{float(val):.2f}%"
                    else:
                        text = str(val)
                except (ValueError, TypeError):
                    text = str(val) if val is not None else ""

                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                if i % 2 == 1:
                    item.setBackground(accent_color)

                table.setItem(i, j, item)

        table.setSortingEnabled(True)

    def _send_outputs(self):
        try:
            buy_df = getattr(self, "_buy_agg", None)
            sell_df = getattr(self, "_sell_agg", None)
            holding_df = getattr(self, "_holding_agg", None)
            released_df = getattr(self, "_released_agg", None)

            self.Outputs.buy_data.send(
                table_from_frame(buy_df)
                if buy_df is not None and not buy_df.empty
                else None
            )
            self.Outputs.sell_data.send(
                table_from_frame(sell_df)
                if sell_df is not None and not sell_df.empty
                else None
            )
            self.Outputs.holding_data.send(
                table_from_frame(holding_df)
                if holding_df is not None and not holding_df.empty
                else None
            )
            self.Outputs.released_data.send(
                table_from_frame(released_df)
                if released_df is not None and not released_df.empty
                else None
            )

        except Exception as e:
            self.status_label.setText(f"Output error: {e}")

    def _clear_all(self):
        for widget in self.stat_widgets.values():
            widget.setText("—")

        self.buy_table.clear()
        self.buy_table.setRowCount(0)
        self.sell_table.clear()
        self.sell_table.setRowCount(0)
        self.holding_table.clear()
        self.holding_table.setRowCount(0)
        self.released_table.clear()
        self.released_table.setRowCount(0)

        self._buy_agg = None
        self._sell_agg = None
        self._holding_agg = None
        self._released_agg = None
        self._gini_metrics = {}

        self.Outputs.buy_data.send(None)
        self.Outputs.sell_data.send(None)
        self.Outputs.holding_data.send(None)
        self.Outputs.released_data.send(None)

    def onDeleteWidget(self):
        self.executor.shutdown(wait=True)
        super().onDeleteWidget()
