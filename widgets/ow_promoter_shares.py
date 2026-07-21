import pandas as pd
from datetime import datetime

from AnyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QComboBox,
    QTabWidget,
    QTableView,
    QHeaderView,
    QPushButton,
)
from AnyQt.QtCore import Qt, QAbstractTableModel, QModelIndex

from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame
from orangewidget.widget import OWBaseWidget, Input, Output
from Orange.widgets.settings import Setting

from orangecontrib.nepse.utils.duckdb_helpers import (
    DuckDBConnection,
    get_sectors,
)


class PandasTableModel(QAbstractTableModel):
    def __init__(self, data=pd.DataFrame()):
        super().__init__()
        self._data = data

    def set_data(self, data):
        self.beginResetModel()
        self._data = data
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return len(self._data)

    def columnCount(self, parent=QModelIndex()):
        return len(self._data.columns) if not self._data.empty else 0

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.DisplayRole:
            val = self._data.iloc[index.row(), index.column()]
            if pd.isna(val):
                return ""
            if isinstance(val, (int, float)):
                return f"{val:.2f}" if isinstance(val, float) else str(val)
            return str(val)
        return None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return str(self._data.columns[section])
        if orientation == Qt.Vertical and role == Qt.DisplayRole:
            return str(self._data.index[section])
        return None


