import os
import csv
import logging
import threading
from pathlib import Path
from typing import List, Tuple, Dict, Optional
from datetime import datetime

import duckdb
import pandas as pd

# File-based logger for macro engine diagnostics (GUI app has no terminal)
_log = logging.getLogger("macro_engine")
_log.setLevel(logging.DEBUG)
_fh = logging.FileHandler("macro_engine.log", mode="a", encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
_log.handlers.clear()
_log.addHandler(_fh)
_log.info("=== macro_engine logger initialized ===")
_log.info("Log file: %s", os.path.abspath("macro_engine.log"))

# Re-export for use in widget code (GUI apps have no visible console)
macro_logger = _log


class NepseContext:
    def __init__(
        self,
        db: "DuckDBConnection",
        symbol: str = None,
        start_date: str = None,
        end_date: str = None,
    ):
        self.db = db
        self.symbol = symbol
        self.start_date = start_date
        self.end_date = end_date


class DuckDBConnection:
    """Thread-safe DuckDB connection manager for Orange widgets"""

    _instance = None
    _lock = threading.Lock()
    _main_conn = None
    _thread_local = threading.local()
    _db_path = None

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def initialize(self, db_path: str):
        """Initialize connection to DuckDB file"""
        if self._main_conn is None or self._db_path != db_path:
            if self._main_conn:
                self._main_conn.close()
            self._db_path = db_path
            self._main_conn = duckdb.connect(db_path)
            # Fix IO Error: Failed to create directory "\\.tmp" by setting explicit temp dir
            tmp_dir = os.path.join(os.path.dirname(db_path), f"{os.path.basename(db_path)}.tmp")
            try:
                os.makedirs(tmp_dir, exist_ok=True)
                self._main_conn.execute(f"PRAGMA temp_directory='{tmp_dir}'")
                self._main_conn.execute("PRAGMA memory_limit='4GB'")
            except Exception as e:
                import logging
                logging.getLogger("macro_engine").error(f"Failed to set temp dir or memory limit: {e}")
            self._ensure_schema()

    def _ensure_schema(self):
        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                symbol VARCHAR,
                trade_date DATE,
                contractId BIGINT,
                buyerMemberId VARCHAR,
                sellerMemberId VARCHAR,
                contractQuantity INTEGER,
                contractRate DOUBLE,
                contractAmount DOUBLE,
                tradeTime TIMESTAMP,
                source_file VARCHAR
            )
        """)
        
        # Indices to massively speed up JOINs and filtering across 5M+ rows
        self._main_conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol)")
        self._main_conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date)")

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS metadata (
                symbol VARCHAR,
                date DATE,
                status VARCHAR,
                total_trades INTEGER,
                note VARCHAR,
                timestamp TIMESTAMP,
                source_file VARCHAR
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS brokers (
                broker_id INTEGER PRIMARY KEY,
                broker_name VARCHAR NOT NULL
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS sectors (
                sector_id INTEGER PRIMARY KEY,
                sector_name VARCHAR
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS stocks (
                symbol VARCHAR PRIMARY KEY,
                core_capital BIGINT,
                promoter_shares DOUBLE,
                public_shares DOUBLE,
                local DOUBLE,
                listed_date DATE,
                expired_date DATE,
                sector_id INTEGER
            )
        """)

        # daily_features: computed ML features per symbol per trading date
        # Columns must match exactly what OWFeaturesManager inserts
        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_features (
                symbol VARCHAR NOT NULL,
                trade_date DATE NOT NULL,
                close_price DOUBLE,
                vwap DOUBLE,
                total_volume BIGINT,
                total_turnover DOUBLE,
                buy_gini DOUBLE,
                sell_gini DOUBLE,
                gini_delta DOUBLE,
                rebuilt_transactions_count INTEGER,
                avg_rebuilt_trade_size DOUBLE,
                wash_trading_pct DOUBLE,
                PRIMARY KEY (symbol, trade_date)
            )
        """)

        # bucket_cache: precomputed 15-min bucket metrics, persisted for closed trading days
        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS bucket_cache (
                symbol VARCHAR NOT NULL,
                trade_date DATE NOT NULL,
                bucket_15 TIMESTAMP NOT NULL,
                n_trades INT,
                total_volume BIGINT,
                total_turnover DOUBLE,
                close_price DOUBLE,
                up_tick_volume BIGINT,
                down_tick_volume BIGINT,
                net_tick_volume INT,
                large_trade_volume BIGINT,
                small_trade_volume BIGINT,
                large_trade_ratio DOUBLE,
                median_trade_size DOUBLE,
                max_single_trade_volume BIGINT,
                avg_price DOUBLE,
                bucket_ts VARCHAR,
                large_threshold_used DOUBLE,
                PRIMARY KEY (symbol, trade_date, bucket_15)
            )
        """)

        # daily_broker_flows: pre-aggregated broker-level daily ledger for campaign forensics
        self._main_conn.execute("""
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

        # daily_bilateral_flows: exact flow exchanged directly between buyer and seller (for collusion graph)
        self._main_conn.execute("""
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
        self._main_conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_dbf_symbol_date
            ON daily_broker_flows(symbol, trade_date)
        """)
        self._main_conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_dbilf_symbol_date
            ON daily_bilateral_flows(symbol, trade_date)
        """)

        # Optimize pragma settings for bulk operations
        self._main_conn.execute("PRAGMA memory_limit='1GB'")

        # Tables that were renamed/removed in past versions — safe to drop if present
        legacy_tables = [
            "companies",
            "sharehub_daily",
            "sharesansar_daily",
            "sharesansar_indices",
            "holdings_delta_daily",
            # NOTE: daily_features is NOT here — it is a live table managed by OWFeaturesManager
        ]
        for tbl in legacy_tables:
            try:
                self._main_conn.execute(f"DROP TABLE IF EXISTS {tbl}")
            except Exception:
                pass

    def get_cursor(self):
        """Get thread-local cursor for query execution"""
        if (
            not hasattr(self._thread_local, "cursor")
            or self._thread_local.cursor is None
        ):
            if self._main_conn is None:
                raise RuntimeError("DuckDB not initialized. Call initialize() first.")
            self._thread_local.cursor = self._main_conn.cursor()
        return self._thread_local.cursor

    def repair_database(self):
        if self._db_path:
            db_path = self._db_path
            self.close()
            self.initialize(db_path)
            self._thread_local = threading.local()

        cursor = self.get_cursor()

        try:
            cursor.execute(
                "DELETE FROM trades WHERE contractId IS NULL OR contractQuantity IS NULL"
            )
        except Exception:
            pass

        tables_to_repair = {
            "trades": "contractId, symbol, trade_date",
            "brokers": "broker_id",
            "stocks": "symbol",
            "sectors": "sector_id",
            "daily_features": "symbol, trade_date",
        }

        for table, pk in tables_to_repair.items():
            try:
                res = cursor.execute(
                    f"SELECT COUNT(*) FROM information_schema.tables WHERE table_name = '{table}'"
                ).fetchone()
                if not res or res[0] == 0:
                    continue

                temp_name = f"temp_repair_{table}"
                cursor.execute(f"DROP TABLE IF EXISTS {temp_name}")
                cursor.execute(f"""
                    CREATE TABLE {temp_name} AS 
                    SELECT * EXCLUDE(rn) FROM (
                        SELECT *, ROW_NUMBER() OVER(PARTITION BY {pk}) as rn 
                        FROM {table}
                    ) WHERE rn = 1
                """)

                cursor.execute(f"DROP TABLE {table}")
            except Exception as e:
                print(f"Failed to rebuild {table}: {e}")
                continue

        # Recreate all tables with their PRIMARY KEY constraints
        self._ensure_schema()

        # Now restore data from temp tables into the recreated tables with PKs
        for table in tables_to_repair.keys():
            try:
                temp_name = f"temp_repair_{table}"
                res = cursor.execute(
                    f"SELECT COUNT(*) FROM information_schema.tables WHERE table_name = '{temp_name}'"
                ).fetchone()
                if res and res[0] > 0:
                    # INSERT INTO with PRIMARY KEYs now enforced - ON CONFLICT works
                    cursor.execute(f"INSERT INTO {table} SELECT * FROM {temp_name}")
                    cursor.execute(f"DROP TABLE {temp_name}")
            except Exception as e:
                print(f"Failed to restore {table}: {e}")
                pass

    def execute(self, sql: str, params: Optional[Tuple] = None):
        """Execute SQL and return cursor"""
        cursor = self.get_cursor()
        if params:
            return cursor.execute(sql, params)
        return cursor.execute(sql)

    def query_df(self, sql: str, params: Optional[Tuple] = None) -> pd.DataFrame:
        """Execute query and return pandas DataFrame"""
        cursor = self.get_cursor()
        if params:
            return cursor.execute(sql, params).df()
        return cursor.execute(sql).df()

    def close(self):
        """Close main connection"""
        if self._main_conn:
            self._main_conn.close()
            self._main_conn = None
            self._db_path = None


