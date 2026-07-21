import os
import sys
import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

from AnyQt.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QComboBox, QLabel, QPushButton,
    QMessageBox, QDateEdit, QGroupBox, QSizePolicy, QSplitter,
    QFormLayout, QFrame, QWidget, QTableWidget, QTableWidgetItem,
    QHeaderView, QLineEdit, QCompleter, QCheckBox, QSpinBox,
    QStackedWidget, QTabWidget, QApplication, QGridLayout, QDoubleSpinBox,
)
from AnyQt.QtCore import Qt, QDate, QStringListModel, QTimer
from AnyQt.QtGui import QColor, QFont

from orangewidget.widget import OWBaseWidget, Input
from orangewidget.settings import Setting
from Orange.widgets import gui
from Orange.widgets.utils.concurrent import ThreadExecutor, FutureWatcher

from orangecontrib.nepse.utils.duckdb_helpers import (
    DuckDBConnection, get_symbols, get_trading_dates, get_company_map,
    get_sectors, get_trades, compute_free_float_map, ensure_macro_store,
    sync_nepsetrading_data, macro_logger,
)
from orangecontrib.nepse.widgets.ow_analysis import compute_gini

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
import matplotlib.dates as mdates

# ---------------------------------------------------------------
# Constants
# ---------------------------------------------------------------
HISTORICAL_LOOKBACK = 30
DEFAULT_MIN_HISTORY_DAYS = 30  # default min prior trading days for Z-score baseline eligibility
COLLUSION_LOOKBACK = 30  # trading days for broker pair concentration (Engine B)
RETAIL_TRADE_THRESHOLD = 50000  # Rs threshold: trades below this are "retail" (Engine C)
COLLUSION_MIN_SHARE = 0.01  # brokers below this share of symbol volume are excluded from broker graphs
COLLUSION_CORR_THRESHOLD = 0.3  # Pearson r threshold for broker correlation edges
LARGE_TRADE_PERCENTILE = 90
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
NON_SORTABLE = {"Symbol"}

# ---------------------------------------------------------------
# MultiCompleterLineEdit (copied from Market Glance)
# ---------------------------------------------------------------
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


# ==============================================================
# BucketStore — persistent cache for closed-day 15-min buckets
# ==============================================================

class BucketStore:
    """Persistent cache for 15-min bucket data.

    Once a trading day is closed, its buckets never change. This store
    caches computed buckets in the bucket_cache table so that subsequent
    scans (and multi-day trend views) avoid redundant compute_15min_buckets
    calls for historical days. Only the current target day needs fresh
    computation.
    """

    def __init__(self, con):
        self._con = con

    def get(self, symbol: str, date: str) -> pd.DataFrame | None:
        """Fetch cached buckets for one symbol+date. Returns None if missing."""
        try:
            df = self._con.query_df(
                "SELECT * FROM bucket_cache WHERE symbol = ? AND trade_date = ? ORDER BY bucket_15",
                (symbol, date)
            )
            if df.empty:
                return None
            return df
        except Exception:
            return None

    def put(self, symbol: str, date: str, buckets: pd.DataFrame,
            large_threshold: float):
        """Store computed buckets for one symbol+date."""
        if buckets.empty:
            return
        df = buckets.copy()
        df["symbol"] = symbol
        df["trade_date"] = date
        df["large_threshold_used"] = large_threshold
        cols = [
            "symbol", "trade_date", "bucket_15",
            "n_trades", "total_volume", "total_turnover", "close_price",
            "up_tick_volume", "down_tick_volume", "net_tick_volume",
            "large_trade_volume", "small_trade_volume", "large_trade_ratio",
            "median_trade_size", "max_single_trade_volume",
            "avg_price", "bucket_ts", "large_threshold_used",
        ]
        missing = [c for c in cols if c not in df.columns]
        for c in missing:
            df[c] = None
        try:
            cursor = self._con.get_cursor()
            cursor.execute("DELETE FROM bucket_cache WHERE symbol = ? AND trade_date = ?",
                           (symbol, date))
            cursor.register("_bc_tmp", df[cols])
            cursor.execute("""
                INSERT INTO bucket_cache SELECT * FROM _bc_tmp
            """)
        except Exception:
            pass

    def get_bulk(self, symbols: list[str], start_date: str, end_date: str
                 ) -> pd.DataFrame:
        """Bulk-load cached buckets for many symbols across a date range."""
        if not symbols:
            return pd.DataFrame()
        placeholders = ",".join("?" for _ in symbols)
        try:
            return self._con.query_df(f"""
                SELECT * FROM bucket_cache
                WHERE symbol IN ({placeholders})
                  AND trade_date BETWEEN ? AND ?
                ORDER BY symbol, trade_date, bucket_15
            """, (*symbols, start_date, end_date))
        except Exception:
            return pd.DataFrame()

    def get_dates_cached(self, symbol: str, dates: list[str]) -> set:
        """Return subset of dates that are already cached for this symbol."""
        if not dates:
            return set()
        placeholders = ",".join("?" for _ in dates)
        try:
            df = self._con.query_df(f"""
                SELECT DISTINCT trade_date FROM bucket_cache
                WHERE symbol = ? AND trade_date IN ({placeholders})
            """, (symbol, *dates))
            return set(str(d) for d in df["trade_date"])
        except Exception:
            return set()


# ==============================================================
# Layer 1-3 calculation functions (untouched)
# ==============================================================

def reconstruct_trades(df: pd.DataFrame) -> pd.DataFrame:
    """Merge consecutive same-price trades into parent orders."""
    if df.empty:
        return df
    work = df.sort_values("tradeTime").copy()
    work["contractId_int"] = pd.to_numeric(work["contractId"], errors="coerce")
    work["rate_shift"] = work["contractRate"].diff().abs()
    work["time_diff"] = work["tradeTime"].diff().dt.total_seconds()
    work["id_diff"] = work["contractId_int"].diff()
    work["new_parent"] = (
        (work["rate_shift"] > 0.001) |
        (work["time_diff"] > 30) |
        (work["id_diff"] != 1)
    ).fillna(True).astype(int)
    work["parent_id"] = work["new_parent"].cumsum()
    parents = work.groupby("parent_id", as_index=False).agg(
        tradeTime=("tradeTime", "first"),
        contractRate=("contractRate", "first"),
        contractQuantity=("contractQuantity", "sum"),
        contractAmount=("contractAmount", "sum"),
    )
    return parents


def compute_tick_direction(df: pd.DataFrame) -> pd.DataFrame:
    """Assign tick direction (+1/-1/0) via tick test (vectorized)."""
    if df.empty or len(df) < 2:
        df = df.copy()
        df["tick_dir"] = 0
        return df
    df = df.sort_values("tradeTime").copy()
    df["tick_dir"] = np.sign(df["contractRate"].diff())
    df["tick_dir"] = df["tick_dir"].replace(0, np.nan).ffill().fillna(0).astype(int)
    return df


def compute_15min_buckets(trades: pd.DataFrame, large_threshold: float) -> pd.DataFrame:
    """Compute Layer 1 + 2 metrics per 15-min bucket (vectorized).

    Direction is classified by comparing close_price to bucket VWAP:
    close >= VWAP → up (accumulation), close < VWAP → down (distribution).
    This avoids the tick-test flaw where flat prices ffill stale direction.
    """
    if trades.empty:
        return pd.DataFrame()
    recon = reconstruct_trades(trades)
    if recon.empty:
        return pd.DataFrame()
    recon["bucket_15"] = recon["tradeTime"].dt.floor("15min")
    recon["bucket_ts"] = recon["bucket_15"].dt.time.astype(str)
    recon["large_vol"] = recon["contractQuantity"].where(
        recon["contractQuantity"] >= large_threshold, 0
    )

    buckets = recon.groupby("bucket_15", sort=True).agg(
        n_trades=("contractQuantity", "size"),
        total_volume=("contractQuantity", "sum"),
        total_turnover=("contractAmount", "sum"),
        close_price=("contractRate", "last"),
        avg_price=("contractRate", "mean"),
        large_trade_volume=("large_vol", "sum"),
        median_trade_size=("contractQuantity", "median"),
        max_single_trade_volume=("contractQuantity", "max"),
        bucket_ts=("bucket_ts", "first"),
    ).reset_index()

    # VWAP-based direction: classify entire bucket volume as up/down
    vol_pos = buckets["total_volume"] > 0
    buckets["bucket_vwap"] = np.where(
        vol_pos,
        buckets["total_turnover"].to_numpy() / buckets["total_volume"].to_numpy(),
        0.0
    )
    buckets["up_tick_volume"] = np.where(
        vol_pos & (buckets["close_price"] >= buckets["bucket_vwap"]),
        buckets["total_volume"], 0
    ).astype(int)
    buckets["down_tick_volume"] = np.where(
        vol_pos & (buckets["close_price"] < buckets["bucket_vwap"]),
        buckets["total_volume"], 0
    ).astype(int)
    buckets["net_tick_volume"] = (buckets["up_tick_volume"] - buckets["down_tick_volume"]).astype(int)
    buckets["small_trade_volume"] = (buckets["total_volume"] - buckets["large_trade_volume"]).astype(int)
    buckets["large_trade_ratio"] = np.where(
        vol_pos,
        buckets["large_trade_volume"].to_numpy() / buckets["total_volume"].to_numpy(),
        0.0
    )

    return buckets


def add_tod_normalization(buckets: pd.DataFrame, tod_stats: pd.DataFrame) -> pd.DataFrame:
    """Apply time-of-day z-score normalization."""
    if tod_stats.empty:
        buckets["size_zscore_tod"] = np.nan
        buckets["direction_zscore_tod"] = np.nan
        return buckets
    b = buckets.merge(tod_stats, on="bucket_ts", how="left")
    b["size_zscore_tod"] = np.where(
        b["hist_size_std"].fillna(0) > 0,
        (b["total_volume"] - b["hist_size_mean"]) / b["hist_size_std"], np.nan
    )
    b["direction_zscore_tod"] = np.where(
        b["hist_dir_std"].fillna(0) > 0,
        (b["net_tick_volume"] - b["hist_dir_mean"]) / b["hist_dir_std"], np.nan
    )
    drop_cols = [c for c in b.columns if c.startswith("hist_")]
    b = b.drop(columns=drop_cols)
    return b


def add_outlier_flags(buckets: pd.DataFrame, raw_trades: pd.DataFrame) -> pd.DataFrame:
    """Flag buckets dependent on single large trade, with neighbor corroboration."""
    raw_trades = raw_trades.copy()
    raw_trades["bucket_15"] = raw_trades["tradeTime"].dt.floor("15min")
    bv = raw_trades.groupby("bucket_15").agg(
        total_vol_raw=("contractQuantity", "sum"),
        max_trade_vol=("contractQuantity", "max"),
    ).reset_index()
    bv["vol_no_max"] = bv["total_vol_raw"] - bv["max_trade_vol"]
    if len(bv) >= 3:
        m_all, s_all = bv["total_vol_raw"].mean(), bv["total_vol_raw"].std(ddof=0)
        m_nm, s_nm = bv["vol_no_max"].mean(), bv["vol_no_max"].std(ddof=0)
        bv["size_zscore_all"] = np.where(s_all > 0, (bv["total_vol_raw"] - m_all) / s_all, 0)
        bv["size_zscore_no_max"] = np.where(s_nm > 0, (bv["vol_no_max"] - m_nm) / s_nm, 0)
    else:
        bv["size_zscore_all"] = 0
        bv["size_zscore_no_max"] = 0
    bv["is_outlier"] = (bv["size_zscore_all"] > 1.5) & (bv["size_zscore_no_max"] < 0.8)
    bv["is_elevated"] = bv["size_zscore_all"] > 1.0
    bv = bv.sort_values("bucket_15").reset_index(drop=True)
    bv["prior_bucket_corroborates"] = False
    prior_vol = bv["total_vol_raw"].shift(1)
    running_mean = bv["total_vol_raw"].expanding().mean().shift(1)
    corrob_mask = bv["is_outlier"] & (prior_vol > running_mean)
    bv.loc[corrob_mask, "prior_bucket_corroborates"] = True
    merge_cols = ["bucket_15", "size_zscore_all", "size_zscore_no_max",
                  "is_outlier", "is_elevated", "prior_bucket_corroborates"]
    result = buckets.merge(bv[merge_cols], on="bucket_15", how="left")
    return result


def precompute_tod_stats(con, symbol: str, start: str, end: str,
                         large_threshold: float) -> pd.DataFrame:
    """Precompute historical time-of-day stats for normalization."""
    trades_df = con.execute("""
        SELECT tradeTime, contractId, contractQuantity, contractRate, contractAmount
        FROM trades
        WHERE symbol = ? AND trade_date BETWEEN ? AND ?
        ORDER BY tradeTime
    """, (symbol, start, end)).df()
    if trades_df.empty:
        return pd.DataFrame()
    buckets = compute_15min_buckets(trades_df, large_threshold)
    if buckets.empty:
        return pd.DataFrame()
    stats = buckets.groupby("bucket_ts").agg(
        hist_size_mean=("total_volume", "mean"),
        hist_size_std=("total_volume", "std"),
        hist_dir_mean=("net_tick_volume", "mean"),
        hist_dir_std=("net_tick_volume", "std"),
        hist_count=("total_volume", "count"),
    ).reset_index()
    stats = stats[stats["hist_count"] >= 5].copy()
    return stats


def compute_tod_from_buckets(all_buckets: pd.DataFrame) -> pd.DataFrame:
    """Compute time-of-day stats from pre-computed buckets (no raw trades needed)."""
    if all_buckets.empty:
        return pd.DataFrame()
    stats = all_buckets.groupby("bucket_ts").agg(
        hist_size_mean=("total_volume", "mean"),
        hist_size_std=("total_volume", "std"),
        hist_dir_mean=("net_tick_volume", "mean"),
        hist_dir_std=("net_tick_volume", "std"),
        hist_count=("total_volume", "count"),
    ).reset_index()
    stats = stats[stats["hist_count"] >= 5].copy()
    return stats


