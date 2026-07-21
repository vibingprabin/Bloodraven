import os
from typing import Dict, List, Set

from AnyQt.QtWidgets import (
    QFileDialog,
    QTreeWidget,
    QTreeWidgetItem,
    QHeaderView,
    QVBoxLayout,
    QHBoxLayout,
    QWidget,
    QLabel,
    QFrame,
)
from AnyQt.QtCore import Qt
from AnyQt.QtGui import QFont, QColor

from Orange.widgets import gui
from Orange.widgets.widget import OWBaseWidget
from Orange.widgets.settings import Setting
from orangewidget.widget import Output

from orangecontrib.nepse.utils.duckdb_helpers import (
    DuckDBConnection,
    get_schema,
    get_table_stats,
    sync_nepsetrading_data,
)


STYLE_HEADER = """
    QLabel {
        font-size: 13px;
        font-weight: 600;
        color: #1a1a2e;
        padding: 8px 0 4px 0;
    }
"""

STYLE_DB_LABEL = """
    QLabel {
        font-family: 'Consolas', 'Monaco', monospace;
        font-size: 12px;
        padding: 6px 10px;
        background: #f8f9fa;
        border: 1px solid #e9ecef;
        border-radius: 4px;
    }
"""

STYLE_TREE = """
    QTreeWidget {
        font-family: 'Consolas', 'Monaco', monospace;
        font-size: 11px;
        border: 1px solid #dee2e6;
        border-radius: 4px;
        background: #ffffff;
        alternate-background-color: #f8f9fa;
    }
    QTreeWidget::item {
        padding: 4px 8px;
    }
    QTreeWidget::item:selected {
        background: #e3f2fd;
        color: #1565c0;
    }
    QHeaderView::section {
        background: #f1f3f4;
        padding: 6px 10px;
        border: none;
        border-bottom: 1px solid #dee2e6;
        font-weight: 600;
    }
"""

STYLE_STATS = """
    QFrame {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        border-radius: 6px;
        padding: 12px;
    }
    QLabel {
        color: white;
        font-size: 11px;
    }
"""