def get_schema(conn: DuckDBConnection) -> Dict[str, List[Tuple[str, str]]]:
    """Get database schema - tables and their columns with types"""
    try:
        tables = conn.execute("SHOW TABLES").fetchall()
        schema = {}
        for (table_name,) in tables:
            cols = conn.execute(f"DESCRIBE {table_name}").fetchall()
            schema[table_name] = [(col[0], col[1]) for col in cols]
        return schema
    except Exception:
        return {}


def get_table_stats(conn: DuckDBConnection) -> Dict[str, int]:
    """Get row counts for each table"""
    try:
        tables = conn.execute("SHOW TABLES").fetchall()
        stats = {}
        for (table_name,) in tables:
            count = conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            stats[table_name] = count
        return stats
    except Exception:
        return {}


def get_symbols(conn: DuckDBConnection) -> List[str]:
    try:
        result = conn.execute("SELECT symbol FROM stocks ORDER BY symbol").fetchall()

        if not result:
            sync_nepsetrading_data(conn)
            result = conn.execute(
                "SELECT symbol FROM stocks ORDER BY symbol"
            ).fetchall()

        return [r[0] for r in result]
    except Exception:
        return []


def get_date_range(
    conn: DuckDBConnection, symbol: Optional[str] = None
) -> Tuple[str, str]:
    """Get min/max trade dates for symbol (or all if None)"""
    if symbol:
        result = conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date) FROM trades WHERE symbol = ?",
            (symbol,),
        ).fetchone()
    else:
        result = conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date) FROM trades"
        ).fetchone()

    if result and result[0] and result[1]:
        return (str(result[0]), str(result[1]))
    return ("2023-01-01", datetime.now().strftime("%Y-%m-%d"))


