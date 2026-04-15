import os
import csv
import threading
from pathlib import Path
from typing import List, Tuple, Dict, Optional
from datetime import datetime

import duckdb
import pandas as pd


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
            self._ensure_schema()

    def _ensure_schema(self):
        """Ensure trades table exists"""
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
            CREATE TABLE IF NOT EXISTS companies (
                symbol VARCHAR PRIMARY KEY,
                company_name VARCHAR,
                sector VARCHAR
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS sharesansar_daily (
                Date DATE,
                Symbol VARCHAR,
                Open DOUBLE,
                High DOUBLE,
                Low DOUBLE,
                Close DOUBLE,
                Volume BIGINT,
                Turnover DOUBLE,
                Change DOUBLE,
                PercentChange DOUBLE,
                Type VARCHAR,
                source_file VARCHAR,
                PRIMARY KEY (Symbol, Date)
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS sharesansar_indices (
                IndexID VARCHAR,
                IndexName VARCHAR,
                Date DATE,
                index_value DOUBLE,
                change DOUBLE,
                percent_change DOUBLE,
                Type VARCHAR,
                source_file VARCHAR
            )
        """)

        self._main_conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_features (
                symbol VARCHAR,
                trade_date DATE,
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
            "companies": "symbol",
            "sharesansar_daily": "Symbol, Date",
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
    """Get all unique symbols from trades table"""
    result = conn.execute(
        "SELECT DISTINCT symbol FROM trades ORDER BY symbol"
    ).fetchall()
    return [r[0] for r in result]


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


def sync_companies(conn: DuckDBConnection) -> int:
    """Fetch company info from ShareHub API and update the companies table"""
    import requests

    try:
        res = requests.get(
            "https://sharehubnepal.com/live/api/v2/nepselive/home-page-data", timeout=10
        )
        data = res.json()
        companies = data.get("liveCompanyData", [])

        records = []
        for c in companies:
            if c.get("symbol"):
                records.append(
                    (c.get("symbol"), c.get("securityName", ""), c.get("sector", ""))
                )

        if records:
            cursor = conn.get_cursor()
            cursor.execute("BEGIN TRANSACTION")
            cursor.execute("DELETE FROM companies")
            cursor.executemany("INSERT INTO companies VALUES (?, ?, ?)", records)
            cursor.execute("COMMIT")
            return len(records)
    except Exception as e:
        pass
    return 0


def get_sectors(conn: DuckDBConnection) -> List[str]:
    """Get unique sectors from companies table"""
    try:
        res = conn.execute(
            "SELECT DISTINCT sector FROM companies WHERE sector IS NOT NULL AND sector != '' ORDER BY sector"
        ).fetchall()
        return [r[0] for r in res]
    except:
        return []


def get_company_map(conn: DuckDBConnection) -> Dict[str, dict]:
    """Get symbol to company details mapping"""
    try:
        res = conn.execute(
            "SELECT symbol, company_name, sector FROM companies"
        ).fetchall()
        return {r[0]: {"name": r[1], "sector": r[2]} for r in res}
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
            cursor.execute(
                "DELETE FROM trades WHERE symbol = ? AND trade_date = ?", (symbol, date)
            )

            cursor.register("temp_df", df)
            cursor.execute("""
                INSERT INTO trades 
                SELECT * FROM temp_df
            """)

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
