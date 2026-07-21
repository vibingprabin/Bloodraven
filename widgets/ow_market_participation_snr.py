import os
import numpy as np
import pandas as pd
import traceback
from datetime import datetime, timedelta
import plotly.graph_objects as go

from PyQt5.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QComboBox,
    QLabel,
    QPushButton,
    QMessageBox,
    QDateEdit,
    QGroupBox,
    QSizePolicy,
    QCompleter,
    QFormLayout,
)
from PyQt5.QtCore import QThread, pyqtSignal, QDate, Qt
from PyQt5.QtWebEngineWidgets import QWebEngineView

from Orange.widgets.widget import OWBaseWidget, Input
from Orange.widgets.settings import Setting
from orangecontrib.nepse.utils.duckdb_helpers import DuckDBConnection, get_symbols


def reconstruct_trades(df):
    if df.empty:
        return df

    df = df.sort_values(by=['tradeTime', 'contractId']).copy()
    df['time_group'] = df['tradeTime'].astype(str)
    
    group_stats = df.groupby('time_group').agg({
        'buyerMemberId': 'nunique',
        'sellerMemberId': 'nunique'
    }).reset_index()
    
    df = df.merge(group_stats, on='time_group', suffixes=('', '_nunique'))
    df['initiator'] = 0 
    df['initiator_broker'] = None
    
    buy_sweep_mask = (df['buyerMemberId_nunique'] == 1) & (df['sellerMemberId_nunique'] > 1)
    df.loc[buy_sweep_mask, 'initiator'] = 1
    df.loc[buy_sweep_mask, 'initiator_broker'] = df.loc[buy_sweep_mask, 'buyerMemberId']
    
    sell_sweep_mask = (df['sellerMemberId_nunique'] == 1) & (df['buyerMemberId_nunique'] > 1)
    df.loc[sell_sweep_mask, 'initiator'] = -1
    df.loc[sell_sweep_mask, 'initiator_broker'] = df.loc[sell_sweep_mask, 'sellerMemberId']
    
    df['prev_price'] = df['contractRate'].shift(1)
    df['tick_change'] = df['contractRate'] - df['prev_price']
    
    df['tick_dir'] = np.sign(df['tick_change'])
    df['tick_dir'] = df['tick_dir'].replace(0, np.nan).ffill()
    
    ambiguous_mask = (df['initiator'] == 0)
    tick_test_results = df.loc[ambiguous_mask, 'tick_dir'].fillna(0)
    df.loc[ambiguous_mask, 'initiator'] = tick_test_results
    
    buy_tick_mask = ambiguous_mask & (df['initiator'] == 1)
    df.loc[buy_tick_mask, 'initiator_broker'] = df.loc[buy_tick_mask, 'buyerMemberId']
    
    sell_tick_mask = ambiguous_mask & (df['initiator'] == -1)
    df.loc[sell_tick_mask, 'initiator_broker'] = df.loc[sell_tick_mask, 'sellerMemberId']

    df = df.drop(columns=['time_group', 'buyerMemberId_nunique', 'sellerMemberId_nunique', 'prev_price', 'tick_change', 'tick_dir'])
    return df


class FetchDataWorker(QThread):
    finished = pyqtSignal(pd.DataFrame)
    error = pyqtSignal(str)

    def __init__(self, db_conn, symbol, d_start, d_end, parent=None):
        super().__init__(parent)
        self.db_conn = db_conn
        self.symbol = symbol
        self.d_start = d_start
        self.d_end = d_end

    def run(self):
        try:
            if not self.db_conn or not self.symbol:
                self.finished.emit(pd.DataFrame())
                return

            query = f"""
                SELECT 
                    tradeTime,
                    contractId,
                    buyerMemberId,
                    sellerMemberId,
                    contractQuantity,
                    contractRate,
                    contractAmount
                FROM trades
                WHERE symbol = '{self.symbol}'
                  AND tradeTime >= '{self.d_start} 00:00:00'
                  AND tradeTime <= '{self.d_end} 23:59:59'
                ORDER BY tradeTime ASC
            """
            df = self.db_conn.query_df(query)
            if df.empty:
                self.finished.emit(df)
                return

            processed_df = reconstruct_trades(df)
            self.finished.emit(processed_df)

        except Exception as e:
            traceback.print_exc()
            self.error.emit(str(e))


