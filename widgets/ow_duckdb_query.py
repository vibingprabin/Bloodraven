import re
import pandas as pd

from AnyQt.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QPlainTextEdit,
    QMessageBox,
)
from AnyQt.QtGui import QFont

from Orange.data import Table
from Orange.data.pandas_compat import table_from_frame
from orangewidget.widget import OWBaseWidget, Input, Output
from orangewidget.settings import Setting
from orangewidget import gui

from orangecontrib.nepse.utils.duckdb_helpers import DuckDBConnection


class OWDuckDBQuery(OWBaseWidget):
    name = "Custom Query"
    description = "Run custom read-only SQL queries against DuckDB and output as a data table."
    icon = "icons/scraper.svg"  # Query/Inspector icon
    priority = 100
    category = "NEPSE"
    
    want_main_area = False
    resizing_enabled = True

    class Inputs:
        db_connection = Input("DuckDB Connection", DuckDBConnection)

    class Outputs:
        query_data = Output("Query Result", Table)

    # Persist the user's query across sessions
    saved_query = Setting("SELECT * FROM stocks LIMIT 10;")

    def __init__(self):
        super().__init__()
        self.db = None

        # ── UI Layout ─────────────────────────────────────────────
        layout = self.controlArea.layout()
        
        # SQL Editor Box
        box = gui.widgetBox(self.controlArea, "SQL Query (Read-Only)")
        self.sql_editor = QPlainTextEdit()
        font = QFont("Consolas")
        font.setStyleHint(QFont.Monospace)
        self.sql_editor.setFont(font)
        self.sql_editor.setPlainText(self.saved_query)
        self.sql_editor.setMinimumHeight(200)
        box.layout().addWidget(self.sql_editor)

        # Controls
        ctrl_layout = QHBoxLayout()
        self.btn_execute = QPushButton("▶ Execute Query")
        self.btn_execute.setToolTip("Run the query and send data downstream")
        self.btn_execute.clicked.connect(self._execute_query)
        self.btn_execute.setEnabled(False)
        
        self.status_label = QLabel("Waiting for database connection...")
        self.status_label.setStyleSheet("color: gray;")
        
        ctrl_layout.addWidget(self.btn_execute)
        ctrl_layout.addWidget(self.status_label)
        ctrl_layout.addStretch()
        box.layout().addLayout(ctrl_layout)

    @Inputs.db_connection
    def set_db_connection(self, conn: DuckDBConnection):
        self.db = conn
        if self.db:
            self.status_label.setText("Connected. Ready to execute.")
            self.status_label.setStyleSheet("color: green;")
            self.btn_execute.setEnabled(True)
        else:
            self.status_label.setText("No database connection.")
            self.status_label.setStyleSheet("color: red;")
            self.btn_execute.setEnabled(False)
            self.Outputs.query_data.send(None)

    def _is_safe_query(self, sql: str) -> tuple[bool, str]:
        """
        Validates the SQL to ensure it doesn't modify the database.
        Returns (is_safe, error_message)
        """
        if not sql.strip():
            return False, "Query is empty."

        # Remove comments to prevent hiding malicious commands
        sql_no_comments = re.sub(r'--.*$', '', sql, flags=re.MULTILINE)
        sql_no_comments = re.sub(r'/\*.*?\*/', '', sql_no_comments, flags=re.DOTALL)
        sql_upper = sql_no_comments.upper()

        # 1. Must start with a read-only keyword (ignoring leading whitespace)
        allowed_starts = ('SELECT', 'WITH', 'DESCRIBE', 'SHOW', 'EXPLAIN', 'PRAGMA TABLE_INFO')
        starts_safe = False
        for start in allowed_starts:
            if sql_upper.lstrip().startswith(start):
                starts_safe = True
                break
                
        if not starts_safe:
            return False, "Query must start with SELECT, WITH, DESCRIBE, SHOW, or EXPLAIN."

        # 2. Block destructive keywords anywhere in the text
        forbidden_keywords = [
            r'\bINSERT\b', r'\bUPDATE\b', r'\bDELETE\b', r'\bDROP\b', 
            r'\bCREATE\b', r'\bALTER\b', r'\bTRUNCATE\b', r'\bCOPY\b',
            r'\bGRANT\b', r'\bREVOKE\b', r'\bEXECUTE\b', r'\bATTACH\b', r'\bDETACH\b'
        ]
        
        for pattern in forbidden_keywords:
            if re.search(pattern, sql_upper):
                keyword = pattern.replace(r'\b', '')
                return False, f"Security Block: Keyword '{keyword}' is not allowed in read-only queries."

        return True, ""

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
            print(f"[CustomQuery] table_from_frame error: {e}")
            return None

    def _execute_query(self):
        if not self.db:
            return
            
        sql = self.sql_editor.toPlainText()
        self.saved_query = sql # Save the query state

        is_safe, error_msg = self._is_safe_query(sql)
        if not is_safe:
            self.status_label.setText("Query blocked by security rules.")
            self.status_label.setStyleSheet("color: red;")
            QMessageBox.warning(self, "Query Blocked", error_msg)
            self.Outputs.query_data.send(None)
            return

        self.status_label.setText("Executing query...")
        self.status_label.setStyleSheet("color: blue;")
        
        try:
            df = self.db.query_df(sql)
            
            if df is None or df.empty:
                self.status_label.setText("Query successful (0 rows returned).")
                self.status_label.setStyleSheet("color: orange;")
                self.Outputs.query_data.send(None)
            else:
                self.status_label.setText(f"Query successful! Loaded {len(df)} rows.")
                self.status_label.setStyleSheet("color: green;")
                self.Outputs.query_data.send(self._df_to_orange(df))
                
        except Exception as e:
            self.status_label.setText("Error executing query.")
            self.status_label.setStyleSheet("color: red;")
            QMessageBox.critical(self, "Query Error", f"Database error:\n{e}")
            self.Outputs.query_data.send(None)

if __name__ == "__main__":
    from AnyQt.QtWidgets import QApplication
    import sys
    app = QApplication(sys.argv)
    w = OWDuckDBQuery()
    w.show()
    sys.exit(app.exec())