def get_trading_dates(
    conn: DuckDBConnection, symbol: Optional[str] = None
) -> List[str]:
    """Get all unique trading dates sorted descending (newest first)"""
    if symbol:
        result = conn.execute(
            "SELECT DISTINCT trade_date FROM trades WHERE symbol = ? ORDER BY trade_date DESC",
            (symbol,),
        ).fetchall()
    else:
        result = conn.execute(
            "SELECT DISTINCT trade_date FROM trades ORDER BY trade_date DESC"
        ).fetchall()

    return [str(r[0]) for r in result]


def get_trades(
    conn: DuckDBConnection,
    symbol: str,
    start_date: str,
    end_date: str,
    limit: Optional[int] = None,
) -> pd.DataFrame:
    """Fetch trades for symbol and date range"""
    sql = """
        SELECT 
            symbol,
            trade_date,
            contractId,
            buyerMemberId,
            sellerMemberId,
            contractQuantity,
            contractRate,
            contractAmount,
            tradeTime
        FROM trades
        WHERE symbol = ?
          AND trade_date BETWEEN ? AND ?
        ORDER BY trade_date DESC, tradeTime DESC
    """
    if limit:
        sql += f" LIMIT {limit}"

    return conn.query_df(sql, (symbol, start_date, end_date))


def get_broker_map(conn: DuckDBConnection) -> Dict[str, str]:
    """Get broker ID to name mapping from brokers table"""
    try:
        result = conn.execute("SELECT broker_id, broker_name FROM brokers").fetchall()
        return {str(r[0]): r[1] for r in result}
    except:
        return {}