def classify_campaign_phase(lockup_pct, collusion_idx, retail_ratio,
                            lead_weekly_net, total_volume,
                            sector_baselines: dict = None) -> str:
    """Classify a stock into one of 4 campaign phases.

    Reads the three engine outputs and applies threshold rules.
    When sector_baselines is provided, thresholds are sector-relative
    (multiple of sector mean) instead of hardcoded absolute values.
    Returns one of: Accumulation, Markup, Distribution, Dead, Neutral.
    """
    # Missing data guard
    if any(x is None for x in (lockup_pct, collusion_idx, retail_ratio)):
        return "Neutral"

    # State 4: Dead — negligible volume
    if total_volume and total_volume < 5000:
        return "Dead"

    # Sector-relative thresholds (fallback to absolute if missing or 0)
    if sector_baselines:
        lockup_mean = sector_baselines.get("lockup_mean", 0.0) or 5.0
        collusion_mean = sector_baselines.get("collusion_mean", 0.0) or 25.0
        retail_mean = sector_baselines.get("retail_mean", 0.0) or 45.0
        retail_std = sector_baselines.get("retail_std", 0.0) or 10.0
    else:
        lockup_mean = 5.0
        collusion_mean = 25.0
        retail_mean = 45.0
        retail_std = 10.0

    # State 3: Distribution — retail flooding (>1 std above sector mean), lead dumping
    if retail_ratio > retail_mean + retail_std and lead_weekly_net is not None and lead_weekly_net < 0:
        return "Distribution"

    # State 2: Markup — collusion >1.5x sector mean, retail below sector mean
    if collusion_idx > collusion_mean * 1.5 and retail_ratio < retail_mean:
        return "Markup"

    # State 1: Accumulation — lockup >1.5x sector mean, low collusion, retail absent
    if lockup_pct > lockup_mean * 1.5 and collusion_idx < collusion_mean and retail_ratio < retail_mean:
        return "Accumulation"

    return "Neutral"