class OWDuckDBManager(OWBaseWidget):
    name = "DuckDB Manager"
    description = "Connect to DuckDB and browse database schema"
    icon = "icons/manager.svg"
    priority = 10
    keywords = ["duckdb", "database", "connection", "schema"]
    category = "NEPSE"

    want_main_area = True
    resizing_enabled = True

    class Outputs:
        db_connection = Output("DuckDB Connection", object, doc="Active connection")

    db_path: str = Setting("", schema_only=True)
    selected_tables: Set[str] = Setting(set(), schema_only=True)
    include_broker_names: bool = Setting(True, schema_only=True)
    filter_empty_trades: bool = Setting(False, schema_only=True)

    def __init__(self):
        super().__init__()
        self.db = DuckDBConnection()
        self.schema: Dict[str, List] = {}
        self.table_stats: Dict[str, int] = {}

        self._build_control_area()
        self._build_main_area()

        if self.db_path and os.path.exists(self.db_path):
            self._connect_db()

    def _build_control_area(self):
        db_box = gui.widgetBox(self.controlArea, "Database")

        btn_row = gui.hBox(db_box)
        gui.button(btn_row, self, "Select Database", callback=self._browse_db)

        self.db_label = QLabel("No database selected")
        self.db_label.setStyleSheet(STYLE_DB_LABEL)
        self.db_label.setWordWrap(True)
        db_box.layout().addWidget(self.db_label)

        options_box = gui.widgetBox(self.controlArea, "Preprocessing")

        gui.checkBox(
            options_box,
            self,
            "include_broker_names",
            "Include broker names in output",
            callback=self._on_options_changed,
        )
        gui.checkBox(
            options_box,
            self,
            "filter_empty_trades",
            "Filter trades with zero quantity",
            callback=self._on_options_changed,
        )

        actions_box = gui.widgetBox(self.controlArea, "Actions")
        gui.button(actions_box, self, "Select All Tables", callback=self._select_all)
        gui.button(actions_box, self, "Deselect All", callback=self._deselect_all)
        gui.button(actions_box, self, "Refresh Schema", callback=self._refresh_schema)

        self.repair_btn = gui.button(
            actions_box, self, "Repair DB (Fix Corruption)", callback=self._repair_db
        )
        self.repair_btn.setStyleSheet(
            "QPushButton { background: #d32f2f; color: white; font-weight: bold; border-radius: 4px; padding: 4px; }"
        )
        self.repair_btn.setEnabled(False)

        api_box = gui.widgetBox(self.controlArea, "API Sync")
        self.sync_btn = gui.button(
            api_box, self, "Sync Stocks/Sectors", callback=self._sync_companies
        )
        self.sync_btn.setStyleSheet("""
            QPushButton { background: #1976d2; color: white; font-weight: bold; border-radius: 4px; padding: 4px; }
            QPushButton:disabled { background: #bdbdbd; }
        """)
        self.sync_btn.setEnabled(False)

        gui.rubber(self.controlArea)

    def _build_main_area(self):
        self.stats_frame = QFrame()
        self.stats_frame.setStyleSheet(STYLE_STATS)
        stats_layout = QHBoxLayout(self.stats_frame)
        stats_layout.setContentsMargins(12, 8, 12, 8)

        self.stats_label = QLabel("Connect to a database to view schema")
        self.stats_label.setStyleSheet("color: white; font-size: 12px;")
        stats_layout.addWidget(self.stats_label)
        stats_layout.addStretch()

        self.mainArea.layout().addWidget(self.stats_frame)

        header = QLabel("Schema Browser")
        header.setStyleSheet(STYLE_HEADER)
        self.mainArea.layout().addWidget(header)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Type", "Rows"])
        self.tree.setStyleSheet(STYLE_TREE)
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.itemChanged.connect(self._on_item_changed)

        header_view = self.tree.header()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeToContents)

        self.mainArea.layout().addWidget(self.tree)

    def _browse_db(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select DuckDB Database",
            self.db_path or "",
            "DuckDB Files (*.duckdb *.db);;All Files (*.*)",
        )
        if path:
            self.db_path = path
            self._connect_db()

    def _connect_db(self):
        try:
            self.db.initialize(self.db_path)
            filename = os.path.basename(self.db_path)
            self.db_label.setText(f"Connected: {filename}")
            self.db_label.setStyleSheet(
                STYLE_DB_LABEL
                + "QLabel { border-color: #28a745; background: #d4edda; }"
            )
            if hasattr(self, "sync_btn"):
                self.sync_btn.setEnabled(True)
            if hasattr(self, "repair_btn"):
                self.repair_btn.setEnabled(True)
            self._refresh_schema()
            self._emit_outputs()
        except Exception as e:
            self.db_label.setText(f"Connection failed: {e}")
            self.db_label.setStyleSheet(
                STYLE_DB_LABEL
                + "QLabel { border-color: #dc3545; background: #f8d7da; }"
            )
            if hasattr(self, "sync_btn"):
                self.sync_btn.setEnabled(False)
            if hasattr(self, "repair_btn"):
                self.repair_btn.setEnabled(False)
            self._clear_outputs()

    def _sync_companies(self):
        if not self.db:
            return
        self.sync_btn.setEnabled(False)
        self.sync_btn.setText("Syncing...")
        count = sync_nepsetrading_data(self.db)
        self.sync_btn.setText(f"Synced {count} Stocks")
        self.sync_btn.setEnabled(True)
        self._refresh_schema()

    def _repair_db(self):
        if not self.db:
            return
        self.repair_btn.setEnabled(False)
        self.repair_btn.setText("Repairing...")
        try:
            self.db.repair_database()
            self.repair_btn.setText("Repair Successful!")
        except Exception as e:
            self.repair_btn.setText("Repair Failed!")
        self.repair_btn.setEnabled(True)
        self._refresh_schema()

    def _refresh_schema(self):
        if not self.db or not self.db_path:
            return

        self.schema = get_schema(self.db)
        self.table_stats = get_table_stats(self.db)
        self._populate_tree()
        self._update_stats()

    def _populate_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()

        for table_name, columns in sorted(self.schema.items()):
            row_count = self.table_stats.get(table_name, 0)

            table_item = QTreeWidgetItem([table_name, "TABLE", f"{row_count:,}"])
            table_item.setFlags(table_item.flags() | Qt.ItemIsUserCheckable)

            is_selected = table_name in self.selected_tables
            table_item.setCheckState(0, Qt.Checked if is_selected else Qt.Unchecked)

            table_font = QFont()
            table_font.setBold(True)
            table_item.setFont(0, table_font)
            table_item.setForeground(0, QColor("#1565c0"))

            for col_name, col_type in columns:
                col_item = QTreeWidgetItem([col_name, col_type, ""])
                col_item.setForeground(1, QColor("#6c757d"))
                table_item.addChild(col_item)

            self.tree.addTopLevelItem(table_item)
            if is_selected:
                table_item.setExpanded(True)

        self.tree.blockSignals(False)

    def _update_stats(self):
        total_tables = len(self.schema)
        selected = len(self.selected_tables)
        total_rows = sum(self.table_stats.values())

        self.stats_label.setText(
            f"{total_tables} tables  •  {selected} selected  •  {total_rows:,} total rows"
        )

    def _on_item_changed(self, item, column):
        if item.parent() is not None:
            return

        table_name = item.text(0)
        if item.checkState(0) == Qt.Checked:
            self.selected_tables.add(table_name)
        else:
            self.selected_tables.discard(table_name)

        self._update_stats()
        self._emit_outputs()

    def _select_all(self):
        self.selected_tables = set(self.schema.keys())
        self._populate_tree()
        self._update_stats()
        self._emit_outputs()

    def _deselect_all(self):
        self.selected_tables = set()
        self._populate_tree()
        self._update_stats()
        self._emit_outputs()

    def _on_options_changed(self):
        self._emit_outputs()

    def _emit_outputs(self):
        self.Outputs.db_connection.send(self.db)

    def _clear_outputs(self):
        self.Outputs.db_connection.send(None)

    def onDeleteWidget(self):
        super().onDeleteWidget()