# ─── nepsetrading.com stock/sector sync ─────────────────────────────────────

_NEPSE_TRADING_API_URL = os.getenv(
    "NEPSE_TRADING_API_URL",
    "https://nepsetrading.com/api/chart-data",
)
_NEPSE_TRADING_PATH = (
    "?path=%2Fstocks-listed%3Flimit%3D500%26equity_only%3Dtrue"
)


def sync_nepsetrading_data(conn: DuckDBConnection) -> int:
    """Sync stocks + sectors from nepsetrading.com into the local DuckDB.

    Fields mapped to existing schema:
      issued_capital    → core_capital   (Rs 100 par value, same meaning)
      promoter_percentage → promoter_shares (stored as % — matches free-float formula)
      public_percentage → public_shares  (stored as % — matches free-float formula)
      sub_index (uppercased) → sector_name
      local / listed_date / expired_date → 0 / None / None (not provided by API)
    """
    try:
        import requests

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        res = requests.get(
            _NEPSE_TRADING_API_URL + _NEPSE_TRADING_PATH,
            headers=headers, timeout=(5.0, 15.0),
        )
        res.raise_for_status()
        payload = res.json()
        raw = payload.get("data", [])

        # Filter out index instruments (BANKING, HYDROPOWER ticker rows, etc.)
        # They have fullname=null and issued_capital=null
        stocks_raw = [
            r for r in raw
            if r.get("symbol") and r.get("fullname") and r.get("issued_capital")
        ]

        # Normalize sector names to uppercase (API returns mixed case e.g. "Others" / "OTHERS")
        for r in stocks_raw:
            if r.get("sub_index"):
                r["sub_index"] = r["sub_index"].upper()

        # Build sector name → sequential ID mapping (deterministic sort keeps
        # IDs consistent across syncs within the same process session)
        sector_names = sorted({
            r["sub_index"] for r in stocks_raw if r.get("sub_index")
        })
        sector_map: dict[str, int] = {name: i + 1 for i, name in enumerate(sector_names)}
        sector_records = [(v, k) for k, v in sector_map.items()]

        stock_records = []
        for s in stocks_raw:
            stock_records.append((
                s["symbol"],
                int(s["issued_capital"]),                           # core_capital
                float(s.get("promoter_percentage") or 0.0),        # stored as % to match old formula
                float(s.get("public_percentage") or 0.0),          # stored as % to match old formula
                0.0,                                               # local (not provided)
                None,                                              # listed_date (not provided)
                None,                                              # expired_date (not provided)
                sector_map.get(s.get("sub_index") or ""),         # sector_id FK
            ))

        cursor = conn.get_cursor()
        cursor.execute("BEGIN TRANSACTION")
        if sector_records:
            cursor.execute("DELETE FROM sectors")
            cursor.executemany("INSERT INTO sectors VALUES (?, ?)", sector_records)
        if stock_records:
            cursor.execute("DELETE FROM stocks")
            cursor.executemany(
                "INSERT INTO stocks VALUES (?, ?, ?, ?, ?, ?, ?, ?)", stock_records
            )
        cursor.execute("COMMIT")
        return len(stock_records)
    except Exception as e:
        print(f"Error syncing nepsetrading data: {e}")
        return 0





def get_sectors(conn: DuckDBConnection) -> List[str]:
    try:
        res = conn.execute(
            "SELECT DISTINCT sector_name FROM sectors WHERE sector_name IS NOT NULL AND sector_name != '' ORDER BY sector_name"
        ).fetchall()
        return [r[0] for r in res]
    except:
        return []


def get_company_map(conn: DuckDBConnection) -> Dict[str, dict]:
    try:
        res = conn.execute(
            """
            SELECT s.symbol, sec.sector_name 
            FROM stocks s
            LEFT JOIN sectors sec ON s.sector_id = sec.sector_id
            """
        ).fetchall()
        return {r[0]: {"name": r[0], "sector": r[1] or ""} for r in res}
    except:
        return {}


