import os
import sys
import numpy as np
import pandas as pd
from datetime import datetime, timedelta
import networkx as nx
import community as community_louvain

from AnyQt.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QComboBox, QLabel, QPushButton,
    QMessageBox, QDateEdit, QGroupBox, QSizePolicy, QSplitter,
    QFormLayout, QFrame, QWidget, QTableWidget, QTableWidgetItem,
    QHeaderView, QTabWidget, QApplication, QSpinBox, QDoubleSpinBox,
    QGridLayout
)
from AnyQt.QtCore import Qt, QDate
from AnyQt.QtGui import QColor, QFont, QCursor

from orangewidget.widget import OWBaseWidget, Input
from orangewidget.settings import Setting
from Orange.widgets import gui

from orangecontrib.nepse.utils.duckdb_helpers import (
    DuckDBConnection, get_symbols
)

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.patches import FancyArrowPatch
from matplotlib.ticker import FuncFormatter


def format_nepali(x, pos):
    """Formats numbers into Nepali acronyms (K, L, Cr, Ar) retaining negative signs."""
    if abs(x) >= 1e9: return f"{x/1e9:g}Ar"
    if abs(x) >= 1e7: return f"{x/1e7:g}Cr"
    if abs(x) >= 1e5: return f"{x/1e5:g}L"
    if abs(x) >= 1e3: return f"{x/1e3:g}K"
    return f"{x:g}"