class OWPromoterShares(OWBaseWidget):
    name = "Lockin Status"
    description = "Displays Locked / Unlocked promoter share tables using NEPSE stock data"
    icon = "icons/lockin.svg"
    priority = 90

    want_main_area = False

    class Inputs:
        db_connection = Input("DuckDB Connection", DuckDBConnection)

    class Outputs:
        unlocked_data = Output("Unlocked Stocks", Table)
        locked_data = Output("Locked Stocks", Table)
        all_data = Output("All Stocks (Lockin)", Table)

    sector_filter = Setting("All")

    def __init__(self):
        super().__init__()
        self.db = None
        self._df_unlocked = pd.DataFrame()
        self._df_locked = pd.DataFrame()

        # ── Top controls ──────────────────────────────────────────────
        control_area = QWidget()
        ctrl_layout = QHBoxLayout(control_area)
        ctrl_layout.setContentsMargins(4, 4, 4, 4)
        ctrl_layout.setSpacing(8)

        ctrl_layout.addWidget(QLabel("Sector:"))
        self.sector_combo = QComboBox()
        self.sector_combo.setMinimumWidth(160)
        # activated fires ONLY on actual user interaction, not programmatic changes
        self.sector_combo.activated.connect(self._on_sector_activated)
        ctrl_layout.addWidget(self.sector_combo)
        self.sector_combo.addItem("All")

        ctrl_layout.addStretch()

        # ── Output buttons ────────────────────────────────────────────
        btn_unlocked = QPushButton("▶ Send Unlocked")
        btn_unlocked.setToolTip("Send Unlocked stocks table downstream")
        btn_unlocked.clicked.connect(self._send_unlocked)
        ctrl_layout.addWidget(btn_unlocked)

        btn_locked = QPushButton("▶ Send Locked")
        btn_locked.setToolTip("Send Locked stocks table downstream")
        btn_locked.clicked.connect(self._send_locked)
        ctrl_layout.addWidget(btn_locked)

        btn_all = QPushButton("▶ Send All")
        btn_all.setToolTip("Send all stocks (Unlocked + Locked combined) downstream")
        btn_all.clicked.connect(self._send_all)
        ctrl_layout.addWidget(btn_all)

        # ── Status ────────────────────────────────────────────────────
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: gray;")

        main_layout = self.controlArea.layout()
        main_layout.addWidget(control_area)
        main_layout.addWidget(self.status_label)

        # ── Tabs / Tables ─────────────────────────────────────────────
        self.tabs = QTabWidget()
        self.unlocked_table = QTableView()
        self.locked_table = QTableView()

        self.unlocked_model = PandasTableModel()
        self.unlocked_table.setModel(self.unlocked_model)

        self.locked_model = PandasTableModel()
        self.locked_table.setModel(self.locked_model)

        self.tabs.addTab(self.unlocked_table, "Unlocked")
        self.tabs.addTab(self.locked_table, "Locked")
        main_layout.addWidget(self.tabs)

    # ── Helpers ───────────────────────────────────────────────────────

    def _df_to_orange(self, df: pd.DataFrame):
        """Convert a pandas DataFrame to an Orange Table safely."""
        if df is None or df.empty:
            return None
        try:
            # Convert date columns to strings so table_from_frame handles them cleanly
            export = df.copy()
            for col in export.columns:
                if hasattr(export[col], "dt") or (
                    not export[col].empty
                    and hasattr(export[col].iloc[0], "strftime")
                ):
                    export[col] = export[col].astype(str)
            return table_from_frame(export)
        except Exception as e:
            print(f"[Lockin] table_from_frame error: {e}")
            return None

    # ── Send buttons ──────────────────────────────────────────────────

    def _send_unlocked(self):
        self.Outputs.unlocked_data.send(self._df_to_orange(self._df_unlocked))

    def _send_locked(self):
        self.Outputs.locked_data.send(self._df_to_orange(self._df_locked))

    def _send_all(self):
        if self._df_unlocked.empty and self._df_locked.empty:
            self.Outputs.all_data.send(None)
            return
        combined = pd.concat([self._df_unlocked, self._df_locked], ignore_index=True)
        self.Outputs.all_data.send(self._df_to_orange(combined))

    # ── Sector combo ──────────────────────────────────────────────────

    def _on_sector_activated(self, index: int):
        txt = self.sector_combo.itemText(index)
        if not txt or txt == self.sector_filter:
            return
        self.sector_filter = txt
        self._refresh()

    # ── DB connection ─────────────────────────────────────────────────

    @Inputs.db_connection
    def set_db_connection(self, conn: DuckDBConnection):
        self.db = conn
        if conn is None:
            return
        try:
            secs = get_sectors(self.db)

            self.sector_combo.blockSignals(True)
            self.sector_combo.clear()
            self.sector_combo.addItem("All")
            for s in secs:
                self.sector_combo.addItem(s)

            if self.sector_filter in secs or self.sector_filter == "All":
                self.sector_combo.setCurrentText(self.sector_filter)
            else:
                self.sector_filter = "All"
                self.sector_combo.setCurrentText("All")

            self.sector_combo.blockSignals(False)

            if not secs:
                self.status_label.setText(
                    "No sectors found — run 'Sync Stocks/Sectors' in DuckDB Manager."
                )
            else:
                self.status_label.setText(f"Loaded {len(secs)} sectors.")

        except Exception as e:
            self.status_label.setText(f"Failed reading sectors: {e}")
            print(f"[Lockin] set_db_connection error: {e}")
            self.sector_combo.blockSignals(False)

        self._refresh()

    # ── Data refresh ──────────────────────────────────────────────────

    def _refresh(self):
        if not self.db:
            return
        try:
            # Always exclude zero core_capital (debentures / invalid rows)
            if self.sector_filter and self.sector_filter != "All":
                q = (
                    "SELECT s.symbol, s.core_capital, s.promoter_shares, s.public_shares, "
                    "s.local, s.listed_date, s.expired_date, sec.sector_name "
                    "FROM stocks s "
                    "LEFT JOIN sectors sec ON s.sector_id = sec.sector_id "
                    "WHERE s.core_capital > 0 AND sec.sector_name = ?"
                )
                df = self.db.query_df(q, (self.sector_filter,))
            else:
                q = (
                    "SELECT symbol, core_capital, promoter_shares, public_shares, "
                    "local, listed_date, expired_date, sector_id "
                    "FROM stocks WHERE core_capital > 0"
                )
                df = self.db.query_df(q)

        except Exception as e:
            self.status_label.setText(f"DB error: {e}")
            print(f"[Lockin] query error: {e}")
            self._clear_all()
            return

        if df is None or df.empty:
            self.status_label.setText(
                "No stocks found. Run 'Sync Stocks/Sectors' in DuckDB Manager."
            )
            self._clear_all()
            return

        # ── Calculated columns ────────────────────────────────────────
        df["Floated_Value"] = df["core_capital"] * (df["public_shares"] / 100.0)
        df["Promoter_Value"] = df["core_capital"] * (df["promoter_shares"] / 100.0)
        df["Local_Value"] = df["core_capital"] * (df["local"] / 100.0)

        # ── Classify locked / unlocked ────────────────────────────────
        df["expired_date"] = pd.to_datetime(df["expired_date"], errors="coerce").dt.date
        today = datetime.now().date()

        mask_locked = df["expired_date"] > today
        df_locked = df[mask_locked].copy()
        df_unlocked = df[~mask_locked].copy()

        # ── Days remaining for locked shares ──────────────────────────
        if not df_locked.empty:
            # .dt.date yields Python date objects; subtraction gives Python timedelta → use .apply
            df_locked["Days_Left"] = (df_locked["expired_date"] - today).apply(
                lambda x: x.days if pd.notna(x) else None
            )

        # ── Persist so send-buttons can access latest data ────────────
        self._df_unlocked = df_unlocked
        self._df_locked = df_locked

        # ── Update tab labels & models ────────────────────────────────
        self.tabs.setTabText(0, f"Unlocked ({len(df_unlocked)})")
        self.tabs.setTabText(1, f"Locked ({len(df_locked)})")

        self._populate_table(self.unlocked_table, self.unlocked_model, df_unlocked)
        self._populate_table(self.locked_table, self.locked_model, df_locked)

        self.status_label.setText(
            f"Found {len(df)} stocks — {len(df_unlocked)} unlocked, {len(df_locked)} locked."
        )

    def _clear_all(self):
        self._df_unlocked = pd.DataFrame()
        self._df_locked = pd.DataFrame()
        self.unlocked_model.set_data(pd.DataFrame())
        self.locked_model.set_data(pd.DataFrame())
        self.Outputs.unlocked_data.send(None)
        self.Outputs.locked_data.send(None)
        self.Outputs.all_data.send(None)

    def _populate_table(self, table: QTableView, model: PandasTableModel, df: pd.DataFrame):
        model.set_data(df)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        table.setAlternatingRowColors(True)