def load_broker_csv(conn: DuckDBConnection, csv_path: str) -> int:
    """Load brokers from CSV file into brokers table"""
    if not os.path.exists(csv_path):
        return 0

    conn.execute("DELETE FROM brokers")

    brokers = []
    with open(csv_path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                broker_id = int(row.get("Broker No", "").strip())
                broker_name = row.get("Broker Name", "").strip()
                if broker_id and broker_name:
                    brokers.append((broker_id, broker_name))
            except (ValueError, KeyError):
                continue

    if brokers:
        cursor = conn.get_cursor()
        cursor.executemany(
            "INSERT INTO brokers (broker_id, broker_name) VALUES (?, ?)", brokers
        )

    return len(brokers)


def scan_csv_files(data_dir: str) -> List[Tuple[str, str, str]]:
    """Scan floorsheet directory and return list of (symbol, date, file_path)"""
    floorsheet_dir = Path(data_dir) / "floorsheet"
    if not floorsheet_dir.exists():
        return []

    files = []
    for symbol_dir in floorsheet_dir.iterdir():
        if not symbol_dir.is_dir():
            continue

        symbol = symbol_dir.name.upper()
        for csv_file in symbol_dir.glob("*.csv"):
            if csv_file.name == "metadata.csv":
                continue

            try:
                date_str = csv_file.stem.replace(f"{symbol}_", "")
                datetime.strptime(date_str, "%Y-%m-%d")
                files.append((symbol, date_str, str(csv_file)))
            except ValueError:
                continue

    return sorted(files)


def get_existing_records(conn: DuckDBConnection) -> set:
    """Get set of (symbol, date) tuples that exist in trades table"""
    result = conn.execute(
        "SELECT DISTINCT symbol, CAST(trade_date AS VARCHAR) FROM trades"
    ).fetchall()
    return {(r[0], r[1]) for r in result}


def import_csv_to_duckdb(
    conn: DuckDBConnection, symbol: str, date: str, csv_path: str
) -> Tuple[bool, int, str]:
    """Import single CSV file to trades table. Returns (success, count, message)"""
    try:
        df = pd.read_csv(csv_path)

        if df.empty:
            return (True, 0, "Empty file")

        df["symbol"] = symbol
        df["trade_date"] = date
        df["source_file"] = csv_path

        required_cols = [
            "contractId",
            "buyerMemberId",
            "sellerMemberId",
            "contractQuantity",
            "contractRate",
            "contractAmount",
            "tradeTime",
        ]

        for col in required_cols:
            if col not in df.columns:
                return (False, 0, f"Missing column: {col}")

        cursor = conn.get_cursor()
        cursor.execute("BEGIN TRANSACTION")

        try:
            cursor.register("temp_df", df)

            # Delete any existing rows for this exact symbol and date to prevent duplicates
            cursor.execute(
                "DELETE FROM trades WHERE symbol = ? AND trade_date = ?",
                (symbol, date),
            )

            # Insert the new rows directly
            cursor.execute(
                "INSERT INTO trades (symbol, trade_date, contractId, buyerMemberId, sellerMemberId, contractQuantity, contractRate, contractAmount, tradeTime, source_file) "
                "SELECT symbol, trade_date, contractId, buyerMemberId, sellerMemberId, contractQuantity, contractRate, contractAmount, tradeTime, source_file "
                "FROM temp_df"
            )

            cursor.execute("COMMIT")

            return (True, len(df), f"Imported {len(df)} trades")

        except Exception as e:
            cursor.execute("ROLLBACK")
            return (False, 0, f"Transaction failed: {e}")

    except Exception as e:
        return (False, 0, f"Error: {e}")


def update_metadata(
    conn: DuckDBConnection,
    symbol: str,
    date: str,
    status: str,
    total_trades: int,
    note: str = "",
):
    """Update metadata table with import status"""
    cursor = conn.get_cursor()
    cursor.execute("DELETE FROM metadata WHERE symbol = ? AND date = ?", (symbol, date))
    cursor.execute(
        """
        INSERT INTO metadata (symbol, date, status, total_trades, note, timestamp, source_file)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """,
        (symbol, date, status, total_trades, note, datetime.now(), ""),
    )


def compute_free_float_map(conn: DuckDBConnection) -> Dict[str, int]:
    """Compute free float shares for each symbol.

    NEPSE par value is Rs 100. Total shares = core_capital / 100.
    Free float shares = total_shares * public_shares / 100.
    Returns dict {symbol: free_float_shares}.
    """
    try:
        df = conn.query_df("""
            SELECT symbol, core_capital, public_shares
            FROM stocks
            WHERE core_capital IS NOT NULL AND public_shares IS NOT NULL
        """)
        result = {}
        for _, r in df.iterrows():
            total_shares = int(r["core_capital"]) // 100
            free_float = int(total_shares * float(r["public_shares"]) / 100.0)
            result[r["symbol"]] = free_float
        return result
    except Exception:
        return {}


def ensure_macro_store(conn: DuckDBConnection):
    """Populate daily_broker_flows incrementally from raw trades.

    Idempotent — only processes dates not yet in the table.
    Call once per scan session to keep the broker ledger current.
    """
    try:
        last = conn.execute(
            "SELECT COALESCE(MAX(trade_date), '2000-01-01') FROM daily_broker_flows"
        ).fetchone()
        if last is None:
            return
        last_date = str(last[0])
        conn.execute("""
            INSERT INTO daily_broker_flows
            (trade_date, symbol, broker_id, buy_volume, sell_volume, net_volume, total_turnover)
            SELECT trade_date, symbol, broker_id,
                   SUM(buy_volume) AS buy_volume,
                   SUM(sell_volume) AS sell_volume,
                   SUM(net_volume) AS net_volume,
                   SUM(turnover) AS total_turnover
            FROM (
                SELECT trade_date, symbol, buyerMemberId AS broker_id,
                       contractQuantity AS buy_volume, 0 AS sell_volume,
                       contractQuantity AS net_volume,
                       contractAmount AS turnover
                FROM trades
                WHERE trade_date > ? AND buyerMemberId IS NOT NULL AND buyerMemberId != ''
                UNION ALL
                SELECT trade_date, symbol, sellerMemberId AS broker_id,
                       0 AS buy_volume, contractQuantity AS sell_volume,
                       -contractQuantity AS net_volume,
                       contractAmount AS turnover
                FROM trades
                WHERE trade_date > ? AND sellerMemberId IS NOT NULL AND sellerMemberId != ''
            ) sub
            GROUP BY trade_date, symbol, broker_id
            ON CONFLICT (trade_date, symbol, broker_id) DO UPDATE SET
                buy_volume = EXCLUDED.buy_volume,
                sell_volume = EXCLUDED.sell_volume,
                net_volume = EXCLUDED.net_volume,
                total_turnover = EXCLUDED.total_turnover
        """, (last_date, last_date))

        # daily_bilateral_flows: exact bilateral flow
        last_b_res = conn.execute("SELECT COALESCE(MAX(trade_date), '2000-01-01') FROM daily_bilateral_flows").fetchone()
        last_b = str(last_b_res[0]) if last_b_res else '2000-01-01'
        _log.info(f"[bilateral_flows] backfilling from {last_b}...")
        conn.execute("""
            INSERT INTO daily_bilateral_flows
            (trade_date, symbol, buyer_broker_id, seller_broker_id, volume, amount)
            SELECT trade_date, symbol, buyerMemberId, sellerMemberId,
                   SUM(contractQuantity) as volume,
                   SUM(contractAmount) as amount
            FROM trades
            WHERE trade_date > ? 
              AND buyerMemberId IS NOT NULL AND buyerMemberId != ''
              AND sellerMemberId IS NOT NULL AND sellerMemberId != ''
            GROUP BY trade_date, symbol, buyerMemberId, sellerMemberId
            ON CONFLICT (trade_date, symbol, buyer_broker_id, seller_broker_id) DO UPDATE SET
                volume = EXCLUDED.volume,
                amount = EXCLUDED.amount
        """, (last_b,))
        _log.info(f"[bilateral_flows] backfill complete")

    except Exception as e:
        _log.error("MACRO STORE ERROR", exc_info=True)