class OWClusterAnalyzer(OWBaseWidget):
    name = "Cluster Flow Analyzer"
    description = "Deep dive into cluster flows, detect off-market distribution, and analyze narrative"
    icon = "icons/community.svg"
    priority = 110
    category = "NEPSE"
    want_main_area = True
    want_control_area = True

    start_date: str = Setting("", schema_only=True)
    end_date: str = Setting("", schema_only=True)
    target_symbol: str = Setting("", schema_only=True)

    # Clustering hyper-parameters
    cluster_resolution: float = Setting(1.0, schema_only=True)
    min_cluster_nodes: int = Setting(3, schema_only=True)
    max_cluster_nodes: int = Setting(15, schema_only=True)

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    def __init__(self):
        super().__init__()
        
        self.db = None
        self.con = None
        self.all_symbols = []
        
        if not self.end_date:
            self.end_date = datetime.now().strftime("%Y-%m-%d")
        if not self.start_date:
            dt = datetime.now() - timedelta(days=30)
            self.start_date = dt.strftime("%Y-%m-%d")

        self.flow_df = pd.DataFrame()
        self.clusters = {}
        self.cluster_metrics = []
        self.cluster_names = {} # Map ID -> Name
        self.selected_cluster = None
        
        # Fast lookup dictionaries to prevent UI Lag
        self.flow_dict = {}
        self.broker_buy = {}
        self.broker_sell = {}
        
        self._build_control_area()
        self._build_main_area()

    def _build_control_area(self):
        self.controlArea.layout().setContentsMargins(4, 4, 4, 4)
        self.controlArea.layout().setSpacing(6)
        
        box_target = gui.widgetBox(self.controlArea, "Scan Target")
        box_target.setStyleSheet("QGroupBox { font-weight:bold; border:1px solid #ccc; border-radius:4px; margin-top:6px; } QGroupBox::title { subcontrol-origin:margin; left:6px; padding:0 2px; }")
        
        form = QFormLayout()
        form.setSpacing(4)
        form.setContentsMargins(4, 4, 4, 4)
        
        self.cb_symbol = QComboBox()
        self.cb_symbol.setEditable(True)
        self.cb_symbol.currentTextChanged.connect(self._on_symbol_changed)
        form.addRow("Symbol:", self.cb_symbol)

        self.de_start = QDateEdit()
        self.de_start.setCalendarPopup(True)
        self.de_start.setDate(QDate.fromString(self.start_date, "yyyy-MM-dd"))
        self.de_start.dateChanged.connect(self._on_dates_changed)
        form.addRow("From:", self.de_start)

        self.de_end = QDateEdit()
        self.de_end.setCalendarPopup(True)
        self.de_end.setDate(QDate.fromString(self.end_date, "yyyy-MM-dd"))
        self.de_end.dateChanged.connect(self._on_dates_changed)
        form.addRow("To:", self.de_end)
        
        box_target.layout().addLayout(form)

        quick_dates = QWidget()
        q_layout = QGridLayout(quick_dates)
        q_layout.setContentsMargins(4, 2, 4, 4)
        q_layout.setSpacing(2)
        
        btn_data = [("1w", 7), ("2w", 14), ("1m", 30), ("45d", 45), ("60d", 60), ("90d", 90)]
        for i, (label, days) in enumerate(btn_data):
            btn = QPushButton(label)
            btn.setStyleSheet("QPushButton { background:#e0e0e0; border-radius:2px; padding:3px; font-size:10px; } QPushButton:hover { background:#bdbdbd; }")
            btn.clicked.connect(lambda _, d=days: self._set_quick_date(d))
            row, col = divmod(i, 3)
            q_layout.addWidget(btn, row, col)
            
        box_target.layout().addWidget(quick_dates)

        box_tune = gui.widgetBox(self.controlArea, "Algorithm Tuning")
        box_tune.setStyleSheet("QGroupBox { font-weight:bold; border:1px solid #ccc; border-radius:4px; margin-top:6px; } QGroupBox::title { subcontrol-origin:margin; left:6px; padding:0 2px; }")
        t_layout = QFormLayout()
        t_layout.setSpacing(4)
        t_layout.setContentsMargins(4, 4, 4, 4)

        self.spin_res = QDoubleSpinBox()
        self.spin_res.setRange(0.1, 5.0)
        self.spin_res.setSingleStep(0.1)
        self.spin_res.setValue(self.cluster_resolution)
        self.spin_res.valueChanged.connect(lambda v: setattr(self, 'cluster_resolution', v))
        t_layout.addRow("Resolution:", self.spin_res)

        self.spin_min = QSpinBox()
        self.spin_min.setRange(1, 50)
        self.spin_min.setValue(self.min_cluster_nodes)
        self.spin_min.valueChanged.connect(lambda v: setattr(self, 'min_cluster_nodes', v))
        t_layout.addRow("Min nodes:", self.spin_min)

        self.spin_max = QSpinBox()
        self.spin_max.setRange(2, 100)
        self.spin_max.setValue(self.max_cluster_nodes)
        self.spin_max.valueChanged.connect(lambda v: setattr(self, 'max_cluster_nodes', v))
        t_layout.addRow("Max nodes:", self.spin_max)
        
        box_tune.layout().addLayout(t_layout)
        self.controlArea.layout().addStretch(1)

        self.btn_scan = QPushButton("Analyze Clusters")
        self.btn_scan.setStyleSheet(
            "QPushButton { background:#1976d2; color:white; font-weight:bold; "
            "border:none; border-radius:4px; padding:8px; font-size: 12px; } "
            "QPushButton:hover { background:#1565c0; } "
            "QPushButton:disabled { background:#bdbdbd; }"
        )
        self.btn_scan.clicked.connect(self._run_scan)
        self.controlArea.layout().addWidget(self.btn_scan)
        
    def _build_main_area(self):
        splitter = QSplitter(Qt.Vertical)
        self.mainArea.layout().addWidget(splitter)
        
        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0,0,0,0)
        top_layout.addWidget(QLabel("<b>Clusters Overview</b>"))
        
        self.tbl_master = QTableWidget()
        self.tbl_master.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_master.setSelectionMode(QTableWidget.SingleSelection)
        self.tbl_master.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_master.itemSelectionChanged.connect(self._on_master_selection)
        top_layout.addWidget(self.tbl_master)
        splitter.addWidget(top_widget)
        
        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0,0,0,0)
        
        self.tabs = QTabWidget()
        
        # Tab 1: Math & Analytics (Replaces Text Narrative)
        self.canvas_profiler = FigureCanvas(Figure(figsize=(9,5)))
        self.tabs.addTab(self.canvas_profiler, "Behavior & Inter-Cluster")
        
        # Tab 2: Sankey Alternative
        self.canvas_flow = FigureCanvas(Figure(figsize=(8,5)))
        self.tabs.addTab(self.canvas_flow, "Flow Diagram")
        
        # Tab 3: Member Net Positions
        self.canvas_members = FigureCanvas(Figure(figsize=(8,5)))
        self.tabs.addTab(self.canvas_members, "Member Positions")
        
        # Tab 4: Restored 2-pane Adjacency Matrix
        self.canvas_heatmap = FigureCanvas(Figure(figsize=(8,4)))
        self.tabs.addTab(self.canvas_heatmap, "Adjacency Matrix")

        bottom_layout.addWidget(self.tabs)
        splitter.addWidget(bottom_widget)
        splitter.setSizes([200, 600])

    def _on_symbol_changed(self, text):
        upper = text.upper()
        if upper != text:
            self.cb_symbol.blockSignals(True)
            self.cb_symbol.setCurrentText(upper)
            self.cb_symbol.blockSignals(False)
        self.target_symbol = upper

    def _on_dates_changed(self):
        self.start_date = self.de_start.date().toString("yyyy-MM-dd")
        self.end_date = self.de_end.date().toString("yyyy-MM-dd")

    def _set_quick_date(self, days):
        end = self.de_end.date()
        start = end.addDays(-days)
        self.de_start.setDate(start)
        self._on_dates_changed()
        self._run_scan()

    @Inputs.db_connection
    def set_db_connection(self, conn: DuckDBConnection):
        self.db = conn
        if self.db is not None:
            self.con = self.db
            self._load_symbols()
        else:
            self.con = None

    def _load_symbols(self):
        try:
            syms = get_symbols(self.con)
            self.cb_symbol.blockSignals(True)
            self.cb_symbol.clear()
            self.cb_symbol.addItems([""] + syms)
            if self.target_symbol in syms:
                self.cb_symbol.setCurrentText(self.target_symbol)
            self.cb_symbol.blockSignals(False)
        except Exception as e:
            print("Error loading symbols:", e)

    def _run_scan(self):
        if not self.con or not self.target_symbol:
            QMessageBox.warning(self, "Warning", "Please select a symbol and connect DB.")
            return
            
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("Analyzing...")
        self.tbl_master.clearContents()
        self.tbl_master.setRowCount(0)
        
        QApplication.setOverrideCursor(Qt.WaitCursor)
        QApplication.processEvents() 
        
        try:
            sql = """
            SELECT CAST(buyer_broker_id AS VARCHAR) as buyer_broker,
                   CAST(seller_broker_id AS VARCHAR) as seller_broker,
                   SUM(volume) as total_qty
            FROM daily_bilateral_flows
            WHERE symbol = ? AND trade_date >= ? AND trade_date <= ?
            GROUP BY 1, 2
            """
            df = self.con.query_df(sql, (self.target_symbol, self.start_date, self.end_date))
            
            if df.empty:
                QMessageBox.information(self, "No Data", "No bilateral flow data found for this range.")
                return

            params = {
                'res': self.cluster_resolution,
                'min_n': self.min_cluster_nodes,
                'max_n': self.max_cluster_nodes
            }
            
            self.flow_df, self.clusters, self.cluster_metrics = self._compute_backend(df, params)
            
            # Map IDs to friendly names for visualizations
            self.cluster_names = {m['id']: m['name'] for m in self.cluster_metrics}
            
            self.flow_dict = {(r.seller_broker, r.buyer_broker): r.total_qty for r in self.flow_df.itertuples()}
            self.broker_buy = self.flow_df.groupby('buyer_broker')['total_qty'].sum().to_dict()
            self.broker_sell = self.flow_df.groupby('seller_broker')['total_qty'].sum().to_dict()

            self._populate_master_table()
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Computation failed: {str(e)}")
            
        finally:
            self.btn_scan.setEnabled(True)
            self.btn_scan.setText("Analyze Clusters")
            QApplication.restoreOverrideCursor() 

    @staticmethod
    def _compute_backend(df, p):
        G = nx.DiGraph()
        for r in df.itertuples():
            if r.buyer_broker != r.seller_broker:
                G.add_edge(r.seller_broker, r.buyer_broker, weight=r.total_qty)

        clusters = {}
        if G.number_of_nodes() > 0:
            G_und = G.to_undirected()
            partition = community_louvain.best_partition(G_und, weight='weight', resolution=p['res'])
            
            by_cid = {}
            for node, c in partition.items():
                by_cid.setdefault(c, []).append(node)

            next_cid = max(partition.values()) + 1
            for c_id, members in by_cid.items():
                n = len(members)
                if n < p['min_n']:
                    for node in members: clusters[node] = -1
                elif n <= p['max_n']:
                    for node in members: clusters[node] = c_id
                else:
                    sub = G_und.subgraph(members).copy()
                    if sub.number_of_nodes() < 2:
                        for node in members: clusters[node] = -1
                        continue
                    sub_p = community_louvain.best_partition(sub, weight='weight', resolution=p['res']+0.5)
                    sub_by = {}
                    for node, sc in sub_p.items(): sub_by.setdefault(sc, []).append(node)
                    
                    for sub_members in sub_by.values():
                        k = len(sub_members)
                        if k < p['min_n']:
                            for node in sub_members: clusters[node] = -1
                        elif k <= p['max_n']:
                            for node in sub_members: clusters[node] = next_cid
                            next_cid += 1
                        else:
                            for node in sub_members: clusters[node] = c_id

        metrics_map = {}
        for c_id in set(clusters.values()):
            metrics_map[c_id] = {"id": c_id, "nodes": [], "intra_vol": 0, "inflow": 0, "outflow": 0}
            
        for node, c_id in clusters.items():
            metrics_map[c_id]["nodes"].append(node)
            
        for r in df.itertuples():
            b, s, q = r.buyer_broker, r.seller_broker, r.total_qty
            cb, cs = clusters.get(b, -1), clusters.get(s, -1)
            
            if cb not in metrics_map: metrics_map[cb] = {"id": cb, "nodes":[], "intra_vol":0, "inflow":0, "outflow":0}
            if cs not in metrics_map: metrics_map[cs] = {"id": cs, "nodes":[], "intra_vol":0, "inflow":0, "outflow":0}
            
            if cb == cs:
                metrics_map[cb]["intra_vol"] += q
            else:
                metrics_map[cb]["inflow"] += q
                metrics_map[cs]["outflow"] += q
                
        metrics = []
        c_idx = 1
        for m in sorted(metrics_map.values(), key=lambda x: x['intra_vol'] + x['inflow'] + x['outflow'], reverse=True):
            m['net_flow'] = m['inflow'] - m['outflow']
            m['total_activity'] = m['intra_vol'] + m['inflow'] + m['outflow']
            out_t = m['intra_vol'] + m['outflow']
            m['leakage'] = (m['outflow'] / out_t * 100) if out_t > 0 else 0
            
            if m['id'] == -1 or m['total_activity'] == 0:
                m['name'] = "Others"
            else:
                m['name'] = f"Group {c_idx} ({len(m['nodes'])} Nodes)"
                c_idx += 1
            metrics.append(m)
            
        return df, clusters, metrics

    def _populate_master_table(self):
        self.tbl_master.clear()
        cols = ["Group", "Nodes", "Intra-Vol", "Inflow (Bought)", "Outflow (Sold)", "Net Flow", "Leakage %"]
        self.tbl_master.setColumnCount(len(cols))
        self.tbl_master.setHorizontalHeaderLabels(cols)
        self.tbl_master.setRowCount(len(self.cluster_metrics))
        
        for i, m in enumerate(self.cluster_metrics):
            self.tbl_master.setItem(i, 0, QTableWidgetItem(m['name']))
            self.tbl_master.setItem(i, 1, QTableWidgetItem(str(len(m['nodes']))))
            self.tbl_master.setItem(i, 2, QTableWidgetItem(f"{m['intra_vol']:,.0f}"))
            self.tbl_master.setItem(i, 3, QTableWidgetItem(f"{m['inflow']:,.0f}"))
            self.tbl_master.setItem(i, 4, QTableWidgetItem(f"{m['outflow']:,.0f}"))
            
            net_item = QTableWidgetItem(f"{m['net_flow']:,.0f}")
            net_item.setForeground(QColor("#2e7d32") if m['net_flow'] > 0 else QColor("#c62828"))
            self.tbl_master.setItem(i, 5, net_item)
            
            leak_item = QTableWidgetItem(f"{m['leakage']:.1f}%")
            if m['leakage'] > 60: leak_item.setForeground(QColor("#c62828"))
            self.tbl_master.setItem(i, 6, leak_item)
            
        self.tbl_master.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

    def _on_master_selection(self):
        selected = self.tbl_master.selectedItems()
        if not selected: return
        self.selected_cluster = self.cluster_metrics[selected[0].row()]
        
        self._render_profiler(self.selected_cluster)
        self._render_flow_network(self.selected_cluster)
        self._render_members_chart(self.selected_cluster)
        self._render_heatmap(self.selected_cluster)

    def _render_profiler(self, m):
        """ 
        Replaces the Text Narrative with Hard Math Visuals:
        1. Buy vs Sell Imbalance (Flags Off-Market Transfers visually)
        2. Inter-Cluster Collaboration (Shows exactly who they trade with)
        """
        self.canvas_profiler.figure.clear()
        
        if not m['nodes']:
            ax = self.canvas_profiler.figure.add_subplot(111)
            ax.text(0.5, 0.5, "No internal nodes to profile.", ha='center', va='center')
            self.canvas_profiler.draw()
            return

        # --- PLOT 1: INVENTORY IMBALANCE (OFF-MARKET DETECTOR) ---
        ax1 = self.canvas_profiler.figure.add_subplot(121)
        
        buys = []
        sells = []
        labels = []
        
        for n in m['nodes']:
            b = self.broker_buy.get(n, 0)
            s = self.broker_sell.get(n, 0)
            buys.append(b)
            sells.append(s)
            labels.append(n)
            
        max_val = max(max(buys + [0]), max(sells + [0]))
        
        # Color nodes: Red if selling >> buying (off-market transfer highly likely)
        colors = []
        for b, s in zip(buys, sells):
            if s > (b * 1.5) and s > (m['total_activity'] * 0.05): colors.append('#c62828') # Suspicious Distribution
            elif b > (s * 1.5) and b > (m['total_activity'] * 0.05): colors.append('#2e7d32') # Heavy Accumulation
            else: colors.append('#757575') # Normal Trading
            
        ax1.scatter(buys, sells, c=colors, s=60, alpha=0.7, edgecolors='black')
        
        # y = x line (Neutral balance)
        ax1.plot([0, max_val], [0, max_val], 'k--', alpha=0.3, label="Balanced (Buy=Sell)")
        
        # Annotate outliers
        for i, txt in enumerate(labels):
            if colors[i] != '#757575': # Only label the extremes
                ax1.annotate(txt, (buys[i], sells[i]), xytext=(5, 5), textcoords='offset points', fontsize=8, fontweight='bold')
                
        ax1.set_xlabel("Total Broker Buys")
        ax1.set_ylabel("Total Broker Sells")
        ax1.set_title("Inventory Imbalance (Off-Market / Dump Detector)", fontsize=10, pad=10)
        ax1.grid(True, alpha=0.2)

        # --- PLOT 2: INTER-CLUSTER COLLABORATION ---
        ax2 = self.canvas_profiler.figure.add_subplot(122)
        
        inter_flows = {} # target_cluster_id -> {'bought_from': vol, 'sold_to': vol}
        
        for r in self.flow_df.itertuples():
            cb = self.clusters.get(r.buyer_broker, -1)
            cs = self.clusters.get(r.seller_broker, -1)
            
            # They bought from another cluster
            if cb == m['id'] and cs != m['id']:
                if cs not in inter_flows: inter_flows[cs] = {'b':0, 's':0}
                inter_flows[cs]['b'] += r.total_qty
                
            # They sold to another cluster
            elif cs == m['id'] and cb != m['id']:
                if cb not in inter_flows: inter_flows[cb] = {'b':0, 's':0}
                inter_flows[cb]['s'] += r.total_qty
                
        # Sort by highest engagement
        top_clusters = sorted(inter_flows.items(), key=lambda x: x[1]['b'] + x[1]['s'], reverse=True)[:5]
        
        if top_clusters:
            c_names = [self.cluster_names.get(cid, f"Grp {cid}") for cid, _ in top_clusters]
            b_vols = [v['b'] for _, v in top_clusters]
            s_vols = [v['s'] for _, v in top_clusters]
            
            x = np.arange(len(c_names))
            width = 0.35
            
            ax2.bar(x - width/2, b_vols, width, label='Absorbed from (Buys)', color='#2e7d32')
            ax2.bar(x + width/2, s_vols, width, label='Distributed to (Sells)', color='#c62828')
            
            ax2.set_xticks(x)
            # Remove the " (X Nodes)" part for much cleaner labels
            short_names = [n.split(' (')[0] for n in c_names]
            ax2.set_xticklabels(short_names, rotation=20, ha='right', fontsize=9, fontweight='bold')
            ax2.set_title("Inter-Cluster Interactions", fontsize=10, pad=10)
            ax2.legend(fontsize=8)
            ax2.grid(axis='y', alpha=0.2)
        else:
            ax2.text(0.5, 0.5, "No significant inter-cluster activity", ha='center', va='center')

        # Apply Nepali formatters to both Profiler axes to fix huge numbers
        formatter = FuncFormatter(format_nepali)
        ax1.xaxis.set_major_formatter(formatter)
        ax1.yaxis.set_major_formatter(formatter)
        ax2.yaxis.set_major_formatter(formatter)

        self.canvas_profiler.figure.tight_layout()
        self.canvas_profiler.draw()

    def _render_flow_network(self, m):
        self.canvas_flow.figure.clear()
        ax = self.canvas_flow.figure.add_subplot(111)
        ax.axis('off')
        
        if not m['nodes']:
            ax.text(0.5, 0.5, "Select a valid cluster.", ha='center', va='center')
            self.canvas_flow.draw()
            return

        sources = {} 
        dests = {}   
        intra = {}
        
        for r in self.flow_df.itertuples():
            b, s, q = r.buyer_broker, r.seller_broker, r.total_qty
            cb, cs = self.clusters.get(b, -1), self.clusters.get(s, -1)
            
            if cb == m['id'] and cs != m['id']: sources[s] = sources.get(s, 0) + q
            elif cs == m['id'] and cb != m['id']: dests[b] = dests.get(b, 0) + q
            elif cb == m['id'] and cs == m['id']: intra[(s, b)] = intra.get((s, b), 0) + q
                
        top_src = sorted(sources.items(), key=lambda x: x[1], reverse=True)[:5]
        top_dst = sorted(dests.items(), key=lambda x: x[1], reverse=True)[:5]
        members = list(m['nodes'])

        pos = {}
        y_space = 1.0
        
        for i, (node, _) in enumerate(top_src): pos[f"S_{node}"] = (0, y_space * (len(top_src)/2 - i))
        for i, node in enumerate(members): pos[f"M_{node}"] = (1, y_space * (len(members)/2 - i))
        for i, (node, _) in enumerate(top_dst): pos[f"D_{node}"] = (2, y_space * (len(top_dst)/2 - i))
        
        max_vol = self.flow_df['total_qty'].max()
        if max_vol == 0: max_vol = 1

        def draw_edge(n1, n2, vol, color):
            p1, p2 = pos.get(n1), pos.get(n2)
            if p1 and p2:
                w = max(0.5, (vol / max_vol) * 15)
                arrow = FancyArrowPatch(p1, p2, connectionstyle="arc3,rad=0.1", 
                                        color=color, alpha=0.4, linewidth=w, mutation_scale=15)
                ax.add_patch(arrow)

        for s_node, _ in top_src:
            for m_node in members:
                v = self.flow_dict.get((s_node, m_node), 0)
                if v > 0: draw_edge(f"S_{s_node}", f"M_{m_node}", v, "#2e7d32")
                
        for d_node, _ in top_dst:
            for m_node in members:
                v = self.flow_dict.get((m_node, d_node), 0)
                if v > 0: draw_edge(f"M_{m_node}", f"D_{d_node}", v, "#c62828")
                
        for (s_node, b_node), v in intra.items():
            if v > 0: draw_edge(f"M_{s_node}", f"M_{b_node}", v, "#1976d2")

        for n_id, (x, y) in pos.items():
            real_node = n_id.split('_')[1]
            c = "#ff9800" if x==0 else "#03a9f4" if x==1 else "#9c27b0"
            ax.scatter(x, y, s=400, color=c, zorder=5, edgecolors='black')
            lbl = f"Ext: {real_node}" if x != 1 else f"Broker {real_node}"
            ax.text(x, y + 0.15, lbl, ha='center', va='bottom', fontsize=9, fontweight='bold', zorder=10)

        ax.set_title("Bipartite Network Flow", pad=10)
        ax.set_xlim(-0.5, 2.5)
        self.canvas_flow.figure.tight_layout()
        self.canvas_flow.draw()

    def _render_members_chart(self, m):
        self.canvas_members.figure.clear()
        ax = self.canvas_members.figure.add_subplot(111)
        
        if not m['nodes']:
            self.canvas_members.draw()
            return
            
        stats = []
        for n in m['nodes']:
            buy = self.broker_buy.get(n, 0)
            sell = self.broker_sell.get(n, 0)
            stats.append({'broker': n, 'buy': buy, 'sell': sell, 'net': buy - sell})
            
        stats.sort(key=lambda x: x['buy'] + x['sell']) 
        
        y_pos = np.arange(len(stats))
        brokers = [f"B:{s['broker']}" for s in stats]
        buys = [s['buy'] for s in stats]
        sells = [-s['sell'] for s in stats] 
        nets = [s['net'] for s in stats]

        ax.barh(y_pos, buys, color='#4caf50', label='Total Bought')
        ax.barh(y_pos, sells, color='#f44336', label='Total Sold')
        
        ax.scatter(nets, y_pos, color='black', zorder=5, label='Net Position', marker='D')

        ax.set_yticks(y_pos)
        ax.set_yticklabels(brokers, fontweight='bold')
        ax.axvline(0, color='black', linewidth=1.2)
        ax.set_xlabel("Volume (Shares)")
        ax.set_title(f"Member Positions Analysis: {m['name']}")
        ax.legend(loc='lower right')
        
        max_val = max([abs(b) for b in buys] + [abs(s) for s in sells])
        if max_val > 0:
            ax.set_xlim(-max_val * 1.1, max_val * 1.1)

        # Apply the Nepali Formatter to remove the scientific notation
        ax.xaxis.set_major_formatter(FuncFormatter(format_nepali))

        self.canvas_members.figure.tight_layout()
        self.canvas_members.draw()

    def _render_heatmap(self, m):
        self.canvas_heatmap.figure.clear()
        if not m['nodes'] or len(m['nodes']) < 2:
            self.canvas_heatmap.draw()
            return

        n_len = len(m['nodes'])
        idx_map = {n: i for i, n in enumerate(m['nodes'])}
        
        # Restore both matrices
        mat_full = np.zeros((n_len, n_len))
        mat_nowash = np.zeros((n_len, n_len))
        
        for r in self.flow_df.itertuples():
            b, s, q = r.buyer_broker, r.seller_broker, r.total_qty
            if b in idx_map and s in idx_map:
                mat_full[idx_map[s], idx_map[b]] += q
                if b != s:
                    mat_nowash[idx_map[s], idx_map[b]] += q

        # Plot 1: All Trades
        ax1 = self.canvas_heatmap.figure.add_subplot(121)
        cax1 = ax1.imshow(mat_full, cmap='Blues', interpolation='nearest')
        ax1.set_xticks(np.arange(n_len))
        ax1.set_yticks(np.arange(n_len))
        ax1.set_xticklabels(m['nodes'], rotation=90, fontsize=8)
        ax1.set_yticklabels(m['nodes'], fontsize=8)
        ax1.set_xlabel("Buyer", fontweight='bold')
        ax1.set_ylabel("Seller", fontweight='bold')
        ax1.set_title("All Internal Trades", fontsize=10)
        self.canvas_heatmap.figure.colorbar(cax1, ax=ax1, fraction=0.046, pad=0.04)

        # Plot 2: Excluding Self Trades
        ax2 = self.canvas_heatmap.figure.add_subplot(122)
        cax2 = ax2.imshow(mat_nowash, cmap='Oranges', interpolation='nearest')
        ax2.set_xticks(np.arange(n_len))
        ax2.set_yticks(np.arange(n_len))
        ax2.set_xticklabels(m['nodes'], rotation=90, fontsize=8)
        ax2.set_yticklabels(m['nodes'], fontsize=8)
        ax2.set_xlabel("Buyer", fontweight='bold')
        ax2.set_ylabel("Seller", fontweight='bold')
        ax2.set_title("Excluding Self-Trades", fontsize=10)
        self.canvas_heatmap.figure.colorbar(cax2, ax=ax2, fraction=0.046, pad=0.04)
        
        self.canvas_heatmap.figure.tight_layout()
        self.canvas_heatmap.draw()


# ==========================================
# Standalone Runner for Testing
# ==========================================
if __name__ == "__main__":
    from AnyQt.QtWidgets import QApplication
    import sys
    
    app = QApplication(sys.argv)
    ow = OWClusterAnalyzer()
    ow.show()
    ow.raise_()
    sys.exit(app.exec())