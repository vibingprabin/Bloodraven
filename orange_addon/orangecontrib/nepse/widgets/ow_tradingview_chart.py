import json
import os
import traceback
import pandas as pd
from datetime import datetime, timedelta

from PyQt5.QtCore import (
    QTimer,
    QUrl,
    pyqtSlot,
    QThread,
    pyqtSignal,
    QObject,
    pyqtProperty,
    QAbstractTableModel,
    QModelIndex,
)
from PyQt5.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QComboBox,
    QLabel,
    QSizePolicy,
    QCompleter,
    QSplitter,
    QCheckBox,
    QTableView,
    QHeaderView,
    QRadioButton,
    QButtonGroup,
    QGroupBox,
)
from PyQt5.QtWebEngineWidgets import QWebEngineView, QWebEnginePage
from PyQt5.QtWebChannel import QWebChannel
from AnyQt.QtCore import Qt as AnyQt_Qt

from Orange.widgets.widget import OWBaseWidget, Input
from Orange.widgets.settings import Setting

from orangecontrib.nepse.utils.duckdb_helpers import DuckDBConnection, get_symbols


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

    def data(self, index, role=AnyQt_Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == AnyQt_Qt.DisplayRole:
            val = self._data.iloc[index.row(), index.column()]
            if pd.isna(val):
                return ""
            if isinstance(val, (int, float)):
                return f"{val:.2f}" if isinstance(val, float) else str(val)
            return str(val)
        return None

    def headerData(self, section, orientation, role=AnyQt_Qt.DisplayRole):
        if orientation == AnyQt_Qt.Horizontal and role == AnyQt_Qt.DisplayRole:
            return str(self._data.columns[section])
        if orientation == AnyQt_Qt.Vertical and role == AnyQt_Qt.DisplayRole:
            return str(self._data.index[section])
        return None


class FetchSymbolsWorker(QThread):
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def __init__(self, db_conn, parent=None):
        super().__init__(parent)
        self.db_conn = db_conn

    def run(self):
        try:
            symbols = get_symbols(self.db_conn)
            self.finished.emit(symbols)
        except Exception as e:
            self.error.emit(str(e))


class FetchDataWorker(QThread):
    finished = pyqtSignal(list, list, list)
    error = pyqtSignal(str)

    def __init__(self, db_conn, symbol, is_smc_mode, parent=None):
        super().__init__(parent)
        self.db_conn = db_conn
        self.symbol = symbol
        self.is_smc_mode = is_smc_mode

    def run(self):
        if not self.db_conn or not self.symbol:
            self.finished.emit([], [], [])
            return

        try:
            query = f"""
                SELECT 
                    trade_date::VARCHAR as time,
                    arg_min(contractRate, tradeTime) as open,
                    MAX(contractRate) as high,
                    MIN(contractRate) as low,
                    arg_max(contractRate, tradeTime) as close,
                    SUM(contractQuantity) as value
                FROM trades
                WHERE symbol = '{self.symbol}'
                GROUP BY trade_date
                ORDER BY trade_date ASC
            """
            df = self.db_conn.query_df(query)

            if df.empty:
                self.finished.emit([], [], [])
                return

            df = df.dropna(subset=["open", "high", "low", "close"])
            df = df[df["close"] > 0]
            df["value"] = df["value"].fillna(0)

            ohlc_data = df[["time", "open", "high", "low", "close"]].to_dict(
                orient="records"
            )

            vol_df = df[["time", "value", "open", "close"]].copy()
            vol_df["color"] = vol_df.apply(
                lambda row: "rgba(38, 166, 154, 0.5)"
                if row["close"] >= row["open"]
                else "rgba(239, 83, 80, 0.5)",
                axis=1,
            )
            vol_data = vol_df[["time", "value", "color"]].to_dict(orient="records")

            markers = []
            if self.is_smc_mode:
                # Fetch last 30 days for SMC to keep it fast
                d_to = datetime.now()
                d_from = d_to - timedelta(days=60)
                from_str = d_from.strftime("%Y-%m-%d")
                to_str = d_to.strftime("%Y-%m-%d")

                # Empty out dataframe lists since detect functions have been removed
                df_aiz = pd.DataFrame()
                df_han = pd.DataFrame()

                if not df_aiz.empty:
                    for _, row in df_aiz.iterrows():
                        markers.append(
                            {
                                "time": pd.to_datetime(
                                    row["start_ts"], format="mixed"
                                ).strftime("%Y-%m-%d"),
                                "position": "aboveBar",
                                "color": "#ef5350",
                                "shape": "arrowDown",
                                "text": "AIZ Sweep",
                                "size": 1,
                                "type": "AIZ",
                                "start_ts": str(row["start_ts"]),
                                "end_ts": str(row["end_ts"]),
                                "start_px": row["start_px"],
                                "end_px": row["end_px"],
                            }
                        )

                if not df_han.empty:
                    for _, row in df_han.iterrows():
                        markers.append(
                            {
                                "time": pd.to_datetime(
                                    row["ts_m"], format="mixed"
                                ).strftime("%Y-%m-%d"),
                                "position": "belowBar",
                                "color": "#ffd700",
                                "shape": "circle",
                                "text": "HAN Wall",
                                "size": 1,
                                "type": "HAN",
                                "ts_m": str(row["ts_m"]),
                                "price_level": row["price_level"],
                            }
                        )

            self.finished.emit(ohlc_data, vol_data, markers)
        except Exception as e:
            traceback.print_exc()
            self.error.emit(str(e))


class FetchFloorsheetWorker(QThread):
    finished_signal = pyqtSignal(pd.DataFrame)
    error_signal = pyqtSignal(str)

    def __init__(self, db_conn, symbol, t_start, t_end, px_min, px_max):
        super().__init__()
        self.db_conn = db_conn
        self.symbol = symbol
        self.t_start = t_start
        self.t_end = t_end
        self.px_min = px_min
        self.px_max = px_max

    def run(self):
        try:
            sql = f"""
            SELECT 
                tradeTime as "Time", 
                contractId as "Trans. Seq", 
                buyerMemberId as "Buyer Broker", 
                sellerMemberId as "Seller Broker", 
                contractQuantity as "Qty", 
                contractRate as "Rate", 
                contractAmount as "Amount"
            FROM trades
            WHERE symbol = '{self.symbol}'
              AND tradeTime >= '{self.t_start}' 
              AND tradeTime <= '{self.t_end}'
              AND contractRate BETWEEN {self.px_min} AND {self.px_max}
            ORDER BY tradeTime ASC
            """
            df = self.db_conn.query_df(sql)
            self.finished_signal.emit(df)
        except Exception as e:
            self.error_signal.emit(str(e))


class FetchRangeMarkersWorker(QThread):
    finished_signal = pyqtSignal(pd.DataFrame, list)
    error_signal = pyqtSignal(str)

    def __init__(self, db_conn, symbol, t_start, t_end):
        super().__init__()
        self.db_conn = db_conn
        self.symbol = symbol
        self.t_start = t_start
        self.t_end = t_end

    def run(self):
        try:
            d_from = self.t_start.split(" ")[0]
            d_to = self.t_end.split(" ")[0]

            df_aiz = pd.DataFrame()
            df_han = pd.DataFrame()

            markers = []
            rows = []

            if not df_aiz.empty:
                for _, row in df_aiz.iterrows():
                    ts = str(row["start_ts"])
                    markers.append(
                        {
                            "time": pd.to_datetime(ts, format="mixed").strftime(
                                "%Y-%m-%d"
                            ),
                            "position": "aboveBar",
                            "color": "#ef5350",
                            "shape": "arrowDown",
                            "text": "AIZ Sweep",
                            "size": 1,
                            "type": "AIZ",
                            "start_ts": ts,
                            "end_ts": str(row["end_ts"]),
                            "start_px": row["start_px"],
                            "end_px": row["end_px"],
                        }
                    )
                    rows.append(
                        {
                            "Date": ts,
                            "Type": "AIZ Sweep",
                            "Price": f"{row['start_px']} - {row['end_px']}",
                            "Volume": row["sweep_qty"],
                            "Duration": f"{row['duration_ms']} ms",
                        }
                    )

            if not df_han.empty:
                for _, row in df_han.iterrows():
                    ts = str(row["ts_m"])
                    markers.append(
                        {
                            "time": pd.to_datetime(ts, format="mixed").strftime(
                                "%Y-%m-%d"
                            ),
                            "position": "belowBar",
                            "color": "#ffd700",
                            "shape": "circle",
                            "text": "HAN Wall",
                            "size": 1,
                            "type": "HAN",
                            "ts_m": ts,
                            "price_level": row["price_level"],
                        }
                    )
                    rows.append(
                        {
                            "Date": ts,
                            "Type": "HAN Wall",
                            "Price": str(row["price_level"]),
                            "Volume": row["lvl_qty"],
                            "Duration": "1 min",
                        }
                    )

            df_summary = pd.DataFrame(rows)
            if not df_summary.empty:
                df_summary["Date"] = pd.to_datetime(df_summary["Date"], format="mixed")
                df_summary = df_summary.sort_values("Date").reset_index(drop=True)
                df_summary["Date"] = df_summary["Date"].astype(str)

            self.finished_signal.emit(df_summary, markers)
        except Exception as e:
            self.error_signal.emit(str(e))


class WebBridge(QObject):
    markerClicked = pyqtSignal(str)

    @pyqtSlot(str)
    def onMarkerClick(self, marker_json):
        self.markerClicked.emit(marker_json)


class CustomWebPage(QWebEnginePage):
    marker_clicked = pyqtSignal(str)

    def javaScriptConsoleMessage(self, level, message, lineNumber, sourceID):
        if message.startswith("MARKER_CLICKED:"):
            self.marker_clicked.emit(message.replace("MARKER_CLICKED:", ""))
        else:
            print(f"JS Console: {message} (line {lineNumber})")


class OWTradingViewChart(OWBaseWidget):
    name = "TradingView Chart"
    description = (
        "Displays interactive TradingView charts with SMC Floorsheet integration."
    )
    icon = "icons/tradingview.svg"
    priority = 100

    class Inputs:
        db_connection = Input("DuckDB Connection", DuckDBConnection)

    selected_symbol = Setting("")
    is_smc_mode = Setting(False)

    def __init__(self):
        super().__init__()

        self.db_connection = None
        self.symbols = []
        self.symbols_worker = None
        self.data_worker = None
        self.fs_worker = None

        self.current_markers = []

        self.main_layout = QVBoxLayout()
        self.mainArea.layout().addLayout(self.main_layout)

        main_splitter = QSplitter(AnyQt_Qt.Horizontal)

        # Left Panel
        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)

        left_layout.addWidget(QLabel("Symbol:"))
        self.symbol_combo = QComboBox()
        self.symbol_combo.setEditable(True)
        self.symbol_combo.setInsertPolicy(QComboBox.NoInsert)
        self.symbol_combo.currentTextChanged.connect(self._on_symbol_changed)
        left_layout.addWidget(self.symbol_combo)

        group_box = QGroupBox("Chart Options")
        group_layout = QVBoxLayout()
        self.rb_standard = QRadioButton("Standard Candlesticks")
        self.rb_smc = QRadioButton("SMC / SMDM Mode")

        if self.is_smc_mode:
            self.rb_smc.setChecked(True)
        else:
            self.rb_standard.setChecked(True)

        self.rb_smc.toggled.connect(self._on_mode_changed)

        group_layout.addWidget(self.rb_standard)
        group_layout.addWidget(self.rb_smc)
        group_box.setLayout(group_layout)
        left_layout.addWidget(group_box)

        self.chk_range = QCheckBox("Select Date Range (Click 2 points)")
        self.chk_range.stateChanged.connect(self._on_range_selection_toggled)
        left_layout.addWidget(self.chk_range)

        self.status_label = QLabel("Waiting for database...")
        self.status_label.setStyleSheet("color: gray;")
        self.status_label.setWordWrap(True)
        left_layout.addWidget(self.status_label)

        left_layout.addStretch()

        # Right Panel
        right_splitter = QSplitter(AnyQt_Qt.Vertical)

        # Chart
        self.web_view = QWebEngineView()
        self.web_page = CustomWebPage(self.web_view)
        self.web_view.setPage(self.web_page)
        self.web_view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.web_view.setStyleSheet("background-color: #131722;")

        # Setup Bridge
        self.web_page.marker_clicked.connect(self._on_marker_clicked)

        right_splitter.addWidget(self.web_view)

        # Table
        table_container = QWidget()
        table_layout = QVBoxLayout(table_container)
        self.lbl_table = QLabel(
            "Floorsheet Data (Click a marker on the chart in SMC mode)"
        )
        table_layout.addWidget(self.lbl_table)

        self.table_view = QTableView()
        self.table_model = PandasTableModel()
        self.table_view.setModel(self.table_model)
        self.table_view.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table_layout.addWidget(self.table_view)

        right_splitter.addWidget(table_container)
        right_splitter.setSizes([600, 300])

        main_splitter.addWidget(left_panel)
        main_splitter.addWidget(right_splitter)
        main_splitter.setSizes([200, 800])

        self.main_layout.addWidget(main_splitter)

        QTimer.singleShot(100, self._init_chart)
        self.setFocusPolicy(AnyQt_Qt.StrongFocus)

    def _on_mode_changed(self):
        self.is_smc_mode = self.rb_smc.isChecked()
        if self.selected_symbol:
            self._on_symbol_changed(self.selected_symbol)

    def _on_range_selection_toggled(self, state):
        is_checked = state == AnyQt_Qt.Checked
        js = f"selectionMode = {'true' if is_checked else 'false'}; selectionStart = null; if(rangeSeries) rangeSeries.setData([]);"
        self.web_view.page().runJavaScript(js)

    def _init_chart(self):
        _cdn_url = os.getenv("CDN_UNPKG_URL", "https://unpkg.com")
        html_template = """
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <style>
                body { margin: 0; padding: 0; background-color: #131722; color: #d1d4dc; overflow: hidden; }
                #chart { width: 100vw; height: 100vh; position: absolute; }
                .loading { position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%); font-family: sans-serif; }
            </style>
            <script src="CDN_PLACEHOLDER/lightweight-charts@3.8.0/dist/lightweight-charts.standalone.production.js"></script>
        </head>
        <body>
            <div id="loading" class="loading">Loading Chart Engine...</div>
            <div id="chart"></div>
            
            <script>
                var tvChart = null;
                var candleSeries = null;
                var volumeSeries = null;
                var rangeSeries = null;
                var isInitialized = false;
                var globalMarkers = [];
                var selectionMode = false;
                var selectionStart = null;
                var selectionStartPrice = null;
                
                function initChart() {
                    try {
                        if (isInitialized) return;
                        
                        const container = document.getElementById('chart');
                        document.getElementById('loading').style.display = 'none';
                        
                        const chartOptions = {
                            layout: { textColor: '#d1d4dc', backgroundColor: '#131722' },
                            grid: { vertLines: { color: '#363c4e' }, horzLines: { color: '#363c4e' } },
                            crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
                            rightPriceScale: { borderColor: '#2B2B43' },
                            timeScale: { borderColor: '#2B2B43', timeVisible: true },
                        };
                        
                        tvChart = LightweightCharts.createChart(container, chartOptions);
                        
                        candleSeries = tvChart.addCandlestickSeries({
                            upColor: '#26a69a', downColor: '#ef5350', borderVisible: false,
                            wickUpColor: '#26a69a', wickDownColor: '#ef5350'
                        });
                        
                        volumeSeries = tvChart.addHistogramSeries({
                            priceFormat: { type: 'volume' }, overlay: true,
                            scaleMargins: { top: 0.8, bottom: 0 },
                        });

                        rangeSeries = tvChart.addLineSeries({
                            color: 'rgba(255, 215, 0, 0.8)',
                            lineWidth: 3,
                            crosshairMarkerVisible: false,
                            priceLineVisible: false,
                            lastValueVisible: false,
                        });
                        
                        tvChart.subscribeClick(function(param) {
                            try {
                                if (!param.point) return;
                                
                                let clickedTime = param.time;
                                if (!clickedTime) {
                                    // Try to infer time from x coordinate
                                    const timeFromCoord = tvChart.timeScale().coordinateToTime(param.point.x);
                                    if (timeFromCoord) clickedTime = timeFromCoord;
                                    else return;
                                }
                                
                                if (typeof clickedTime === 'object' && clickedTime.year) {
                                    const y = clickedTime.year;
                                    const m = String(clickedTime.month).padStart(2, '0');
                                    const d = String(clickedTime.day).padStart(2, '0');
                                    clickedTime = `${y}-${m}-${d}`;
                                }

                                if (selectionMode) {
                                    let price = 0;
                                    try {
                                        if (param.seriesData && typeof param.seriesData.get === 'function') {
                                            const candleData = param.seriesData.get(candleSeries);
                                            if (candleData) {
                                                price = candleData.close || candleData.value;
                                            }
                                        }
                                        if (!price && candleSeries.coordinateToPrice) {
                                            price = candleSeries.coordinateToPrice(param.point.y);
                                        }
                                    } catch (e) {}
                                    if (!price) price = 0;

                                    if (!selectionStart) {
                                        selectionStart = clickedTime;
                                        selectionStartPrice = price;
                                        try {
                                            rangeSeries.setData([{time: selectionStart, value: selectionStartPrice}]);
                                        } catch (e) { } // Ignore single point render errors
                                        console.log("MARKER_CLICKED:" + JSON.stringify({"type": "RANGE_START", "time": selectionStart}));
                                    } else {
                                        let selectionEnd = clickedTime;
                                        let t1 = selectionStart;
                                        let t2 = selectionEnd;
                                        
                                        if (t1 > t2) {
                                            t1 = selectionEnd;
                                            t2 = selectionStart;
                                        }
                                        if (t1 !== t2) {
                                            try {
                                                rangeSeries.setData([
                                                    {time: t1, value: selectionStartPrice},
                                                    {time: t2, value: price}
                                                ]);
                                            } catch (e) {}
                                        }
                                        console.log("MARKER_CLICKED:" + JSON.stringify({"type": "RANGE", "start": t1, "end": t2}));
                                        selectionStart = null;
                                    }
                                    return;
                                }

                                if (globalMarkers.length === 0) return;
                                const clickedMarker = globalMarkers.find(m => m.time === clickedTime);
                                if (clickedMarker) {
                                    console.log("MARKER_CLICKED:" + JSON.stringify(clickedMarker));
                                }
                            } catch(e) {
                                console.log("JS_ERROR_CLICK: " + e.message);
                            }
                        });
                        
                        window.addEventListener('resize', () => {
                            if(tvChart) {
                                tvChart.applyOptions({ width: window.innerWidth, height: window.innerHeight });
                            }
                        });

                        isInitialized = true;
                    } catch (err) {
                        document.getElementById('loading').style.display = 'block';
                        document.getElementById('loading').innerHTML = "Init Error: " + err.message;
                    }
                }
                
                function updateData(ohlcData, volData, markers) {
                    try {
                        initChart();
                        
                        if (ohlcData !== null && ohlcData.length > 0) {
                            candleSeries.setData(ohlcData);
                            volumeSeries.setData(volData);
                        }
                        
                        if (markers !== null) {
                            globalMarkers = markers;
                            if (markers.length > 0) {
                                candleSeries.setMarkers(markers);
                            } else {
                                candleSeries.setMarkers([]);
                            }
                        }
                        
                        if (ohlcData !== null && ohlcData.length > 0) {
                            tvChart.timeScale().fitContent();
                            document.getElementById('loading').style.display = 'none';
                        } else if (ohlcData !== null) {
                            candleSeries.setData([]);
                            volumeSeries.setData([]);
                            document.getElementById('loading').style.display = 'block';
                            document.getElementById('loading').innerHTML = "No data available.";
                        }
                    } catch (e) {
                        document.getElementById('loading').style.display = 'block';
                        document.getElementById('loading').innerHTML = "Update Error: " + e.message;
                    }
                }
                
                window.onload = function() {
                    try { initChart(); } catch(e) {}
                };
            </script>
        </body>
        </html>
        """.replace("CDN_PLACEHOLDER", _cdn_url)
        self.web_view.setHtml(html_template, QUrl(_cdn_url + "/"))

    @Inputs.db_connection
    def set_db_connection(self, connection):
        self.db_connection = connection
        if connection is None:
            self.status_label.setText("No connection")
            self.symbol_combo.clear()
            return

        self.status_label.setText("Connected. Loading symbols...")
        self.symbols_worker = FetchSymbolsWorker(self.db_connection, parent=self)
        self.symbols_worker.finished.connect(self._on_symbols_loaded)
        self.symbols_worker.error.connect(self._on_fetch_error)
        self.symbols_worker.start()

    @pyqtSlot(list)
    def _on_symbols_loaded(self, symbols):
        self.symbols = symbols
        self.symbol_combo.blockSignals(True)
        self.symbol_combo.clear()
        self.symbol_combo.addItems([""] + self.symbols)

        completer = QCompleter(self.symbols, self)
        completer.setFilterMode(AnyQt_Qt.MatchContains)
        completer.setCaseSensitivity(AnyQt_Qt.CaseInsensitive)
        self.symbol_combo.setCompleter(completer)

        if self.selected_symbol in self.symbols:
            self.symbol_combo.setCurrentText(self.selected_symbol)
            self._on_symbol_changed(self.selected_symbol)
        else:
            self.symbol_combo.setCurrentIndex(0)

        self.symbol_combo.blockSignals(False)
        self.status_label.setText(f"Loaded {len(self.symbols)} symbols.")

    def _on_symbol_changed(self, symbol):
        symbol = symbol.upper()
        if symbol not in self.symbols:
            return

        self.selected_symbol = symbol
        self.status_label.setText(f"Fetching {symbol} data...")

        if self.data_worker and self.data_worker.isRunning():
            self.data_worker.terminate()
            self.data_worker.wait()

        self.data_worker = FetchDataWorker(
            self.db_connection, symbol, self.is_smc_mode, parent=self
        )
        self.data_worker.finished.connect(self._on_data_fetched)
        self.data_worker.error.connect(self._on_fetch_error)
        self.data_worker.start()

    @pyqtSlot(list, list, list)
    def _on_data_fetched(self, ohlc_data, vol_data, markers):
        self.current_markers = markers
        self.status_label.setText(
            f"Loaded {len(ohlc_data)} candles, {len(markers)} SMC markers."
        )
        js_code = f"updateData({json.dumps(ohlc_data)}, {json.dumps(vol_data)}, {json.dumps(markers)});"
        self.web_view.page().runJavaScript(js_code)

    def _on_marker_clicked(self, marker_json_str):
        try:
            m = json.loads(marker_json_str)
            if m["type"] == "AIZ":
                ts_start = pd.to_datetime(m["start_ts"], format="mixed")
                ts_end = pd.to_datetime(m["end_ts"], format="mixed")
                t_s = (ts_start - pd.Timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S")
                t_e = (ts_end + pd.Timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S")
                px_min = m["start_px"] * 0.98
                px_max = m["end_px"] * 1.02
                self.lbl_table.setText(f"AIZ Sweep Context: {ts_start} to {ts_end}")
                self._fetch_fs(t_s, t_e, px_min, px_max)

            elif m["type"] == "HAN":
                ts_m = pd.to_datetime(m["ts_m"], format="mixed")
                t_s = ts_m.strftime("%Y-%m-%d %H:%M:%S")
                t_e = (ts_m + pd.Timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
                px_min = m["price_level"] * 0.99
                px_max = m["price_level"] * 1.01
                self.lbl_table.setText(f"HAN Wall Context: {t_s} at {m['price_level']}")
                self._fetch_fs(t_s, t_e, px_min, px_max)

            elif m["type"] == "RANGE_START":
                self.lbl_table.setText(
                    f"Range Start: {m['time']}. Click another point to complete."
                )

            elif m["type"] == "RANGE":
                t1 = m["start"]
                t2 = m["end"]

                self.chk_range.blockSignals(True)
                self.chk_range.setChecked(False)
                self.chk_range.blockSignals(False)
                self.web_view.page().runJavaScript("selectionMode = false;")

                self.lbl_table.setText(
                    f"Range SMC Markers (AIZ/HAN occurrences): {t1} to {t2}"
                )
                self._fetch_range_markers(f"{t1} 00:00:00", f"{t2} 23:59:59")

        except Exception as e:
            self.status_label.setText(f"Marker error: {str(e)}")

    def _fetch_range_markers(self, t_start, t_end):
        self.status_label.setText("Fetching AIZ/HAN markers for range...")
        self.fs_worker = FetchRangeMarkersWorker(
            self.db_connection, self.selected_symbol, t_start, t_end
        )
        self.fs_worker.finished_signal.connect(self._on_historical_markers_loaded)
        self.fs_worker.error_signal.connect(self._on_fetch_error)
        self.fs_worker.start()

    @pyqtSlot(pd.DataFrame, list)
    def _on_historical_markers_loaded(self, df_summary, new_markers):
        self.table_model.set_data(df_summary)

        existing_keys = set(f"{m['time']}_{m['type']}" for m in self.current_markers)
        for m in new_markers:
            key = f"{m['time']}_{m['type']}"
            if key not in existing_keys:
                self.current_markers.append(m)
                existing_keys.add(key)

        self.current_markers.sort(key=lambda x: x["time"])

        js_code = f"updateData(null, null, {json.dumps(self.current_markers)});"
        self.web_view.page().runJavaScript(js_code)

        self.status_label.setText(f"Loaded {len(df_summary)} SMC events in range.")

    def _fetch_fs(self, t_start, t_end, px_min, px_max):
        self.status_label.setText("Fetching floorsheet data...")
        self.fs_worker = FetchFloorsheetWorker(
            self.db_connection, self.selected_symbol, t_start, t_end, px_min, px_max
        )
        self.fs_worker.finished_signal.connect(self._on_fs_loaded)
        self.fs_worker.error_signal.connect(self._on_fetch_error)
        self.fs_worker.start()

    @pyqtSlot(pd.DataFrame)
    def _on_fs_loaded(self, df):
        self.table_model.set_data(df)
        self.status_label.setText(f"Loaded {len(df)} trades.")

    @pyqtSlot(str)
    def _on_fetch_error(self, error_msg):
        self.status_label.setText(f"Error: {error_msg}")


if __name__ == "__main__":
    import sys
    from PyQt5.QtWidgets import QApplication

    app = QApplication(sys.argv)
    ow = OWTradingViewChart()
    ow.show()
    sys.exit(app.exec_())