class OWMarketParticipationSNR(OWBaseWidget):
    name = "Market Participation SNR"
    description = "3D Surface showing Signal to Noise Ratio and Order Flow Dominance."
    icon = "icons/snr_surface.svg"
    priority = 40

    class Inputs:
        db_conn = Input("DuckDB Connection", DuckDBConnection, auto_summary=False)

    selected_symbol = Setting("")
    resolution_str = Setting("1 Trading Day")
    start_date_str = Setting("")
    end_date_str = Setting("")

    def __init__(self):
        super().__init__()
        self.db_conn = None
        self.symbols = []
        self._worker = None

        self._setup_ui()

    def _setup_ui(self):
        self.controlArea.setMinimumWidth(250)
        
        gb_controls = QGroupBox("Data Selection")
        gb_layout = QFormLayout()

        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setInsertPolicy(QComboBox.NoInsert)
        self.symbol_completer = QCompleter()
        self.symbol_completer.setFilterMode(Qt.MatchContains)
        self.symbol_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.symbol_combo.setCompleter(self.symbol_completer)
        self.symbol_combo.currentTextChanged.connect(self._on_symbol_changed)
        gb_layout.addRow("Symbol:", self.symbol_combo)

        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems([
            "1 Trading Day", 
            "2 Trading Days", 
            "4 Trading Days", 
            "7 Trading Days", 
            "14 Trading Days"
        ])
        self.resolution_combo.setCurrentText(self.resolution_str)
        self.resolution_combo.currentTextChanged.connect(self._on_resolution_changed)
        gb_layout.addRow("Resolution:", self.resolution_combo)

        self.date_start = QDateEdit()
        self.date_start.setCalendarPopup(True)
        self.date_start.setDisplayFormat("yyyy-MM-dd")
        if self.start_date_str:
            self.date_start.setDate(QDate.fromString(self.start_date_str, "yyyy-MM-dd"))
        else:
            self.date_start.setDate(QDate.currentDate().addDays(-30))

        self.date_end = QDateEdit()
        self.date_end.setCalendarPopup(True)
        self.date_end.setDisplayFormat("yyyy-MM-dd")
        if self.end_date_str:
            self.date_end.setDate(QDate.fromString(self.end_date_str, "yyyy-MM-dd"))
        else:
            self.date_end.setDate(QDate.currentDate())

        self.date_start.dateChanged.connect(self._on_dates_changed)
        self.date_end.dateChanged.connect(self._on_dates_changed)

        gb_layout.addRow("From:", self.date_start)
        gb_layout.addRow("To:", self.date_end)

        btn_row = QHBoxLayout()
        self.btn_45d = QPushButton("45d")
        self.btn_90d = QPushButton("90d")
        self.btn_200d = QPushButton("200d")
        
        self.btn_45d.clicked.connect(lambda: self._set_quick_days(45))
        self.btn_90d.clicked.connect(lambda: self._set_quick_days(90))
        self.btn_200d.clicked.connect(lambda: self._set_quick_days(200))
        
        btn_row.addWidget(self.btn_45d)
        btn_row.addWidget(self.btn_90d)
        btn_row.addWidget(self.btn_200d)
        gb_layout.addRow("Quick Set:", btn_row)

        self.btn_refresh = QPushButton("Compute SNR Surface")
        self.btn_refresh.clicked.connect(self._fetch_data)
        gb_layout.addRow("", self.btn_refresh)

        gb_controls.setLayout(gb_layout)
        self.controlArea.layout().addWidget(gb_controls)

        self.controlArea.layout().addStretch(1)

        self.web_view = QWebEngineView()
        self.mainArea.layout().addWidget(self.web_view)

    @Inputs.db_conn
    def set_db_conn(self, conn):
        self.db_conn = conn
        if self.db_conn:
            self._load_symbols()
        else:
            self.symbol_combo.clear()
            self.web_view.setHtml("<h3>No Database Connection</h3>")

    def _load_symbols(self):
        try:
            self.symbols = get_symbols(self.db_conn)
            
            from PyQt5.QtCore import QStringListModel
            model = QStringListModel(self.symbols)
            self.symbol_completer.setModel(model)

            self.symbol_combo.blockSignals(True)
            self.symbol_combo.clear()
            self.symbol_combo.addItems(self.symbols)
            if self.selected_symbol in self.symbols:
                self.symbol_combo.setCurrentText(self.selected_symbol)
            elif self.symbols:
                self.selected_symbol = self.symbols[0]
                self.symbol_combo.setCurrentText(self.selected_symbol)
            self.symbol_combo.blockSignals(False)
            
            self._fetch_data()
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Failed to load symbols: {e}")

    def _on_symbol_changed(self, text):
        if text in self.symbols:
            self.selected_symbol = text
            if not self.start_date_str:
                self._set_quick_days(45)

    def _on_resolution_changed(self, text):
        self.resolution_str = text

    def _set_quick_days(self, n_days):
        if not self.db_conn or not self.selected_symbol:
            return
            
        try:
            query = f"""
                SELECT MIN(d) as start_date, MAX(d) as end_date 
                FROM (
                    SELECT DISTINCT CAST(tradeTime AS DATE) as d 
                    FROM trades 
                    WHERE symbol = '{self.selected_symbol}' 
                    ORDER BY d DESC 
                    LIMIT {n_days}
                )
            """
            df = self.db_conn.query_df(query)
            if not df.empty and pd.notna(df.iloc[0]['start_date']):
                start_d = pd.to_datetime(df.iloc[0]['start_date']).date()
                end_d = pd.to_datetime(df.iloc[0]['end_date']).date()
                
                self.date_start.setDate(QDate(start_d.year, start_d.month, start_d.day))
                self.date_end.setDate(QDate(end_d.year, end_d.month, end_d.day))
        except Exception as e:
            print(f"Error setting quick days: {e}")

    def _on_dates_changed(self):
        self.start_date_str = self.date_start.date().toString("yyyy-MM-dd")
        self.end_date_str = self.date_end.date().toString("yyyy-MM-dd")

    def _fetch_data(self):
        if not self.db_conn or not self.selected_symbol:
            return

        self._on_dates_changed()
        
        self.btn_refresh.setEnabled(False)
        self.web_view.setHtml("<h3>Loading and computing SNR Surface...</h3>")

        self._worker = FetchDataWorker(self.db_conn, self.selected_symbol, self.start_date_str, self.end_date_str)
        self._worker.finished.connect(self._on_data_ready)
        self._worker.error.connect(self._on_error)
        self._worker.start()

    def _on_error(self, msg):
        self.btn_refresh.setEnabled(True)
        self.web_view.setHtml(f"<h3>Error:</h3><p>{msg}</p>")

    def _on_data_ready(self, df):
        self.btn_refresh.setEnabled(True)
        if df.empty:
            self.web_view.setHtml("<h3>No data found for the selected period.</h3>")
            return

        self._render_3d_surface(df)

    def _render_3d_surface(self, df):
        try:
            df['date'] = pd.to_datetime(df['tradeTime']).dt.date
            
            unique_dates = sorted(df['date'].unique())
            res_map = {
                "1 Trading Day": 1, 
                "2 Trading Days": 2, 
                "4 Trading Days": 4, 
                "7 Trading Days": 7, 
                "14 Trading Days": 14
            }
            res = res_map.get(self.resolution_str, 1)
            
            date_to_bucket = {}
            for i, d in enumerate(unique_dates):
                bucket_idx = i // res
                bucket_label = unique_dates[bucket_idx * res]
                date_to_bucket[d] = bucket_label
                
            df['time_bucket'] = df['date'].map(date_to_bucket)
            
            initiator_vols = df[df['initiator'] != 0].groupby('initiator_broker')['contractAmount'].sum().sort_values(ascending=False)
            
            def get_tier(broker_id):
                if broker_id not in initiator_vols.index:
                    return "4. Retail / Fragmented"
                rank = initiator_vols.index.get_loc(broker_id) + 1
                if rank <= 5: return "1. Top 5 Brokers"
                if rank <= 15: return "2. Top 6-15 Brokers"
                if rank <= 30: return "3. Top 16-30 Brokers"
                return "4. Retail / Fragmented"
                
            df['tier'] = df['initiator_broker'].apply(get_tier)

            df['buy_vol'] = np.where(df['initiator'] == 1, df['contractAmount'], 0)
            df['sell_vol'] = np.where(df['initiator'] == -1, df['contractAmount'], 0)
            df['noise_vol'] = np.where(df['initiator'] == 0, df['contractAmount'], 0)

            agg = df.groupby(['time_bucket', 'tier']).agg({
                'buy_vol': 'sum',
                'sell_vol': 'sum',
                'noise_vol': 'sum',
                'contractAmount': 'sum'
            }).reset_index()

            valid = agg['contractAmount'] > 0
            agg['dominance'] = 0.0
            agg.loc[valid, 'dominance'] = (agg.loc[valid, 'buy_vol'] - agg.loc[valid, 'sell_vol']) / agg.loc[valid, 'contractAmount']
            
            agg['signal_vol'] = agg['buy_vol'] + agg['sell_vol']
            agg['snr'] = 0.0
            agg.loc[valid, 'snr'] = agg.loc[valid, 'signal_vol'] / agg.loc[valid, 'contractAmount']

            z_data = agg.pivot(index='tier', columns='time_bucket', values='dominance').fillna(0).values
            color_data = agg.pivot(index='tier', columns='time_bucket', values='snr').fillna(0).values
            
            x_data = sorted(agg['time_bucket'].unique())
            y_data = ["1. Top 5 Brokers", "2. Top 6-15 Brokers", "3. Top 16-30 Brokers", "4. Retail / Fragmented"] 

            fig = go.Figure(data=[go.Surface(
                z=z_data,
                x=x_data,
                y=y_data,
                surfacecolor=color_data,
                colorscale='Viridis',
                colorbar=dict(title='SNR (Signal/Total Vol)'),
                hovertemplate='Date (Bucket Start): %{x}<br>Concentration: %{y}<br>Buy/Sell Dominance: %{z:.2f}<br>SNR: %{surfacecolor:.2f}<extra></extra>'
            )])

            fig.update_layout(
                title=f"Initiator Concentration (HHI proxy) & Dominance - {self.selected_symbol}",
                scene=dict(
                    xaxis_title=f'Time ({self.resolution_str})',
                    yaxis_title='Initiator Concentration',
                    zaxis_title='Dominance (-1 Sell to +1 Buy)',
                    camera=dict(
                        eye=dict(x=1.6, y=-1.6, z=1.2)
                    )
                ),
                margin=dict(l=0, r=0, b=0, t=40)
            )

            html = fig.to_html(include_plotlyjs='cdn', full_html=True)
            self.web_view.setHtml(html)

        except Exception as e:
            traceback.print_exc()
            self.web_view.setHtml(f"<h3>Error rendering plot:</h3><p>{str(e)}</p>")

if __name__ == "__main__":
    import sys
    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv)
    ow = OWMarketParticipationSNR()
    ow.show()
    sys.exit(app.exec_())