class FlowMetricsCalculator:
    """Computes all flow metrics for a given symbol+date."""

    def __init__(self, con, symbol: str, date: str, large_threshold: float,
                 tod_stats: pd.DataFrame):
        self.con = con
        self.symbol = symbol
        self.date = date
        self.large_threshold = large_threshold
        self.tod_stats = tod_stats
        self.buckets = pd.DataFrame()
        self.metrics = {}

    def run(self) -> bool:
        try:
            trades_df = self.con.execute("""
                SELECT tradeTime, contractId, contractQuantity, contractRate, contractAmount
                FROM trades
                WHERE symbol = ? AND trade_date = ?
                ORDER BY tradeTime
            """, (self.symbol, self.date)).df()
            if trades_df.empty or len(trades_df) < 12:
                return False

            ohlc = {
                "open": float(trades_df["contractRate"].iloc[0]),
                "high": float(trades_df["contractRate"].max()),
                "low": float(trades_df["contractRate"].min()),
                "close": float(trades_df["contractRate"].iloc[-1]),
            }
            daily_change_pct = ((ohlc["close"] / ohlc["open"]) - 1) * 100
            is_upper = (abs(ohlc["high"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct >= 9.0
            is_lower = (abs(ohlc["low"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct <= -9.0
            circuit_type = "UPPER" if is_upper else ("LOWER" if is_lower else None)

            self.buckets = compute_15min_buckets(trades_df, self.large_threshold)
            if self.buckets.empty or len(self.buckets) < 2:
                return False

            self.buckets = add_tod_normalization(self.buckets, self.tod_stats)
            self.buckets = add_outlier_flags(self.buckets, trades_df)

            b = self.buckets.dropna(subset=["direction_zscore_tod", "size_zscore_tod"])
            if len(b) < 2:
                return False

            dir_vals = b["direction_zscore_tod"].values
            size_vals = b["size_zscore_tod"].values
            cum_dir = np.cumsum(dir_vals)
            cum_size = np.cumsum(size_vals)

            # VR on log price returns (Lo-MacKinlay style)
            prices = b["close_price"].values.astype(float)
            log_rets = np.diff(np.log(np.maximum(prices, 1e-12)))
            cum_rets = np.cumsum(log_rets)
            vr_num = np.var(cum_rets, ddof=1) if len(cum_rets) > 1 else 1.0
            vr_den = len(cum_rets) * np.var(log_rets, ddof=1) if len(log_rets) > 1 else 1.0
            vr = vr_num / vr_den if vr_den > 0 else 1.0

            cum_dir_aligned = np.full(len(self.buckets), np.nan)
            cum_size_aligned = np.full(len(self.buckets), np.nan)
            cum_dir_aligned[b.index] = cum_dir
            cum_size_aligned[b.index] = cum_size

            self.metrics = {
                "symbol": self.symbol,
                "trade_date": self.date,
                "n_buckets": len(b),
                "cum_directional_sum": float(cum_dir[-1]),
                "cum_size_sum": float(cum_size[-1]),
                "variance_ratio": float(vr),
                "n_outlier_buckets": int(b["is_outlier"].sum()) if "is_outlier" in b.columns else 0,
                "outlier_pct": float(b["is_outlier"].mean() * 100) if "is_outlier" in b.columns else 0,
                "n_elevated_buckets": int(b["is_elevated"].sum()) if "is_elevated" in b.columns else 0,
                "elevated_pct": float(b["is_elevated"].mean() * 100) if "is_elevated" in b.columns else 0,
                "total_volume": int(b["total_volume"].sum()),
                "total_turnover": float(b["total_turnover"].sum()),
                "circuit_type": circuit_type,
                "daily_change_pct": daily_change_pct,
            }
            self.metrics["cum_dir_series"] = cum_dir_aligned.tolist()
            self.metrics["cum_size_series"] = cum_size_aligned.tolist()
            return True

        except Exception as e:
            print(f"FlowMetricsCalculator error: {e}", file=sys.stderr)
            return False

    def run_from_cache(self, buckets: pd.DataFrame, trades_df: pd.DataFrame) -> bool:
        """Compute metrics from pre-computed buckets and raw trades (no DB round-trip)."""
        try:
            if buckets.empty or len(buckets) < 2 or trades_df.empty or len(trades_df) < 12:
                return False

            ohlc = {
                "open": float(trades_df["contractRate"].iloc[0]),
                "high": float(trades_df["contractRate"].max()),
                "low": float(trades_df["contractRate"].min()),
                "close": float(trades_df["contractRate"].iloc[-1]),
            }
            daily_change_pct = ((ohlc["close"] / ohlc["open"]) - 1) * 100 if ohlc["open"] > 0 else 0.0
            is_upper = (abs(ohlc["high"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct >= 9.0
            is_lower = (abs(ohlc["low"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct <= -9.0
            circuit_type = "UPPER" if is_upper else ("LOWER" if is_lower else None)

            self.buckets = buckets.copy()
            self.buckets = add_tod_normalization(self.buckets, self.tod_stats)
            self.buckets = add_outlier_flags(self.buckets, trades_df)

            b = self.buckets.dropna(subset=["direction_zscore_tod", "size_zscore_tod"])
            if len(b) < 2:
                return False

            dir_vals = b["direction_zscore_tod"].values
            size_vals = b["size_zscore_tod"].values
            cum_dir = np.cumsum(dir_vals)
            cum_size = np.cumsum(size_vals)

            # VR on log price returns (Lo-MacKinlay style)
            prices = b["close_price"].values.astype(float)
            log_rets = np.diff(np.log(np.maximum(prices, 1e-12)))
            cum_rets = np.cumsum(log_rets)
            vr_num = np.var(cum_rets, ddof=1) if len(cum_rets) > 1 else 1.0
            vr_den = len(cum_rets) * np.var(log_rets, ddof=1) if len(log_rets) > 1 else 1.0
            vr = vr_num / vr_den if vr_den > 0 else 1.0

            cum_dir_aligned = np.full(len(self.buckets), np.nan)
            cum_size_aligned = np.full(len(self.buckets), np.nan)
            cum_dir_aligned[b.index] = cum_dir
            cum_size_aligned[b.index] = cum_size

            self.metrics = {
                "symbol": self.symbol,
                "trade_date": self.date,
                "n_buckets": len(b),
                "cum_directional_sum": float(cum_dir[-1]),
                "cum_size_sum": float(cum_size[-1]),
                "variance_ratio": float(vr),
                "n_outlier_buckets": int(b["is_outlier"].sum()) if "is_outlier" in b.columns else 0,
                "outlier_pct": float(b["is_outlier"].mean() * 100) if "is_outlier" in b.columns else 0,
                "n_elevated_buckets": int(b["is_elevated"].sum()) if "is_elevated" in b.columns else 0,
                "elevated_pct": float(b["is_elevated"].mean() * 100) if "is_elevated" in b.columns else 0,
                "total_volume": int(b["total_volume"].sum()),
                "total_turnover": float(b["total_turnover"].sum()),
                "circuit_type": circuit_type,
                "daily_change_pct": daily_change_pct,
            }
            self.metrics["cum_dir_series"] = cum_dir_aligned.tolist()
            self.metrics["cum_size_series"] = cum_size_aligned.tolist()
            return True

        except Exception as e:
            print(f"FlowMetricsCalculator cache error: {e}", file=sys.stderr)
            return False

    def run_with_preloaded(self, trades_df: pd.DataFrame) -> bool:
        """Compute metrics from pre-loaded raw trades (no DB query, buckets computed on-the-fly)."""
        try:
            if trades_df.empty or len(trades_df) < 12:
                return False

            ohlc = {
                "open": float(trades_df["contractRate"].iloc[0]),
                "high": float(trades_df["contractRate"].max()),
                "low": float(trades_df["contractRate"].min()),
                "close": float(trades_df["contractRate"].iloc[-1]),
            }
            daily_change_pct = ((ohlc["close"] / ohlc["open"]) - 1) * 100 if ohlc["open"] > 0 else 0.0
            is_upper = (abs(ohlc["high"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct >= 9.0
            is_lower = (abs(ohlc["low"] - ohlc["close"]) / ohlc["close"] < 0.005) and daily_change_pct <= -9.0
            circuit_type = "UPPER" if is_upper else ("LOWER" if is_lower else None)

            self.buckets = compute_15min_buckets(trades_df, self.large_threshold)
            if self.buckets.empty or len(self.buckets) < 2:
                return False

            self.buckets = add_tod_normalization(self.buckets, self.tod_stats)
            self.buckets = add_outlier_flags(self.buckets, trades_df)

            b = self.buckets.dropna(subset=["direction_zscore_tod", "size_zscore_tod"])
            if len(b) < 2:
                return False

            dir_vals = b["direction_zscore_tod"].values
            size_vals = b["size_zscore_tod"].values
            cum_dir = np.cumsum(dir_vals)
            cum_size = np.cumsum(size_vals)

            # VR on log price returns (Lo-MacKinlay style)
            prices = b["close_price"].values.astype(float)
            log_rets = np.diff(np.log(np.maximum(prices, 1e-12)))
            cum_rets = np.cumsum(log_rets)
            vr_num = np.var(cum_rets, ddof=1) if len(cum_rets) > 1 else 1.0
            vr_den = len(cum_rets) * np.var(log_rets, ddof=1) if len(log_rets) > 1 else 1.0
            vr = vr_num / vr_den if vr_den > 0 else 1.0

            cum_dir_aligned = np.full(len(self.buckets), np.nan)
            cum_size_aligned = np.full(len(self.buckets), np.nan)
            cum_dir_aligned[b.index] = cum_dir
            cum_size_aligned[b.index] = cum_size

            self.metrics = {
                "symbol": self.symbol,
                "trade_date": self.date,
                "n_buckets": len(b),
                "cum_directional_sum": float(cum_dir[-1]),
                "cum_size_sum": float(cum_size[-1]),
                "variance_ratio": float(vr),
                "n_outlier_buckets": int(b["is_outlier"].sum()) if "is_outlier" in b.columns else 0,
                "outlier_pct": float(b["is_outlier"].mean() * 100) if "is_outlier" in b.columns else 0,
                "n_elevated_buckets": int(b["is_elevated"].sum()) if "is_elevated" in b.columns else 0,
                "elevated_pct": float(b["is_elevated"].mean() * 100) if "is_elevated" in b.columns else 0,
                "total_volume": int(b["total_volume"].sum()),
                "total_turnover": float(b["total_turnover"].sum()),
                "circuit_type": circuit_type,
                "daily_change_pct": daily_change_pct,
            }
            self.metrics["cum_dir_series"] = cum_dir_aligned.tolist()
            self.metrics["cum_size_series"] = cum_size_aligned.tolist()
            return True

        except Exception as e:
            print(f"FlowMetricsCalculator preload error: {e}", file=sys.stderr)
            return False


# ==============================================================
# OWMarketFlowAnalyzer — revamped UI
# ==============================================================

class OWMarketFlowAnalyzer(OWBaseWidget):
    name = "Market Flow Analyzer"
    description = "15-min bucket flow metrics across symbols: sortable table + per-symbol drill-down chart"
    icon = "icons/community.svg"
    priority = 105
    category = "NEPSE"
    want_main_area = True
    want_control_area = True

    reference_date: str = Setting("", schema_only=True)
    hide_low_turnover: bool = Setting(True, schema_only=True)
    min_turnover: int = Setting(1000000, schema_only=True)
    min_history_days: int = Setting(DEFAULT_MIN_HISTORY_DAYS, schema_only=True)
    lookback_days: int = Setting(30, schema_only=True)
    skip_unknown_sectors: bool = Setting(True, schema_only=True)
    sector_filter_mode: str = Setting("Hide", schema_only=True)
    sector_filter_text: str = Setting("", schema_only=True)
    sector_filter_text: str = Setting("", schema_only=True)
    symbol_filter_mode: str = Setting("Hide", schema_only=True)
    symbol_filter_text: str = Setting("", schema_only=True)

    enable_highlight: bool = Setting(True, schema_only=True)
    hl_adj_lockup: float = Setting(1.0, schema_only=True)
    hl_retail_part: float = Setting(10.0, schema_only=True)
    hl_collusion: float = Setting(11.0, schema_only=True)
    hl_var_ratio: float = Setting(0.2, schema_only=True)

    class Inputs:
        db_connection = Input("DuckDB Connection", object)

    def __init__(self):
        super().__init__()
        if not self.reference_date:
            self.reference_date = datetime.now().strftime("%Y-%m-%d")

        self.db = None
        self.con = None
        self.all_symbols = []
        self.all_sectors = []
        self._scan_results = []
        self._calc_results = {}
        self._display_df = None
        self._display_cols = []
        self._sort_col = "Variance Ratio"
        self._sort_asc = False
        self._multi_sort_cols = []

        self._executor = ThreadExecutor(parent=self)
        self._watcher = None

        self._build_control_area()
        self._build_main_area()

    # ---------------------------------------------------------------
    # UI Build
    # ---------------------------------------------------------------

    def _build_control_area(self):
        # Date Settings
        date_box = gui.widgetBox(self.controlArea, "Date Settings")
        ref_row = gui.hBox(date_box)
        gui.label(ref_row, self, "Date:")
        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDate(QDate.fromString(self.reference_date, "yyyy-MM-dd"))
        self.date_edit.dateChanged.connect(self._on_date_changed)
        ref_row.layout().addWidget(self.date_edit)
        gui.button(
            date_box, self, "Set to Latest Trading Day",
            callback=self._set_latest_date,
        ).setStyleSheet("background: #e0e0e0; border-radius: 4px; padding: 4px;")

        # Filters
        filter_box = gui.widgetBox(self.controlArea, "Filters")

        # -- Min Turnover --
        turnover_row = gui.hBox(filter_box)
        self.cb_min_turnover = QCheckBox("Min Turnover <")
        self.cb_min_turnover.setChecked(self.hide_low_turnover)
        self.cb_min_turnover.toggled.connect(self._on_min_turnover_toggled)
        turnover_row.layout().addWidget(self.cb_min_turnover)
        self.spin_turnover = QSpinBox()
        self.spin_turnover.setRange(0, 100_000_000)
        self.spin_turnover.setSingleStep(500_000)
        self.spin_turnover.setValue(self.min_turnover)
        self.spin_turnover.valueChanged.connect(self._on_min_turnover_changed)
        turnover_row.layout().addWidget(self.spin_turnover)

        # -- Sectors --
        sec_row = gui.hBox(filter_box)
        gui.label(sec_row, self, "Sectors:")
        self.sec_mode_combo = QComboBox()
        self.sec_mode_combo.addItems(["Hide", "Show Only"])
        self.sec_mode_combo.setCurrentText(self.sector_filter_mode)
        self.sec_mode_combo.currentTextChanged.connect(self._on_sec_mode_changed)
        sec_row.layout().addWidget(self.sec_mode_combo)
        self.sec_input = MultiCompleterLineEdit([])
        self.sec_input.setText(self.sector_filter_text)
        self.sec_input.setPlaceholderText("Sector1, Sector2... (Enter)")
        self.sec_input.returnPressed.connect(self._on_sec_text_changed)
        filter_box.layout().addWidget(self.sec_input)

        # -- Symbols --
        sym_row = gui.hBox(filter_box)
        gui.label(sym_row, self, "Symbols:")
        self.sym_mode_combo = QComboBox()
        self.sym_mode_combo.addItems(["Hide", "Show Only"])
        self.sym_mode_combo.setCurrentText(self.symbol_filter_mode)
        self.sym_mode_combo.currentTextChanged.connect(self._on_sym_mode_changed)
        sym_row.layout().addWidget(self.sym_mode_combo)
        self.sym_input = MultiCompleterLineEdit([])
        self.sym_input.setText(self.symbol_filter_text)
        self.sym_input.setPlaceholderText("SYM1, SYM2... (Enter)")
        self.sym_input.returnPressed.connect(self._on_sym_text_changed)
        filter_box.layout().addWidget(self.sym_input)

        # -- Min History Days --
        hist_row = gui.hBox(filter_box)
        gui.label(hist_row, self, "Min History Days:")
        self.spin_hist = QSpinBox()
        self.spin_hist.setRange(5, 365)
        self.spin_hist.setValue(self.min_history_days)
        self.spin_hist.setToolTip(
            "Symbols with fewer prior trading days than this threshold "
            "will have Z-score columns marked as '—' (Insufficient History)"
        )
        self.spin_hist.valueChanged.connect(self._on_hist_days_changed)
        hist_row.layout().addWidget(self.spin_hist)
        self.lbl_hist_hint = QLabel(f"(needs {self.min_history_days}+ days)")
        self.lbl_hist_hint.setStyleSheet("color: #888; font-size: 9px;")
        hist_row.layout().addWidget(self.lbl_hist_hint)

        # -- Accumulation Lookback --
        lookback_row = gui.hBox(filter_box)
        gui.label(lookback_row, self, "Lookback (Trading Days):")
        self.spin_lookback = QSpinBox()
        self.spin_lookback.setRange(10, 365)
        self.spin_lookback.setValue(self.lookback_days)
        self.spin_lookback.valueChanged.connect(self._on_lookback_changed)
        lookback_row.layout().addWidget(self.spin_lookback)

        # -- Skip Unknown Sectors --
        skip_row = gui.hBox(filter_box)
        self.cb_skip_unknown = QCheckBox("Skip Unknown Sectors")
        self.cb_skip_unknown.setChecked(self.skip_unknown_sectors)
        self.cb_skip_unknown.toggled.connect(self._on_skip_unknown_toggled)
        skip_row.layout().addWidget(self.cb_skip_unknown)

        # Highlights
        hl_box = gui.widgetBox(self.controlArea, "Highlights")
        
        self.cb_hl_enable = QCheckBox("Enable Row Highlight")
        self.cb_hl_enable.setChecked(self.enable_highlight)
        self.cb_hl_enable.toggled.connect(self._on_hl_enable_toggled)
        hl_box.layout().addWidget(self.cb_hl_enable)
        
        hl_grid = QGridLayout()
        hl_box.layout().addLayout(hl_grid)
        
        hl_grid.addWidget(QLabel("Adj. Lockup >"), 0, 0)
        self.spin_hl_lockup = QDoubleSpinBox()
        self.spin_hl_lockup.setRange(0, 100)
        self.spin_hl_lockup.setSingleStep(0.5)
        self.spin_hl_lockup.setValue(self.hl_adj_lockup)
        self.spin_hl_lockup.valueChanged.connect(self._on_hl_lockup_changed)
        hl_grid.addWidget(self.spin_hl_lockup, 0, 1)
        
        hl_grid.addWidget(QLabel("Retail % >"), 1, 0)
        self.spin_hl_retail = QDoubleSpinBox()
        self.spin_hl_retail.setRange(0, 100)
        self.spin_hl_retail.setSingleStep(1.0)
        self.spin_hl_retail.setValue(self.hl_retail_part)
        self.spin_hl_retail.valueChanged.connect(self._on_hl_retail_changed)
        hl_grid.addWidget(self.spin_hl_retail, 1, 1)
        
        hl_grid.addWidget(QLabel("Collusion <"), 2, 0)
        self.spin_hl_collusion = QDoubleSpinBox()
        self.spin_hl_collusion.setRange(0, 100)
        self.spin_hl_collusion.setSingleStep(1.0)
        self.spin_hl_collusion.setValue(self.hl_collusion)
        self.spin_hl_collusion.valueChanged.connect(self._on_hl_collusion_changed)
        hl_grid.addWidget(self.spin_hl_collusion, 2, 1)
        
        hl_grid.addWidget(QLabel("Var. Ratio >"), 3, 0)
        self.spin_hl_vr = QDoubleSpinBox()
        self.spin_hl_vr.setRange(0, 5)
        self.spin_hl_vr.setSingleStep(0.1)
        self.spin_hl_vr.setValue(self.hl_var_ratio)
        self.spin_hl_vr.valueChanged.connect(self._on_hl_vr_changed)
        hl_grid.addWidget(self.spin_hl_vr, 3, 1)

        # Scan button (callback dispatches to single-symbol or full scan)
        self.scan_btn = gui.button(
            self.controlArea, self, "Scan All Symbols",
            callback=self._on_scan_clicked, autoDefault=False
        )
        self.scan_btn.setMinimumHeight(40)
        self.scan_btn.setEnabled(False)
        self.scan_btn.setStyleSheet(
            "background: #1976d2; color: white; font-weight: bold; border-radius: 4px;"
        )

        self.status_label = gui.label(self.controlArea, self, "Connect to database")
        gui.rubber(self.controlArea)

    def _build_main_area(self):
        self.main_stack = QStackedWidget()

        # --- Page 0: Table View ---
        self.table = QTableWidget()
        self.table.setStyleSheet(STYLE_TABLE)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSectionsMovable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.main_stack.addWidget(self.table)

        # --- Page 1: Drill-down tabs ---
        chart_page = QWidget()
        chart_layout = QVBoxLayout(chart_page)

        back_row = QHBoxLayout()
        self.back_btn = gui.button(
            None, self, "\u2190 Back to Table", callback=self._show_table_view,
            autoDefault=False
        )
        self.back_btn.setStyleSheet("background: #757575; color: white; border-radius: 4px; padding: 4px;")
        back_row.addWidget(self.back_btn)
        self.drill_label = QLabel("")
        back_row.addWidget(self.drill_label)
        back_row.addStretch()
        chart_layout.addLayout(back_row)

        # Stats panel (shared, shown above tabs on the drill-down page)
        stats_frame = QFrame()
        stats_frame.setFrameStyle(QFrame.StyledPanel)
        stats_layout = QFormLayout(stats_frame)
        self.lbl_symbol = QLabel("—")
        self.lbl_date = QLabel("—")
        self.lbl_buckets = QLabel("—")
        self.lbl_cum_dir = QLabel("—")
        self.lbl_vr = QLabel("—")
        self.lbl_circuit = QLabel("—")
        self.lbl_outliers = QLabel("—")
        self.lbl_elevated = QLabel("—")
        self.lbl_volume = QLabel("—")
        stats_layout.addRow("Symbol:", self.lbl_symbol)
        stats_layout.addRow("Date:", self.lbl_date)
        stats_layout.addRow("Buckets:", self.lbl_buckets)
        stats_layout.addRow("Cum Dir Sum:", self.lbl_cum_dir)
        stats_layout.addRow("Variance Ratio:", self.lbl_vr)
        stats_layout.addRow("Circuit:", self.lbl_circuit)
        stats_layout.addRow("Outlier Buckets:", self.lbl_outliers)
        stats_layout.addRow("Elevated Buckets:", self.lbl_elevated)
        stats_layout.addRow("Total Volume:", self.lbl_volume)
        chart_layout.addWidget(stats_frame)

        # Tabbed charts
        self.drill_tabs = QTabWidget()

        # --- Tab 1: Overview (Cum Dir chart, full-width) ---
        self.tab_overview = QWidget()
        tab1_layout = QVBoxLayout(self.tab_overview)
        self.fig_overview = Figure(figsize=(10, 6), dpi=100)
        self.canvas_overview = FigureCanvas(self.fig_overview)
        self.canvas_overview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tab1_layout.addWidget(self.canvas_overview)
        self.drill_tabs.addTab(self.tab_overview, "Overview")

        # --- Tab 2: Size Analysis ---
        self.tab_size = QWidget()
        tab2_layout = QVBoxLayout(self.tab_size)
        self.fig_size = Figure(figsize=(10, 6), dpi=100)
        self.canvas_size = FigureCanvas(self.fig_size)
        self.canvas_size.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tab2_layout.addWidget(self.canvas_size)
        self.drill_tabs.addTab(self.tab_size, "Size Analysis")

        # --- Tab 3: Direction & Participation ---
        self.tab_direction = QWidget()
        tab3_layout = QVBoxLayout(self.tab_direction)
        self.fig_direction = Figure(figsize=(10, 6), dpi=100)
        self.canvas_direction = FigureCanvas(self.fig_direction)
        self.canvas_direction.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tab3_layout.addWidget(self.canvas_direction)
        self.drill_tabs.addTab(self.tab_direction, "Direction & Participation")

        # --- Tab 4: Multi-Day Trend ---
        self.tab_multi = QWidget()
        tab4_layout = QVBoxLayout(self.tab_multi)
        self.multi_info_label = QLabel("")
        self.multi_info_label.setStyleSheet("color: #555; font-size: 10px; padding: 4px;")
        tab4_layout.addWidget(self.multi_info_label)
        self.fig_multi = Figure(figsize=(10, 6), dpi=100)
        self.canvas_multi = FigureCanvas(self.fig_multi)
        self.canvas_multi.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tab4_layout.addWidget(self.canvas_multi)
        self.drill_tabs.addTab(self.tab_multi, "Multi-Day Trend")

        chart_layout.addWidget(self.drill_tabs)
        self.main_stack.addWidget(chart_page)
        self.mainArea.layout().addWidget(self.main_stack)

    # ---------------------------------------------------------------
    # DB Connection
    # ---------------------------------------------------------------

    @Inputs.db_connection
    def set_db_connection(self, connection):
        self.db = connection
        if self.db:
            self.con = connection._main_conn if hasattr(connection, '_main_conn') else None
            if self.con:
                self.scan_btn.setEnabled(True)
                self._update_scan_button_label()
                self.status_label.setText("Ready. Click Scan All Symbols")
                self._set_latest_date()
                try:
                    self.all_sectors = get_sectors(self.db)
                    if "Unknown" not in self.all_sectors:
                        self.all_sectors.append("Unknown")
                    self.sec_input.completer.setModel(QStringListModel(self.all_sectors))
                    symbols_df = self.db.query_df("SELECT DISTINCT symbol FROM trades")
                    if not symbols_df.empty:
                        self.all_symbols = symbols_df["symbol"].tolist()
                        self.sym_input.completer.setModel(QStringListModel(self.all_symbols))
                except Exception as e:
                    print(f"Error loading completer data: {e}")
        else:
            self.con = None
            self.scan_btn.setEnabled(False)
            self.status_label.setText("No database connection")
            self.table.clear()
            self.table.setRowCount(0)

    def _set_latest_date(self):
        if not self.db:
            return
        dates = get_trading_dates(self.db)
        if dates:
            self.date_edit.setDate(QDate.fromString(dates[0], "yyyy-MM-dd"))

    def _on_date_changed(self):
        self.reference_date = self.date_edit.date().toString("yyyy-MM-dd")

    # --- Filter callbacks ---

    def _on_min_turnover_toggled(self, checked):
        self.hide_low_turnover = checked
        self._refresh_view()

    def _on_min_turnover_changed(self, val):
        self.min_turnover = val
        self._refresh_view()

    def _on_hist_days_changed(self, val):
        self.min_history_days = val
        self.lbl_hist_hint.setText(f"(needs {val}+ days)")

    def _on_sec_mode_changed(self, val):
        self.sector_filter_mode = val
        self._refresh_view()

    def _on_sec_text_changed(self):
        self.sector_filter_text = self.sec_input.text()
        self._refresh_view()

    def _on_sym_mode_changed(self, val):
        self.symbol_filter_mode = val
        self._update_scan_button_label()
        self._refresh_view()

    def _on_sym_text_changed(self):
        self.symbol_filter_text = self.sym_input.text()
        self._update_scan_button_label()
        self._refresh_view()

    def _on_lookback_changed(self, val):
        self.lookback_days = val

    def _on_skip_unknown_toggled(self, checked):
        self.skip_unknown_sectors = checked

    def _on_hl_enable_toggled(self, checked):
        self.enable_highlight = checked
        self._refresh_view()

    def _on_hl_lockup_changed(self, val):
        self.hl_adj_lockup = val
        self._refresh_view()

    def _on_hl_retail_changed(self, val):
        self.hl_retail_part = val
        self._refresh_view()

    def _on_hl_collusion_changed(self, val):
        self.hl_collusion = val
        self._refresh_view()

    def _on_hl_vr_changed(self, val):
        self.hl_var_ratio = val
        self._refresh_view()

    # ---------------------------------------------------------------
    # Scan (Multi-symbol batch analysis)
    # ---------------------------------------------------------------

    def _scan(self):
        if not self.con or not self.db:
            return
        date_str = self.reference_date
        self.scan_btn.setEnabled(False)
        self.status_label.setText(f"Scanning all symbols for {date_str}...")
        self.setBlocking(True)
        self.progressBarInit()

        future = self._executor.submit(self._scan_worker, date_str, self.lookback_days, self.skip_unknown_sectors)
        self._watcher = FutureWatcher(future, parent=self)
        self._watcher.done.connect(self._on_scan_done)

    def _scan_worker(self, date_str: str, lookback_days: int = 30, skip_unknown: bool = True):
        """Process all symbols for the given date (parallel). Returns (results_list, calc_dict)."""
        symbols_df = self.db.query_df(
            "SELECT DISTINCT symbol FROM trades WHERE trade_date = ? ORDER BY symbol", (date_str,)
        )
        if symbols_df.empty:
            return [], {}

        symbols = symbols_df["symbol"].tolist()
        hist_end = (pd.Timestamp(date_str) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        lookback_calendar_days = int(lookback_days * 1.45)
        hist_start = (pd.Timestamp(hist_end) - pd.Timedelta(days=lookback_calendar_days)).strftime("%Y-%m-%d")

        # Company/sector mapping (load early for skip_unknown filtering)
        company_map = {}
        try:
            company_map = get_company_map(self.db)
        except Exception:
            pass

        # Filter out "Unknown" sector symbols before any heavy computation
        if skip_unknown and company_map:
            symbols = [s for s in symbols if company_map.get(s, {}).get("sector", "Unknown") != "Unknown"]
            if not symbols:
                return [], {}

        # Precompute prior-day counts per symbol
        hist_counts_df = self.con.execute("""
            SELECT symbol, COUNT(DISTINCT trade_date) as prior_days
            FROM trades
            WHERE trade_date < ? AND symbol = ANY(SELECT DISTINCT symbol FROM trades WHERE trade_date = ?)
            GROUP BY symbol
        """, (date_str, date_str)).df()
        hist_map = dict(zip(hist_counts_df["symbol"], hist_counts_df["prior_days"]))

        # Precompute all percentile thresholds at once
        thresh_df = self.con.execute("""
            SELECT symbol, PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY contractQuantity) as p90
            FROM trades WHERE symbol = ANY(SELECT DISTINCT symbol FROM trades WHERE trade_date = ?)
            GROUP BY symbol
        """, (date_str,)).df()
        thresh_map = {}
        for _, r in thresh_df.iterrows():
            thresh_map[r["symbol"]] = float(r["p90"]) if pd.notna(r["p90"]) else 500.0

        # ---- Ensure macro engine tables exist (DDL may postdate DB init) ----
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS daily_broker_flows (
                trade_date DATE NOT NULL,
                symbol VARCHAR NOT NULL,
                broker_id VARCHAR NOT NULL,
                buy_volume BIGINT,
                sell_volume BIGINT,
                net_volume BIGINT,
                total_turnover DOUBLE,
                PRIMARY KEY (trade_date, symbol, broker_id)
            )
        """)
        self.con.execute("""
            CREATE INDEX IF NOT EXISTS idx_dbf_symbol_date
            ON daily_broker_flows(symbol, trade_date)
        """)
        self.con.execute("""
            CREATE TABLE IF NOT EXISTS daily_bilateral_flows (
                trade_date DATE NOT NULL,
                symbol VARCHAR NOT NULL,
                buyer_broker_id VARCHAR NOT NULL,
                seller_broker_id VARCHAR NOT NULL,
                volume BIGINT,
                amount DOUBLE,
                PRIMARY KEY (trade_date, symbol, buyer_broker_id, seller_broker_id)
            )
        """)
        self.con.execute("""
            CREATE INDEX IF NOT EXISTS idx_dbilf_symbol_date
            ON daily_bilateral_flows(symbol, trade_date)
        """)
        try:
            cnt = self.con.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
            if cnt == 0:
                macro_logger.info("Stocks table empty. Syncing from nepsetrading.com...")
                sync_nepsetrading_data(self.db)
        except Exception as e:
            macro_logger.error("STOCKS SYNC ERROR", exc_info=True)

        # ---- Macro Engine pre-computations (A / B / C) ----
        # Use dynamic lookback_days (calendar days ~= trading_days * 1.45)
        lookback_calendar_days = int(lookback_days * 1.45)
        ensure_macro_store(self.db)

        # ---- Populate daily_bilateral_flows using self.con (direct connection) ----
        # ensure_macro_store may fail silently on some DB setups; this is the fallback.
        try:
            last_b = self.con.execute(
                "SELECT COALESCE(MAX(trade_date), '2000-01-01') FROM daily_bilateral_flows"
            ).fetchone()[0]
            macro_logger.info(f"[bilateral] filling from {last_b} via self.con...")
            self.con.execute("""
                INSERT INTO daily_bilateral_flows
                (trade_date, symbol, buyer_broker_id, seller_broker_id, volume, amount)
                SELECT trade_date, symbol, buyerMemberId, sellerMemberId,
                       SUM(contractQuantity) as volume,
                       SUM(contractAmount)   as amount
                FROM trades
                WHERE trade_date > ?
                  AND buyerMemberId   IS NOT NULL AND buyerMemberId   != ''
                  AND sellerMemberId  IS NOT NULL AND sellerMemberId  != ''
                  AND symbol          IS NOT NULL AND symbol          != ''
                GROUP BY trade_date, symbol, buyerMemberId, sellerMemberId
                ON CONFLICT (trade_date, symbol, buyer_broker_id, seller_broker_id) DO UPDATE SET
                    volume = EXCLUDED.volume,
                    amount = EXCLUDED.amount
            """, (str(last_b),))
            cnt_b = self.con.execute("SELECT COUNT(*) FROM daily_bilateral_flows").fetchone()[0]
            macro_logger.info(f"[bilateral] filled — total rows: {cnt_b}")
        except Exception as e:
            macro_logger.error("[bilateral] fill error", exc_info=True)

        free_float_map = compute_free_float_map(self.db)
        weekly_start = (pd.Timestamp(hist_end) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        lockup_lookback_start = (pd.Timestamp(date_str) - pd.Timedelta(days=lookback_calendar_days)).strftime("%Y-%m-%d")

        # Resolve nearest actual trading day <= date_str (handles edge cases in sub-queries)
        # Note: date_str is already validated to have trades at line 1023, so this is equal to date_str.
        nearest_trading_day = date_str

        # -- Engine B: Collusion Index is now computed inside _broker_cluster (graph-based) --
        collusion_map: dict[str, float] = {}

        # -- Engine C: Small-Trade Participation Ratio (nearest trading day, Rs threshold) --
        retail_map: dict[str, float] = {}
        try:
            ret_df = self.db.query_df("""
                SELECT symbol,
                       SUM(contractQuantity) as total_vol,
                       SUM(CASE WHEN contractAmount < ? THEN contractQuantity ELSE 0 END) as retail_vol
                FROM trades
                WHERE trade_date = ?
                GROUP BY symbol
            """, (RETAIL_TRADE_THRESHOLD, nearest_trading_day))
            for _, r in ret_df.iterrows():
                tv = float(r["total_vol"]) if pd.notna(r["total_vol"]) else 0
                rv = float(r["retail_vol"]) if pd.notna(r["retail_vol"]) else 0
                retail_map[r["symbol"]] = (rv / tv * 100) if tv > 0 else 0.0
        except Exception as e:
            macro_logger.error("ENGINE C ERROR", exc_info=True)

        # Bucket cache — pre-load all cached target-day + lookback data
        store = BucketStore(self.db)
        cached_target = store.get_bulk(symbols, date_str, date_str)
        cached_symbols: set[str] = set()
        if not cached_target.empty:
            cached_symbols = set(cached_target["symbol"].unique())
        # Pre-load cached lookback data for all symbols
        cached_lookback = store.get_bulk(symbols, hist_start, hist_end)

        # ===== BATCH LOAD ALL RAW DATA (eliminates N+1 queries) =====
        macro_logger.info(f"Batch loading data for {len(symbols)} symbols...")
        db = self.db  # thread-safe DuckDBConnection wrapper (uses thread-local cursors)

        # Batch 1: daily_broker_flows for lookback window (Engine A + B combined)
        bf_df = db.query_df("""
            SELECT symbol, trade_date, broker_id, buy_volume, sell_volume, net_volume
            FROM daily_broker_flows
            WHERE trade_date BETWEEN ? AND ?
              AND symbol IN (SELECT DISTINCT symbol FROM trades WHERE trade_date = ?)
            ORDER BY symbol, trade_date
        """, (lockup_lookback_start, hist_end, nearest_trading_day))

        bf_groups: dict[str, pd.DataFrame] = {}
        if not bf_df.empty:
            bf_groups = {sym: grp for sym, grp in bf_df.groupby("symbol")}

        # Batch 1b: daily_bilateral_flows for collusion
        bilateral_df = db.query_df("""
            SELECT symbol, trade_date, buyer_broker_id, seller_broker_id, volume
            FROM daily_bilateral_flows
            WHERE trade_date BETWEEN ? AND ?
              AND symbol IN (SELECT DISTINCT symbol FROM trades WHERE trade_date = ?)
        """, (lockup_lookback_start, hist_end, nearest_trading_day))

        bilateral_groups: dict[str, pd.DataFrame] = {}
        if not bilateral_df.empty:
            bilateral_groups = {sym: grp for sym, grp in bilateral_df.groupby("symbol")}

        # Batch 2: Weekly net volume by symbol+broker (for lead broker weekly net)
        weekly_df = db.query_df("""
            SELECT symbol, broker_id, SUM(net_volume) as weekly_net
            FROM daily_broker_flows
            WHERE trade_date BETWEEN ? AND ?
              AND symbol IN (SELECT DISTINCT symbol FROM trades WHERE trade_date = ?)
            GROUP BY symbol, broker_id
        """, (weekly_start, hist_end, nearest_trading_day))

        weekly_map: dict[tuple[str, str], int] = {}
        if not weekly_df.empty:
            weekly_map = {(r["symbol"], r["broker_id"]): int(r["weekly_net"]) for _, r in weekly_df.iterrows()}

        # Batch 3: Target day summary stats (for insufficient-history path)
        basic_df = db.query_df("""
            SELECT symbol,
              SUM(contractQuantity) as volume,
              SUM(contractAmount) as turnover,
              MAX(contractRate) as high,
              MIN(contractRate) as low,
              FIRST(contractRate ORDER BY tradeTime) as open_price,
              LAST(contractRate ORDER BY tradeTime) as close_price
            FROM trades WHERE trade_date = ?
            GROUP BY symbol
        """, (nearest_trading_day,))

        basic_map: dict[str, dict] = {}
        if not basic_df.empty:
            basic_map = {r["symbol"]: r.to_dict() for _, r in basic_df.iterrows()}

        # Batch 4: Raw trades for target day (for bucket computation)
        target_df = db.query_df("""
            SELECT symbol, tradeTime, contractId, contractQuantity, contractRate, contractAmount
            FROM trades WHERE trade_date = ?
            ORDER BY symbol, tradeTime
        """, (nearest_trading_day,))

        target_groups: dict[str, pd.DataFrame] = {}
        if not target_df.empty:
            target_groups = {sym: grp for sym, grp in target_df.groupby("symbol")}

        # Batch 5: Raw trades for lookback window (for TOD stats)
        lb_df = db.query_df("""
            SELECT symbol, tradeTime, contractId, contractQuantity, contractRate, contractAmount
            FROM trades WHERE trade_date BETWEEN ? AND ?
            ORDER BY symbol, tradeTime
        """, (hist_start, hist_end))

        lb_groups: dict[str, pd.DataFrame] = {}
        if not lb_df.empty:
            lb_groups = {sym: grp for sym, grp in lb_df.groupby("symbol")}

        # Per-symbol lockup_pct for ALL symbols (for sector-relative baselines)
        def _symbol_lockup(sym: str) -> float:
            _ldf = bf_groups.get(sym)
            if _ldf is None or _ldf.empty:
                return 0.0
            _ldf = _ldf[(_ldf["trade_date"] >= lockup_lookback_start) & (_ldf["trade_date"] <= hist_end)]
            if _ldf.empty:
                return 0.0
            _ldf = _ldf.copy()
            _ldf["abs_vol"] = _ldf["net_volume"].abs()
            _total_abs = _ldf["abs_vol"].sum()
            if _total_abs == 0:
                return 0.0
            _broker_net = _ldf.groupby("broker_id")["net_volume"].sum()
            _cluster_net = float(_broker_net.max())
            _ff = free_float_map.get(sym, 0)
            return (_cluster_net / _ff * 100) if _ff > 0 else 0.0

        lockup_map: dict[str, float] = {sym: _symbol_lockup(sym) for sym in symbols}

        # Sector-relative baselines for campaign phase thresholds
        sector_data: dict[str, dict] = {}
        for sym in symbols:
            sector = company_map.get(sym, {}).get("sector", "Unknown") if company_map else "Unknown"
            if sector not in sector_data:
                sector_data[sector] = {"lockup": [], "retail": []}
            if sym in lockup_map:
                sector_data[sector]["lockup"].append(lockup_map[sym])
            if sym in retail_map:
                sector_data[sector]["retail"].append(retail_map[sym])

        sector_baselines: dict[str, dict] = {}
        for sector, data in sector_data.items():
            lockup_vals = data["lockup"]
            retail_vals = data["retail"]
            sector_baselines[sector] = {
                "lockup_mean": float(np.mean(lockup_vals)) if lockup_vals else 0.0,
                "retail_mean": float(np.mean(retail_vals)) if retail_vals else 0.0,
                "retail_std": float(np.std(retail_vals)) if len(retail_vals) > 1 else 0.0,
            }

        min_history = self.min_history_days

        def _broker_cluster(sym: str, start: str, end: str):
            """Hybrid graph+volume accumulation detection.
            Returns (lockup_pct, lead_broker, lead_weekly, collusion_idx, collusion_clusters_str).
            """
            _ldf = bf_groups.get(sym)
            if _ldf is None or _ldf.empty:
                return (None, None, None, None, "")
            _ldf = _ldf[(_ldf["trade_date"] >= start) & (_ldf["trade_date"] <= end)].copy()
            if _ldf.empty:
                return (None, None, None, None, "")

            # Total absolute volume for qualification and collusion denominator
            _broker_net = _ldf.groupby("broker_id")["net_volume"].sum()
            _broker_abs_vol = _ldf.groupby("broker_id").agg(
                abs_buy=("buy_volume", "sum"), abs_sell=("sell_volume", "sum")
            )
            _broker_abs_vol["total_abs"] = _broker_abs_vol["abs_buy"].fillna(0) + _broker_abs_vol["abs_sell"].fillna(0)
            _total_abs = _broker_abs_vol["total_abs"].sum()

            _sell_series = _broker_abs_vol["abs_sell"][_broker_abs_vol["abs_sell"] > 0]
            _sell_gini = compute_gini(_sell_series.values) if len(_sell_series) > 1 else 0.0

            _buy_series = _broker_abs_vol["abs_buy"][_broker_abs_vol["abs_buy"] > 0]
            _buy_gini = compute_gini(_buy_series.values) if len(_buy_series) > 1 else 0.0

            if _total_abs == 0:
                return (None, None, None, None, "")

            _ff = free_float_map.get(sym, 0)
            _collusion_idx = 0.0
            
            _communities = []
            _bdf = bilateral_groups.get(sym)
            if _bdf is not None and not _bdf.empty:
                _bdf = _bdf[(_bdf["trade_date"] >= start) & (_bdf["trade_date"] <= end)]
                if not _bdf.empty:
                    # aggregate volume by buyer and seller pairs
                    edge_df = _bdf.groupby(["buyer_broker_id", "seller_broker_id"])["volume"].sum().reset_index()
                    edge_df = edge_df[edge_df["volume"] > 0].copy()
                    
                    if not edge_df.empty:
                        # Normalize edges to be undirected
                        edge_df["u"] = np.where(edge_df["buyer_broker_id"] < edge_df["seller_broker_id"], edge_df["buyer_broker_id"], edge_df["seller_broker_id"])
                        edge_df["v"] = np.where(edge_df["buyer_broker_id"] < edge_df["seller_broker_id"], edge_df["seller_broker_id"], edge_df["buyer_broker_id"])
                        undir_edge_df = edge_df.groupby(["u", "v"])["volume"].sum().reset_index()
                        
                        edges_vol = sorted(undir_edge_df["volume"].tolist(), reverse=True)
                        # Strict Statistical Threshold to eliminate noise clusters
                        if len(edges_vol) < 3:
                            threshold = 0.0 if not edges_vol else edges_vol[-1]
                        else:
                            mean_vol = np.mean(edges_vol)
                            std_vol = np.std(edges_vol)
                            # Must be a significant outlier (Z-score > 2.0)
                            stat_thresh = mean_vol + 2.0 * std_vol
                            # An individual edge must represent at least 2% of the stock's total volume
                            _total_stock_vol = _total_abs / 2.0
                            vol_thresh = _total_stock_vol * 0.02
                            # Use whichever is stricter
                            threshold = max(stat_thresh, vol_thresh)
                            
                        strong_edges = undir_edge_df[undir_edge_df["volume"] >= threshold]
                        
                        _total_stock_vol = _total_abs / 2.0
                        if _total_stock_vol > 0:
                            _collusion_idx = (strong_edges["volume"].sum() / _total_stock_vol) * 100
                            
                        # Build True Communities (Modularity Maximization)
                        import networkx as nx
                        from networkx.algorithms import community
                        
                        G = nx.Graph()
                        for _, row in strong_edges.iterrows():
                            G.add_edge(row["u"], row["v"], weight=row["volume"])
                            
                        if len(G.nodes) > 0:
                            try:
                                # Louvain splits "chains" into distinct dense cliques
                                louvain_comps = community.louvain_communities(G, weight='weight')
                                for comp in louvain_comps:
                                    if len(comp) >= 2:
                                        _communities.append(list(comp))
                            except Exception:
                                # Fallback to standard connected components if louvain fails
                                for comp in nx.connected_components(G):
                                    if len(comp) >= 2:
                                        _communities.append(list(comp))

            if _communities:
                # --- Lead Accumulator: cluster with highest cumulative net volume ---
                _best_cluster_net = 0.0
                _best_cluster_members = []
                for _members in _communities:
                    _cnet = float(sum(_broker_net.get(b, 0) for b in _members))
                    if _cnet > _best_cluster_net:
                        _best_cluster_net = _cnet
                        _best_cluster_members = _members

                _pct = (_best_cluster_net / _ff * 100) if _ff > 0 else 0.0
                _pct = _pct * (1.0 - _sell_gini) * (1.0 + _buy_gini)
                
                # Only show the lead cluster string if it has >= 2 members
                if _best_cluster_members and len(_best_cluster_members) >= 2:
                    _collusion_clusters_str = ", ".join(sorted(_best_cluster_members))
                else:
                    _collusion_clusters_str = ""

                # Lead = broker with highest individual net volume in the winning cluster
                _candidates = [b for b in _best_cluster_members if b in _broker_net.index]
                _lead = max(_candidates, key=lambda b: _broker_net[b]) if _candidates else None
            else:
                # No clusters: just pick the top net buyer
                _lead = str(_broker_net.idxmax()) if not _broker_net.empty else None
                _best_net = float(_broker_net.max()) if not _broker_net.empty else 0.0
                _pct = (_best_net / _ff * 100) if _ff > 0 else 0.0
                _pct = _pct * (1.0 - _sell_gini) * (1.0 + _buy_gini)
                _collusion_clusters_str = ""

            _weekly = weekly_map.get((sym, _lead)) if _lead else None
            return (_pct, _lead, _weekly, _collusion_idx, _collusion_clusters_str)

        def process_one(symbol: str) -> tuple:
            """Process one symbol using pre-loaded batch data (no DB queries inside)."""
            try:
                sector = company_map.get(symbol, {}).get("sector", "Unknown") if company_map else ""
                prior_days = hist_map.get(symbol, 0)
                large_th = thresh_map.get(symbol, 500.0)

                lockup_pct, lead_broker, lead_weekly, collusion_idx, collusion_clusters = _broker_cluster(
                    symbol, lockup_lookback_start, hist_end)

                retl = retail_map.get(symbol)

                if prior_days < min_history:
                    b = basic_map.get(symbol)
                    if b is None or b.get("volume") is None or b["volume"] == 0:
                        return (None, None)
                    dcp = ((b["close_price"] / b["open_price"]) - 1) * 100 if b["open_price"] > 0 else 0.0
                    is_upper = (abs(b["high"] - b["close_price"]) / b["close_price"] < 0.005) and dcp >= 9.0
                    is_lower = (abs(b["low"] - b["close_price"]) / b["close_price"] < 0.005) and dcp <= -9.0
                    ct = "UPPER" if is_upper else ("LOWER" if is_lower else None)
                    campaign_phase = classify_campaign_phase(
                        lockup_pct, collusion_idx, retl, lead_weekly, int(b["volume"]),
                        sector_baselines.get(sector))
                    return ({
                        "symbol": symbol, "Sector": sector, "trade_date": date_str,
                        "insufficient_history": True, "prior_days": int(prior_days),
                        "n_buckets": 0, "cum_directional_sum": None, "cum_size_sum": None,
                        "variance_ratio": None, "n_outlier_buckets": None, "outlier_pct": None,
                        "n_elevated_buckets": None, "elevated_pct": None,
                        "total_volume": int(b["volume"]), "total_turnover": float(b["turnover"]),
                        "circuit_type": ct, "daily_change_pct": dcp,
                        "float_lockup_pct_90d": lockup_pct,
                        "lead_accumulator": lead_broker,
                        "collusion_index": collusion_idx,
                        "collusion_clusters": collusion_clusters,
                        "retail_participation_pct": retl,
                        "campaign_phase": campaign_phase,
                    }, None)

                # TOD stats from pre-loaded lookback trades (no DB query)
                sym_lb = lb_groups.get(symbol)
                if sym_lb is not None and not sym_lb.empty:
                    lb_buckets = compute_15min_buckets(sym_lb, large_th)
                    if not lb_buckets.empty:
                        tod = compute_tod_from_buckets(lb_buckets)
                    else:
                        tod = pd.DataFrame()
                else:
                    tod = pd.DataFrame()

                # Target day trades from pre-loaded batch
                sym_target = target_groups.get(symbol)
                if sym_target is None or sym_target.empty or len(sym_target) < 12:
                    return (None, None)

                # Try cache first
                if symbol in cached_symbols:
                    target_buckets_df = cached_target[cached_target["symbol"] == symbol]
                    calc = FlowMetricsCalculator(db, symbol, date_str, large_th, tod)
                    if calc.run_from_cache(target_buckets_df, sym_target):
                        m = dict(calc.metrics)
                        m["Sector"] = sector
                        m["insufficient_history"] = False
                        m["float_lockup_pct_90d"] = lockup_pct
                        m["lead_accumulator"] = lead_broker
                        m["collusion_index"] = collusion_idx
                        m["collusion_clusters"] = collusion_clusters
                        m["retail_participation_pct"] = retl
                        m["campaign_phase"] = classify_campaign_phase(
                            lockup_pct, collusion_idx, retl, lead_weekly, m.get("total_volume"),
                            sector_baselines.get(sector))
                        return (m, calc)
                    return (None, None)
                else:
                    calc = FlowMetricsCalculator(db, symbol, date_str, large_th, tod)
                    if calc.run_with_preloaded(sym_target):
                        if not calc.buckets.empty:
                            store.put(symbol, date_str, calc.buckets, large_th)
                        m = dict(calc.metrics)
                        m["Sector"] = sector
                        m["insufficient_history"] = False
                        m["float_lockup_pct_90d"] = lockup_pct
                        m["lead_accumulator"] = lead_broker
                        m["collusion_index"] = collusion_idx
                        m["collusion_clusters"] = collusion_clusters
                        m["retail_participation_pct"] = retl
                        m["campaign_phase"] = classify_campaign_phase(
                            lockup_pct, collusion_idx, retl, lead_weekly, m.get("total_volume"),
                            sector_baselines.get(sector))
                        return (m, calc)
                    return (None, None)
            except Exception as e:
                print(f"Error scanning {symbol}: {e}", file=sys.stderr)
                return (None, None)

        n_workers = min(16, os.cpu_count() or 4, len(symbols))
        results: list[dict] = []
        calc_map: dict[str, FlowMetricsCalculator] = {}
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            for result_dict, calc in pool.map(process_one, symbols):
                if result_dict is not None:
                    results.append(result_dict)
                    if calc is not None:
                        calc_map[calc.symbol] = calc
        return results, calc_map

    def _on_scan_clicked(self):
        single = self._get_single_symbol_filter()
        if single:
            self._analyze_single_symbol()
        else:
            self._scan()

    def _on_scan_done(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        self.scan_btn.setEnabled(True)
        try:
            results, calc_map = future.result()
            self._scan_results = results
            self._calc_results = calc_map
            if not results:
                self.status_label.setText("No data for this date")
                self.table.clear()
                self.table.setRowCount(0)
                return
            self.status_label.setText(f"Scanned {len(results)} symbols")
            self._update_scan_button_label()
            self._refresh_view()
        except Exception as e:
            self.status_label.setText(f"Scan error: {e}")

    # ---------------------------------------------------------------
    # Single-symbol analysis (targeted, no full-universe scan)
    # ---------------------------------------------------------------

    def _get_single_symbol_filter(self) -> str | None:
        """If symbol filter is 'Show Only' with exactly one symbol, return it."""
        if self.symbol_filter_mode != "Show Only":
            return None
        sym_text = self.sym_input.text().strip()
        syms = [s.strip().upper() for s in sym_text.split(",") if s.strip()]
        return syms[0] if len(syms) == 1 else None

    def _update_scan_button_label(self):
        single = self._get_single_symbol_filter()
        if single:
            self.scan_btn.setText(f"Analyze {single}")
            self.scan_btn.setStyleSheet(
                "background: #2e7d32; color: white; font-weight: bold; border-radius: 4px;"
            )
        else:
            self.scan_btn.setText("Scan All Symbols")
            self.scan_btn.setStyleSheet(
                "background: #1976d2; color: white; font-weight: bold; border-radius: 4px;"
            )

    def _analyze_single_symbol(self):
        """Compute metrics for a single symbol — no full-universe scan."""
        single = self._get_single_symbol_filter()
        if not single:
            self._scan()
            return
        if not self.con or not self.db:
            return
        date_str = self.reference_date
        self.scan_btn.setEnabled(False)
        self.status_label.setText(f"Analyzing {single} for {date_str}...")
        self.setBlocking(True)
        self.progressBarInit()
        future = self._executor.submit(self._analyze_single_worker, single, date_str)
        self._watcher = FutureWatcher(future, parent=self)
        self._watcher.done.connect(self._on_single_done)

    def _analyze_single_worker(self, symbol: str, date_str: str) -> tuple:
        """Compute all metrics for one symbol. Returns (results_list, calc_dict)."""
        has_date = self.con.execute(
            "SELECT 1 FROM trades WHERE symbol = ? AND trade_date = ? LIMIT 1",
            (symbol, date_str)
        ).fetchone()
        if not has_date:
            return [], {}

        hist_end = (pd.Timestamp(date_str) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        lookback_calendar_days = int(self.lookback_days * 1.45)
        hist_start = (pd.Timestamp(hist_end) - pd.Timedelta(days=lookback_calendar_days)).strftime("%Y-%m-%d")

        row = self.con.execute("""
            SELECT COUNT(DISTINCT trade_date) as prior_days
            FROM trades WHERE symbol = ? AND trade_date < ?
        """, (symbol, date_str)).fetchone()
        prior_days = row[0] if row else 0

        sector = ""
        try:
            cm = get_company_map(self.db)
            sector = cm.get(symbol, {}).get("sector", "Unknown")
        except Exception:
            pass

        thresh = 500.0
        row2 = self.con.execute("""
            SELECT PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY contractQuantity)
            FROM trades WHERE symbol = ?
        """, (symbol,)).fetchone()
        if row2 and row2[0] is not None and not pd.isna(row2[0]):
            thresh = float(row2[0])

        # ---- Broker community lockup (hybrid graph+volume) ----
        weekly_start = (pd.Timestamp(hist_end) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        lockup_lookback_start = (pd.Timestamp(date_str) - pd.Timedelta(days=lookback_calendar_days)).strftime("%Y-%m-%d")
        try:
            ff_map = compute_free_float_map(self.db)
        except Exception:
            ff_map = {}
        lockup_pct: float | None = None
        lead_broker: str | None = None
        lead_weekly: int | None = None
        collusion_idx: float | None = None
        collusion_clusters: str = ""

        _rows = self.con.execute("""
            SELECT trade_date, broker_id, buy_volume, sell_volume, net_volume
            FROM daily_broker_flows
            WHERE symbol = ? AND trade_date BETWEEN ? AND ?
            ORDER BY trade_date
        """, (symbol, lockup_lookback_start, hist_end)).fetchall()
        if _rows:
            _ldf = pd.DataFrame(_rows, columns=["trade_date", "broker_id", "buy_volume", "sell_volume", "net_vol"])
            _broker_net = _ldf.groupby("broker_id")["net_vol"].sum()
            _broker_abs_vol = _ldf.groupby("broker_id").agg(
                abs_buy=("buy_volume", "sum"), abs_sell=("sell_volume", "sum")
            )
            _broker_abs_vol["total_abs"] = _broker_abs_vol["abs_buy"].fillna(0) + _broker_abs_vol["abs_sell"].fillna(0)
            _total_abs = _broker_abs_vol["total_abs"].sum()
            
            _sell_series = _broker_abs_vol["abs_sell"][_broker_abs_vol["abs_sell"] > 0]
            _sell_gini = compute_gini(_sell_series.values) if len(_sell_series) > 1 else 0.0

            _buy_series = _broker_abs_vol["abs_buy"][_broker_abs_vol["abs_buy"] > 0]
            _buy_gini = compute_gini(_buy_series.values) if len(_buy_series) > 1 else 0.0

            if _total_abs > 0:
                _ff = ff_map.get(symbol, 0)
                _collusion_idx = 0.0
                _communities = []
                
                # Fetch bilateral flow
                _b_rows = self.con.execute("""
                    SELECT trade_date, buyer_broker_id, seller_broker_id, volume
                    FROM daily_bilateral_flows
                    WHERE symbol = ? AND trade_date BETWEEN ? AND ?
                """, (symbol, lockup_lookback_start, hist_end)).fetchall()
                
                if _b_rows:
                    _bdf = pd.DataFrame(_b_rows, columns=["trade_date", "buyer_broker_id", "seller_broker_id", "volume"])
                    if not _bdf.empty:
                        edge_df = _bdf.groupby(["buyer_broker_id", "seller_broker_id"])["volume"].sum().reset_index()
                        edge_df = edge_df[edge_df["volume"] > 0].copy()
                        
                        if not edge_df.empty:
                            edge_df["u"] = np.where(edge_df["buyer_broker_id"] < edge_df["seller_broker_id"], edge_df["buyer_broker_id"], edge_df["seller_broker_id"])
                            edge_df["v"] = np.where(edge_df["buyer_broker_id"] < edge_df["seller_broker_id"], edge_df["seller_broker_id"], edge_df["buyer_broker_id"])
                            undir_edge_df = edge_df.groupby(["u", "v"])["volume"].sum().reset_index()
                            
                            edges_vol = sorted(undir_edge_df["volume"].tolist(), reverse=True)
                            if len(edges_vol) < 3:
                                threshold = 0.0 if not edges_vol else edges_vol[-1]
                            else:
                                n = len(edges_vol)
                                x1, y1 = 0, edges_vol[0]
                                x2, y2 = n - 1, edges_vol[-1]
                                max_d = -1
                                elbow_idx = 0
                                dy = y2 - y1
                                dx = x2 - x1
                                c = x2 * y1 - y2 * x1
                                for i in range(n):
                                    d = abs(dy * i - dx * edges_vol[i] + c)
                                    if d > max_d:
                                        max_d = d
                                        elbow_idx = i
                                threshold = edges_vol[elbow_idx]
                                
                            strong_edges = undir_edge_df[undir_edge_df["volume"] >= threshold]
                            
                            _total_stock_vol = _total_abs / 2.0
                            if _total_stock_vol > 0:
                                _collusion_idx = (strong_edges["volume"].sum() / _total_stock_vol) * 100
                                
                            from collections import defaultdict
                            adj = defaultdict(set)
                            for _, row in strong_edges.iterrows():
                                u, v = row["u"], row["v"]
                                adj[u].add(v)
                                adj[v].add(u)
                                
                            visited = set()
                            for node in adj:
                                if node not in visited:
                                    comp = set()
                                    stack = [node]
                                    while stack:
                                        curr = stack.pop()
                                        if curr not in visited:
                                            visited.add(curr)
                                            comp.add(curr)
                                            stack.extend(adj[curr] - visited)
                                    if len(comp) >= 2:
                                        _communities.append(list(comp))

                if _communities:
                    _best_cluster_net = 0.0
                    _best_cluster_members = []
                    for _members in _communities:
                        _cnet = float(sum(_broker_net.get(b, 0) for b in _members))
                        if _cnet > _best_cluster_net:
                            _best_cluster_net = _cnet
                            _best_cluster_members = _members

                    _pct = (_best_cluster_net / _ff * 100) if _ff > 0 else 0.0
                    _pct = _pct * (1.0 - _sell_gini) * (1.0 + _buy_gini)
                    lockup_pct = _pct
                    _candidates = [b for b in _best_cluster_members if b in _broker_net.index]
                    lead_broker = max(_candidates, key=lambda b: _broker_net[b]) if _candidates else None
                    
                    if _best_cluster_members and len(_best_cluster_members) >= 2:
                        collusion_clusters = ", ".join(sorted(_best_cluster_members))
                    else:
                        collusion_clusters = ""
                else:
                    _top_net = float(_broker_net.max()) if not _broker_net.empty else 0.0
                    _pct = (_top_net / _ff * 100) if _ff > 0 else 0.0
                    _pct = _pct * (1.0 - _sell_gini) * (1.0 + _buy_gini)
                    lockup_pct = _pct
                    lead_broker = str(_broker_net.idxmax()) if not _broker_net.empty else None
                    collusion_clusters = ""

                collusion_idx = _collusion_idx

                if lead_broker:
                    _lw = self.con.execute("""
                        SELECT SUM(net_volume) FROM daily_broker_flows
                        WHERE symbol = ? AND broker_id = ? AND trade_date BETWEEN ? AND ?
                    """, (symbol, lead_broker, weekly_start, hist_end)).fetchone()
                    if _lw and _lw[0] is not None:
                        lead_weekly = int(_lw[0])

        if prior_days < self.min_history_days:
            basic = self.con.execute("""
                SELECT
                  SUM(contractQuantity) as volume,
                  SUM(contractAmount) as turnover,
                  MAX(contractRate) as high,
                  MIN(contractRate) as low,
                  FIRST(contractRate ORDER BY tradeTime) as open_price,
                  LAST(contractRate ORDER BY tradeTime) as close_price
                FROM trades WHERE symbol = ? AND trade_date = ?
            """, (symbol, date_str)).df()
            if basic.empty or pd.isna(basic["volume"].iloc[0]) or basic["volume"].iloc[0] == 0:
                return [], {}
            b = basic.iloc[0]
            dcp = ((b["close_price"] / b["open_price"]) - 1) * 100 if b["open_price"] > 0 else 0.0
            is_upper = (abs(b["high"] - b["close_price"]) / b["close_price"] < 0.005) and dcp >= 9.0
            is_lower = (abs(b["low"] - b["close_price"]) / b["close_price"] < 0.005) and dcp <= -9.0
            ct = "UPPER" if is_upper else ("LOWER" if is_lower else None)
            return [{
                "symbol": symbol, "Sector": sector, "trade_date": date_str,
                "insufficient_history": True, "prior_days": int(prior_days),
                "n_buckets": 0, "cum_directional_sum": None, "cum_size_sum": None,
                "variance_ratio": None, "n_outlier_buckets": None, "outlier_pct": None,
                "n_elevated_buckets": None, "elevated_pct": None,
                "total_volume": int(b["volume"]), "total_turnover": float(b["turnover"]),
                "circuit_type": ct, "daily_change_pct": dcp,
                "float_lockup_pct_90d": lockup_pct,
                "lead_accumulator": lead_broker,
                "collusion_index": collusion_idx,
                "collusion_clusters": collusion_clusters,
                "retail_participation_pct": None,
                "campaign_phase": "Neutral",
            }], {}

        store = BucketStore(self.db)
        tod: pd.DataFrame = pd.DataFrame()

        cached_lb = store.get_bulk([symbol], hist_start, hist_end)
        if not cached_lb.empty:
            tod = compute_tod_from_buckets(cached_lb)
        else:
            tod = precompute_tod_stats(self.db, symbol, hist_start, hist_end, thresh)

        cached_target = store.get(symbol, date_str)
        if cached_target is not None:
            trades_df = self.con.execute("""
                SELECT tradeTime, contractId, contractQuantity, contractRate, contractAmount
                FROM trades WHERE symbol = ? AND trade_date = ? ORDER BY tradeTime
            """, (symbol, date_str)).df()
            if not trades_df.empty and len(trades_df) >= 12:
                calc = FlowMetricsCalculator(self.con, symbol, date_str, thresh, tod)
                if calc.run_from_cache(cached_target, trades_df):
                    m = dict(calc.metrics)
                    m["Sector"] = sector
                    m["insufficient_history"] = False
                    m["float_lockup_pct_90d"] = lockup_pct
                    m["lead_accumulator"] = lead_broker
                    m["collusion_index"] = collusion_idx
                    m["collusion_clusters"] = collusion_clusters
                    m["retail_participation_pct"] = None
                    m["campaign_phase"] = "Neutral"
                    return [m], {symbol: calc}
            return [], {}

        calc = FlowMetricsCalculator(self.con, symbol, date_str, thresh, tod)
        if calc.run():
            if not calc.buckets.empty:
                store.put(symbol, date_str, calc.buckets, thresh)
            m = dict(calc.metrics)
            m["Sector"] = sector
            m["insufficient_history"] = False
            m["float_lockup_pct_90d"] = lockup_pct
            m["lead_accumulator"] = lead_broker
            m["collusion_index"] = collusion_idx
            m["collusion_clusters"] = collusion_clusters
            m["retail_participation_pct"] = None
            m["campaign_phase"] = "Neutral"
            return [m], {symbol: calc}
        return [], {}

    def _on_single_done(self, future):
        self.progressBarFinished()
        self.setBlocking(False)
        self.scan_btn.setEnabled(True)
        try:
            results, calc_map = future.result()
            self._scan_results = results
            self._calc_results = calc_map
            if not results:
                single = self._get_single_symbol_filter()
                label = single or ""
                self.status_label.setText(f"No data for {label}")
                self.table.clear()
                self.table.setRowCount(0)
                return
            self.status_label.setText(f"Analyzed {len(results)} symbol")
            self._refresh_view()
        except Exception as e:
            self.status_label.setText(f"Analysis error: {e}")

    # ---------------------------------------------------------------
    # Filter + Sort + Populate Table
    # ---------------------------------------------------------------

    def _refresh_view(self):
        if not self._scan_results:
            return
        df = pd.DataFrame(self._scan_results)
        if df.empty:
            self.table.clear()
            self.table.setRowCount(0)
            return

        # Sector fallback for legacy results that lack the field
        if "Sector" not in df.columns:
            company_map = {}
            try:
                company_map = get_company_map(self.db)
            except Exception:
                pass
            df["Sector"] = df["symbol"].map(
                lambda s: company_map.get(s, {}).get("sector", "Unknown") if company_map else ""
            )
        df["Sector"] = df["Sector"].fillna("Unknown")

        df["Circuit"] = df.apply(
            lambda r: f"{r['circuit_type']} ({r['daily_change_pct']:+.2f}%)" if r["circuit_type"] else "\u2014",
            axis=1
        )

        # Numeric columns for sort
        df["_cum_dir"] = df["cum_directional_sum"]
        df["_vr"] = df["variance_ratio"]
        df["_outlier_pct"] = df["outlier_pct"]
        df["_elevated_pct"] = df["elevated_pct"]
        df["_volume"] = df["total_volume"]
        df["_lockup"] = df["float_lockup_pct_90d"]
        df["_collusion"] = df["collusion_index"]
        df["_retail"] = df["retail_participation_pct"]

        # Insufficient-history: blank out Z-score derived columns so they show "—" in the table
        if "insufficient_history" in df.columns:
            mask = df["insufficient_history"]
            df.loc[mask, ["_cum_dir", "_vr", "n_outlier_buckets", "_outlier_pct",
                           "n_elevated_buckets", "_elevated_pct"]] = None

        # -- Filters --
        self.symbol_filter_text = self.sym_input.text()
        self.sector_filter_text = self.sec_input.text()

        if self.hide_low_turnover:
            df = df[df["total_turnover"] >= self.min_turnover]

        sym_text = self.symbol_filter_text.strip()
        if sym_text:
            sym_list = [s.strip().upper() for s in sym_text.split(",") if s.strip()]
            if sym_list:
                if self.symbol_filter_mode == "Hide":
                    df = df[~df["symbol"].isin(sym_list)]
                else:
                    df = df[df["symbol"].isin(sym_list)]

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

        display_cols = [
            "symbol", "Sector",
            "_lockup", "lead_accumulator",
            "_collusion", "_retail",
            "_cum_dir", "_vr",
            "n_outlier_buckets", "_outlier_pct",
            "n_elevated_buckets", "_elevated_pct",
            "_volume", "total_turnover", "Circuit",
            "collusion_clusters"
        ]
        header_labels = [
            "Symbol", "Sector",
            "Adj. Lockup", "Lead Accumulator",
            "Collusion Index", "Retail Part.",
            "Cum Dir Sum", "Variance Ratio",
            "Outlier #", "Outlier %",
            "Elevated #", "Elevated %",
            "Volume", "Turnover", "Circuit",
            "Clusters"
        ]

        df_display = df[display_cols].copy()
        df_display.columns = header_labels
        self._display_cols = header_labels

        self._apply_sort(df_display)
        self._populate_table(df_display)

    def _apply_sort(self, df):
        if df.empty:
            return df
        if self._multi_sort_cols:
            valid_cols = [c for c in self._multi_sort_cols if c in df.columns]
            if valid_cols:
                df["_sort_avg"] = df[valid_cols].mean(axis=1)
                df.sort_values("_sort_avg", ascending=self._sort_asc, inplace=True)
                df.drop(columns=["_sort_avg"], inplace=True)
        elif self._sort_col and self._sort_col in df.columns:
            df.sort_values(self._sort_col, ascending=self._sort_asc, inplace=True)
        else:
            if "Variance Ratio" in df.columns:
                df.sort_values("Variance Ratio", ascending=False, inplace=True)
        return df

    def _on_header_clicked(self, logical_index):
        if logical_index < 0 or logical_index >= len(self._display_cols):
            return
        col_name = self._display_cols[logical_index]
        if col_name in NON_SORTABLE:
            return

        modifiers = QApplication.keyboardModifiers()
        ctrl = bool(modifiers & Qt.ControlModifier)
        shift = bool(modifiers & Qt.ShiftModifier)

        if ctrl:
            if col_name in self._multi_sort_cols:
                self._multi_sort_cols.remove(col_name)
            else:
                self._multi_sort_cols.append(col_name)
            self._sort_asc = shift
            self._sort_col = None
        else:
            self._multi_sort_cols = []
            if self._sort_col == col_name:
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

        active_sort_cols = set(self._multi_sort_cols) if self._multi_sort_cols else set()
        single_sort = self._sort_col if not self._multi_sort_cols else None
        arrow = " \u25b2" if self._sort_asc else " \u25bc"

        header_labels = []
        for col in cols:
            if col in active_sort_cols:
                header_labels.append(f"\u2605 {col}{arrow}")
            elif col == single_sort:
                header_labels.append(f"{col}{arrow}")
            else:
                header_labels.append(col)
        self.table.setHorizontalHeaderLabels(header_labels)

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
            row_highlight = False
            if self.enable_highlight:
                try:
                    r_lockup = float(row.get("Adj. Lockup", 0)) if pd.notna(row.get("Adj. Lockup")) and row.get("Adj. Lockup") != "—" else 0.0
                    r_retail = float(str(row.get("Retail Part.", "0")).replace('%', '')) if pd.notna(row.get("Retail Part.")) and row.get("Retail Part.") != "—" else 0.0
                    r_coll = float(str(row.get("Collusion Index", "100")).replace('%', '')) if pd.notna(row.get("Collusion Index")) and row.get("Collusion Index") != "—" else 100.0
                    r_vr = float(row.get("Variance Ratio", 0)) if pd.notna(row.get("Variance Ratio")) and row.get("Variance Ratio") != "—" else 0.0
                    
                    if (r_lockup > self.hl_adj_lockup and 
                        r_retail > self.hl_retail_part and 
                        r_coll < self.hl_collusion and 
                        r_vr > self.hl_var_ratio):
                        row_highlight = True
                except Exception:
                    pass

            for j, col in enumerate(cols):
                val = row[col]
                try:
                    if pd.isna(val) or val == "":
                        zscore_cols = {"Cum Dir Sum", "Variance Ratio", "Adj. Lockup",
                                       "Outlier #", "Outlier %", "Elevated #", "Elevated %",
                                       "Collusion Index", "Retail Part.",
                                       "Lead Accumulator"}
                        text = "\u2014" if col in zscore_cols else ""
                    elif col == "Cum Dir Sum":
                        text = f"{float(val):+.2f}"
                    elif col == "Variance Ratio":
                        text = f"{float(val):.3f}"
                    elif col in ("Outlier %", "Elevated %"):
                        text = f"{float(val):.1f}%"
                    elif col == "Adj. Lockup":
                        text = f"{float(val):.2f}"
                    elif col in ("Collusion Index", "Retail Part."):
                        text = f"{float(val):.1f}%"
                    elif col == "Volume":
                        text = f"{int(val):,}"
                    elif col == "Turnover":
                        text = f"Rs.{float(val):,.0f}"
                    else:
                        text = str(val)
                except Exception:
                    text = str(val) if val is not None else ""

                item = QTableWidgetItem(text)
                if col not in ("Symbol", "Sector", "Circuit"):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

                # Color coding
                if col == "Cum Dir Sum" and isinstance(val, (int, float)) and not pd.isna(val):
                    item.setForeground(QColor("#388e3c") if val > 0 else QColor("#d32f2f") if val < 0 else QColor("#666"))
                elif col == "Circuit" and isinstance(val, str) and val.startswith("UPPER"):
                    item.setForeground(QColor("#c62828"))
                    font_b = QFont("Segoe UI", 10)
                    font_b.setBold(True)
                    item.setFont(font_b)
                elif col == "Circuit" and isinstance(val, str) and val.startswith("LOWER"):
                    item.setForeground(QColor("#1565c0"))
                    font_b = QFont("Segoe UI", 10)
                    font_b.setBold(True)
                    item.setFont(font_b)

                if row_highlight:
                    item.setBackground(QColor("#e8f5e9"))  # Soft green highlight

                self.table.setItem(i, j, item)

        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

    # ---------------------------------------------------------------
    # Drill-down: row click -> chart
    # ---------------------------------------------------------------

    def _on_cell_clicked(self, row, col):
        symbol_item = self.table.item(row, 0)
        if not symbol_item:
            return
        symbol = symbol_item.text().strip()
        calc = self._calc_results.get(symbol)
        if calc is None:
            return
        self._show_drilldown(calc)

    def _show_drilldown(self, calc: FlowMetricsCalculator):
        self._update_stats(calc.metrics)
        self._draw_overview_plot(calc)
        self._draw_size_plot(calc)
        self._draw_direction_plot(calc)
        self._compute_and_draw_multi_day(calc.symbol, calc.date)
        self.drill_label.setText(calc.symbol)
        self.main_stack.setCurrentIndex(1)

    def _show_table_view(self):
        self.main_stack.setCurrentIndex(0)

    # ---------------------------------------------------------------
    # Stats + Plot (reused from original)
    # ---------------------------------------------------------------

    def _update_stats(self, m: dict):
        self.lbl_symbol.setText(m.get("symbol", "—"))
        self.lbl_date.setText(str(m.get("trade_date", "—")))
        self.lbl_buckets.setText(str(m.get("n_buckets", "—")))
        cum_dir = m.get("cum_directional_sum", 0)
        self.lbl_cum_dir.setText(f"{cum_dir:+.2f}")
        vr = m.get("variance_ratio", 0)
        self.lbl_vr.setText(f"{vr:.3f}")
        circuit = m.get("circuit_type")
        chg = m.get("daily_change_pct", 0)
        if circuit:
            self.lbl_circuit.setText(f"{circuit} ({chg:+.2f}%)")
            self.lbl_circuit.setStyleSheet("color: red; font-weight: bold;")
        else:
            self.lbl_circuit.setText("—")
            self.lbl_circuit.setStyleSheet("")
        self.lbl_outliers.setText(f"{m.get('n_outlier_buckets', 0)} ({m.get('outlier_pct', 0):.1f}%)")
        self.lbl_elevated.setText(f"{m.get('n_elevated_buckets', 0)} ({m.get('elevated_pct', 0):.1f}%)")
        self.lbl_volume.setText(f"{m.get('total_volume', 0):,} shares / Rs.{m.get('total_turnover', 0):,.0f}")

    # ---------------------------------------------------------------
    # Plot drawing — one method per tab
    # ---------------------------------------------------------------

    def _apply_circuit_overlay(self, ax, circuit_type, x_times):
        """Add circuit-breaker shading + label to an axis."""
        if not circuit_type:
            return
        color = "red" if circuit_type == "UPPER" else "blue"
        yl, yh = ax.get_ylim()
        ax.fill_between(x_times, yl, yh, where=True,
                        color=color, alpha=0.04, transform=ax.get_xaxis_transform())
        ax.text(0.02, 0.95, f"{circuit_type} CIRCUIT",
                transform=ax.transAxes, fontsize=10, fontweight="bold",
                color=color, alpha=0.6, va="top", ha="left")

    def _format_x_axis(self, ax, x_times, x_labels):
        """Apply standard x-axis tick formatting."""
        ax.tick_params(axis="x", labelrotation=45, labelsize=8)
        ax.set_xticks(x_times)
        ax.set_xticklabels(x_labels)

    def _draw_overview_plot(self, calc: FlowMetricsCalculator):
        """Tab 1: Cumulative Directional Sum chart (primary read) full-width."""
        self.fig_overview.clear()
        b = calc.buckets
        if b.empty:
            self.canvas_overview.draw()
            return

        x_times = pd.to_datetime(b["bucket_15"])
        x_labels = [t.strftime("%H:%M") for t in x_times]

        ax = self.fig_overview.add_subplot(111)
        cum_dir = calc.metrics.get("cum_dir_series", [])
        if cum_dir and len(cum_dir) == len(x_times):
            cum_arr = np.array(cum_dir, dtype=float)
            ax.plot(x_times, cum_arr, "r-", linewidth=2.5, label="Cumulative Direction")
            valid_mask = ~np.isnan(cum_arr)
            if valid_mask.any():
                ax.fill_between(x_times[valid_mask], 0, cum_arr[valid_mask],
                                where=cum_arr[valid_mask] >= 0,
                                color="green", alpha=0.12)
                ax.fill_between(x_times[valid_mask], cum_arr[valid_mask], 0,
                                where=cum_arr[valid_mask] < 0,
                                color="red", alpha=0.12)
        ax.axhline(y=0, color="gray", linewidth=0.5, linestyle="--")
        ax.set_ylabel("Cumulative Direction Sum")
        ax.set_xlabel("Bucket Time")
        ax.set_title("Cumulative Directional Sum (primary read)")
        ax.legend(loc="upper left", fontsize=9)
        self._format_x_axis(ax, x_times, x_labels)
        self._apply_circuit_overlay(ax, calc.metrics.get("circuit_type"), x_times)

        self.fig_overview.tight_layout(pad=1.5)
        self.canvas_overview.draw()

    def _draw_size_plot(self, calc: FlowMetricsCalculator):
        """Tab 2: Size Z-score with outlier/elevated shading."""
        self.fig_size.clear()
        b = calc.buckets
        if b.empty:
            self.canvas_size.draw()
            return

        x_times = pd.to_datetime(b["bucket_15"])
        x_labels = [t.strftime("%H:%M") for t in x_times]

        ax = self.fig_size.add_subplot(111)
        ax.axhline(y=0, color="gray", linewidth=0.5, linestyle="--")
        ax.axhline(y=1, color="orange", linewidth=0.5, linestyle=":")
        ax.axhline(y=-1, color="orange", linewidth=0.5, linestyle=":")
        ax.plot(x_times, b["size_zscore_tod"], "b-", linewidth=1.8, label="Size Z-score")
        if "size_zscore_no_max" in b.columns:
            ax.plot(x_times, b["size_zscore_no_max"], "c--", linewidth=1,
                    alpha=0.7, label="Ex-largest-trade")
        if "is_outlier" in b.columns:
            outlier_mask = b["is_outlier"].fillna(False)
            ax.fill_between(x_times, 0, 1, where=outlier_mask,
                            color="red", alpha=0.15, transform=ax.get_xaxis_transform(),
                            label="Flagged")
            if "prior_bucket_corroborates" in b.columns:
                corr_mask = b["prior_bucket_corroborates"].fillna(False)
                ax.fill_between(x_times, 0, 1, where=corr_mask,
                                color="red", alpha=0.25, transform=ax.get_xaxis_transform(),
                                label="Corroborated")
        ax.set_ylabel("Size Z-score")
        ax.set_title("Size Z-score (blue) & Ex-largest-trade (cyan)")
        ax.legend(loc="upper left", fontsize=9)
        self._format_x_axis(ax, x_times, x_labels)
        self._apply_circuit_overlay(ax, calc.metrics.get("circuit_type"), x_times)

        self.fig_size.tight_layout(pad=1.5)
        self.canvas_size.draw()

    def _draw_direction_plot(self, calc: FlowMetricsCalculator):
        """Tab 3: Direction Z-score (top) + Large/Small Trade Ratio (bottom), stacked vertically."""
        self.fig_direction.clear()
        b = calc.buckets
        if b.empty:
            self.canvas_direction.draw()
            return

        x_times = pd.to_datetime(b["bucket_15"])
        x_labels = [t.strftime("%H:%M") for t in x_times]

        gs = self.fig_direction.add_gridspec(2, 1, height_ratios=[2, 1], hspace=0.30)

        # --- Top: Direction Z-score ---
        ax1 = self.fig_direction.add_subplot(gs[0])
        ax1.axhline(y=0, color="gray", linewidth=0.5, linestyle="--")
        ax1.plot(x_times, b["direction_zscore_tod"], "g-", linewidth=1.8, label="Direction Z-score")
        pos = b["direction_zscore_tod"].clip(lower=0)
        neg = b["direction_zscore_tod"].clip(upper=0)
        ax1.fill_between(x_times, 0, pos, color="green", alpha=0.15)
        ax1.fill_between(x_times, neg, 0, color="red", alpha=0.15)
        ax1.set_ylabel("Direction Z-score")
        ax1.set_title("Direction Z-score (signed: +up / -down)")
        ax1.legend(loc="upper left", fontsize=9)
        self._format_x_axis(ax1, x_times, x_labels)
        # Hide x-labels on the top panel to reduce clutter
        ax1.set_xticklabels([])
        ax1.tick_params(axis="x", labelbottom=False)
        self._apply_circuit_overlay(ax1, calc.metrics.get("circuit_type"), x_times)

        # --- Bottom: Large Trade Ratio (separate axis, no overlay) ---
        ax2 = self.fig_direction.add_subplot(gs[1], sharex=ax1)
        if "large_trade_ratio" in b.columns:
            ax2.bar(x_times, b["large_trade_ratio"], width=0.008, alpha=0.6,
                    color="purple", label="Large Trade Ratio", zorder=2)
        # Also show small trade ratio as complement
        if "large_trade_ratio" in b.columns:
            small_ratio = 1.0 - b["large_trade_ratio"]
            ax2.bar(x_times, small_ratio, width=0.008, alpha=0.4,
                    color="orange", label="Small Trade Ratio", zorder=1)
        ax2.axhline(y=0, color="gray", linewidth=0.5, linestyle="--")
        ax2.set_ylabel("Trade Ratio")
        ax2.set_xlabel("Bucket Time")
        ax2.set_title("Trade Size Participation (purple = large, orange = small)")
        ax2.set_ylim(0, 1.05)
        ax2.legend(loc="upper left", fontsize=9)
        self._format_x_axis(ax2, x_times, x_labels)
        self._apply_circuit_overlay(ax2, calc.metrics.get("circuit_type"), x_times)

        self.fig_direction.tight_layout(pad=1.5)
        self.canvas_direction.draw()

    # ---------------------------------------------------------------
    # Multi-Day Trend (Tab 4)
    # ---------------------------------------------------------------

    def _compute_multi_day_metrics(self, symbol: str, end_date: str) -> pd.DataFrame:
        """Multi-day computation with BucketStore cache.

        Loads all trades for the full window in a single query, then uses
        cached buckets where available to avoid redundant compute_15min_buckets.
        """
        # Fetch trading dates for this symbol (descending)
        trading_dates = get_trading_dates(self.db, symbol)
        trading_dates = [d for d in trading_dates if d <= end_date]
        if len(trading_dates) < 2:
            return pd.DataFrame()

        max_display = min(14, len(trading_dates) - 1)
        display_dates = sorted(trading_dates[:max_display])
        earliest_display = display_dates[0]

        # Check MIN_HISTORY_DAYS
        row = self.con.execute(
            "SELECT COUNT(DISTINCT trade_date) FROM trades WHERE symbol = ? AND trade_date < ?",
            (symbol, earliest_display)
        ).fetchone()
        prior_days = row[0] if row else 0
        if prior_days < self.min_history_days:
            n_avail = min(len(display_dates), max(1, prior_days))
            display_dates = display_dates[-n_avail:]
            if len(display_dates) < 2:
                display_dates = sorted(trading_dates[:min(2, len(trading_dates))])

        window_start = (pd.Timestamp(earliest_display)
                        - pd.Timedelta(days=HISTORICAL_LOOKBACK + 1)).strftime("%Y-%m-%d")
        window_end = display_dates[-1]

        all_trades = self.con.execute("""
            SELECT tradeTime, contractId, contractQuantity, contractRate,
                   contractAmount, trade_date
            FROM trades
            WHERE symbol = ? AND trade_date BETWEEN ? AND ?
            ORDER BY tradeTime
        """, (symbol, window_start, window_end)).df()
        if all_trades.empty:
            return pd.DataFrame()

        # P90 large-trade threshold
        p90_row = self.con.execute("""
            SELECT PERCENTILE_CONT(0.90) WITHIN GROUP (ORDER BY contractQuantity)
            FROM trades WHERE symbol = ?
        """, (symbol,)).fetchone()
        large_th = (float(p90_row[0]) if p90_row and p90_row[0] is not None
                    and not pd.isna(p90_row[0]) else 500.0)

        store = BucketStore(self.db)
        results = []
        for d in display_dates:
            day_trades = all_trades[all_trades["trade_date"] == d].copy()
            if len(day_trades) < 12:
                results.append(self._empty_multi_row(d, day_trades))
                continue

            # Lookback window for this day's TOD stats: [d-30, d-1]
            lb_end = (pd.Timestamp(d) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            lb_start = (pd.Timestamp(d) - pd.Timedelta(days=HISTORICAL_LOOKBACK + 1)).strftime("%Y-%m-%d")

            # TOD stats from cached lookback buckets (no compute_15min_buckets if cached)
            lb_cached = store.get_bulk([symbol], lb_start, lb_end)
            if not lb_cached.empty:
                tod_stats = compute_tod_from_buckets(lb_cached)
            else:
                lb_trades = all_trades[
                    (all_trades["trade_date"] >= lb_start) &
                    (all_trades["trade_date"] <= lb_end)
                ]
                lb_buckets = compute_15min_buckets(lb_trades, large_th)
                tod_stats = pd.DataFrame()
                if not lb_buckets.empty:
                    tod_stats = compute_tod_from_buckets(lb_buckets)
                    # Cache individual days in the lookback for future reuse
                    for lb_date in lb_trades["trade_date"].unique():
                        lb_day_raw = all_trades[all_trades["trade_date"] == lb_date]
                        if len(lb_day_raw) >= 12 and store.get(symbol, lb_date) is None:
                            lb_day_buckets = compute_15min_buckets(lb_day_raw, large_th)
                            store.put(symbol, lb_date, lb_day_buckets, large_th)

            # Day's own buckets from cache or compute
            day_cached = store.get(symbol, d)
            if day_cached is not None:
                buckets = day_cached
            else:
                buckets = compute_15min_buckets(day_trades, large_th)
                if not buckets.empty:
                    store.put(symbol, d, buckets, large_th)

            if buckets.empty or len(buckets) < 2:
                continue
            buckets = add_tod_normalization(buckets, tod_stats)
            buckets = add_outlier_flags(buckets, day_trades)

            b = buckets.dropna(subset=["direction_zscore_tod", "size_zscore_tod"])
            if len(b) < 2:
                continue

            dir_vals = b["direction_zscore_tod"].values
            cum_dir = np.cumsum(dir_vals)
            vr_num = np.var(cum_dir, ddof=1) if len(cum_dir) > 1 else 1.0
            vr_den = len(cum_dir) * np.var(dir_vals, ddof=1) if len(dir_vals) > 1 else 1.0
            vr = vr_num / vr_den if vr_den > 0 else 1.0

            o, h, l, c_val = (float(day_trades["contractRate"].iloc[0]),
                              float(day_trades["contractRate"].max()),
                              float(day_trades["contractRate"].min()),
                              float(day_trades["contractRate"].iloc[-1]))
            dcp = ((c_val / o) - 1) * 100 if o > 0 else 0.0
            ct = ("UPPER" if (abs(h - c_val) / c_val < 0.005) and dcp >= 9.0
                  else "LOWER" if (abs(l - c_val) / c_val < 0.005) and dcp <= -9.0
                  else None)

            results.append({
                "trade_date": d,
                "cum_directional_sum": float(cum_dir[-1]),
                "variance_ratio": float(vr),
                "circuit_type": ct,
                "daily_change_pct": dcp,
                "total_volume": int(day_trades["contractQuantity"].sum()),
                "total_turnover": float(day_trades["contractAmount"].sum()),
                "n_buckets": len(b),
                "n_outlier_buckets": int(b["is_outlier"].sum()),
                "n_elevated_buckets": int(b["is_elevated"].sum()),
                "insufficient_data": False,
            })

        return pd.DataFrame(results)

    def _empty_multi_row(self, d: str, day_trades) -> dict:
        vol = int(day_trades["contractQuantity"].sum()) if not day_trades.empty else 0
        to = float(day_trades["contractAmount"].sum()) if not day_trades.empty else 0
        return {
            "trade_date": d, "cum_directional_sum": None, "variance_ratio": None,
            "circuit_type": None, "daily_change_pct": None,
            "total_volume": vol, "total_turnover": to,
            "n_buckets": 0, "n_outlier_buckets": None, "n_elevated_buckets": None,
            "insufficient_data": True,
        }

    def _compute_and_draw_multi_day(self, symbol: str, end_date: str):
        """Compute and draw the multi-day trend chart."""
        import time
        t0 = time.time()

        df = self._compute_multi_day_metrics(symbol, end_date)
        elapsed = time.time() - t0

        if df.empty:
            self.multi_info_label.setText("Not enough trading data for multi-day view")
            self.fig_multi.clear()
            self.canvas_multi.draw()
            return

        n_days = len(df)
        info_parts = [f"Last {n_days} trading days | Computed in {elapsed:.1f}s"]
        has_insufficient = bool(df["insufficient_data"].any()) if "insufficient_data" in df.columns else False
        if has_insufficient:
            n_ok = (~df["insufficient_data"]).sum()
            info_parts.append(f"({n_ok} with full metrics, {n_days - n_ok} with insufficient data)")
        self.multi_info_label.setText(" | ".join(info_parts))

        self._draw_multi_day_chart(df)

    def _draw_multi_day_chart(self, df: pd.DataFrame):
        """Draw two stacked subplots: Cum Dir Sum bars (top), VR bars (bottom)."""
        self.fig_multi.clear()
        if df.empty:
            self.canvas_multi.draw()
            return

        # Ensure chronological order
        df = df.sort_values("trade_date").reset_index(drop=True)
        x_pos = np.arange(len(df))
        x_labels = [d[-5:] for d in df["trade_date"]]  # "MM-DD" labels

        # Circuit mask
        has_circuit = "circuit_type" in df.columns
        circuit_days = (
            df["circuit_type"].notna() & (df["circuit_type"] != "")
        ) if has_circuit else pd.Series([False] * len(df))

        gs = self.fig_multi.add_gridspec(2, 1, height_ratios=[1, 1], hspace=0.35)

        # --- Top: Cum Dir Sum ---
        ax1 = self.fig_multi.add_subplot(gs[0])
        vals_cd = df["cum_directional_sum"].values
        colors_cd = ["#388e3c" if v and v > 0 else "#d32f2f" if v and v < 0
                      else "#999" for v in vals_cd]
        ax1.bar(x_pos, [v if v else 0 for v in vals_cd], color=colors_cd,
                width=0.6, edgecolor="white", linewidth=0.5, zorder=2)
        ax1.axhline(y=0, color="gray", linewidth=0.5, linestyle="--", zorder=1)
        ax1.set_ylabel("Cum Dir Sum")
        ax1.set_title("Cumulative Directional Sum by Day")

        # Circuit highlights on Cum Dir Sum
        for i, is_circuit in enumerate(circuit_days):
            if is_circuit:
                ct = df.iloc[i]["circuit_type"]
                color = "#c62828" if ct == "UPPER" else "#1565c0"
                ax1.get_children()[i].set_edgecolor(color)
                ax1.get_children()[i].set_linewidth(2)

        # --- Bottom: Variance Ratio ---
        ax2 = self.fig_multi.add_subplot(gs[1])
        vals_vr = df["variance_ratio"].values
        colors_vr = ["#1976d2" if v else "#ccc" for v in vals_vr]
        ax2.bar(x_pos, [v if v else 0 for v in vals_vr], color=colors_vr,
                width=0.6, edgecolor="white", linewidth=0.5, zorder=2)
        ax2.axhline(y=1, color="orange", linewidth=0.8, linestyle=":", zorder=1,
                    label="VR = 1 (random walk)")
        ax2.set_ylabel("Variance Ratio")
        ax2.set_xlabel("Trading Date")
        ax2.set_title("Variance Ratio by Day")
        ax2.legend(loc="upper left", fontsize=8)

        # Circuit highlights on VR
        for i, is_circuit in enumerate(circuit_days):
            if is_circuit:
                ct = df.iloc[i]["circuit_type"]
                color = "#c62828" if ct == "UPPER" else "#1565c0"
                ax2.get_children()[i].set_edgecolor(color)
                ax2.get_children()[i].set_linewidth(2)

        # Shared x-axis formatting
        for ax in [ax1, ax2]:
            ax.set_xticks(x_pos)
            ax.set_xticklabels(x_labels, fontsize=8, rotation=45)
            ax.tick_params(axis="x", labelsize=8)
            # Circuit band overlay
            if bool(circuit_days.any()):
                yl, yh = ax.get_ylim()
                for i, is_circuit in enumerate(circuit_days):
                    if is_circuit:
                        ct = df.iloc[i]["circuit_type"]
                        color = "red" if ct == "UPPER" else "blue"
                        ax.axvspan(i - 0.4, i + 0.4, color=color, alpha=0.06, zorder=0)

        self.fig_multi.tight_layout(pad=1.5)
        self.canvas_multi.draw()

    def _clear_plot(self):
        for fig, canvas in [
            (self.fig_overview, self.canvas_overview),
            (self.fig_size, self.canvas_size),
            (self.fig_direction, self.canvas_direction),
            (self.fig_multi, self.canvas_multi),
        ]:
            fig.clear()
            canvas.draw()
        for lbl in [self.lbl_symbol, self.lbl_date, self.lbl_buckets,
                     self.lbl_cum_dir, self.lbl_vr, self.lbl_circuit,
                     self.lbl_outliers, self.lbl_elevated, self.lbl_volume]:
            lbl.setText("—")
        self.multi_info_label.setText("")

    def onDeleteWidget(self):
        super().onDeleteWidget()
