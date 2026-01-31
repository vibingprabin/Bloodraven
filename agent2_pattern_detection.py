"""
Agent 2: Pattern Detection
Implements Ghost Selling, Volume Cycling, and Temporal Pattern Analysis
"""

import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime, timedelta
import logging

# Setup logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Paths
AGENT1_OUTPUT = Path("agent1/output")
AGENT2_OUTPUT = Path("agent2/output")


def load_foundation_data():
    """
    Load foundation data from Agent 1 output
    Returns master_positions and maturity_dates with HOT period filtering applied
    """
    logger.info("=" * 50)
    logger.info("Loading Foundation Data")
    logger.info("=" * 50)

    # Load master positions
    master_positions_file = AGENT1_OUTPUT / "master_positions.parquet"
    if not master_positions_file.exists():
        logger.error(f"File not found: {master_positions_file}")
        return None, None

    positions_df = pd.read_parquet(master_positions_file)
    logger.info(f"Loaded {len(positions_df)} position records")
    logger.info(
        f"Date range: {positions_df['date'].min()} to {positions_df['date'].max()}"
    )
    logger.info(f"Unique symbols: {positions_df['symbol'].nunique()}")
    logger.info(f"Unique brokers: {positions_df['broker'].nunique()}")

    # Load maturity dates
    maturity_file = AGENT1_OUTPUT / "symbol_maturity_dates.csv"
    if not maturity_file.exists():
        logger.error(f"File not found: {maturity_file}")
        return positions_df, None

    maturity_df = pd.read_csv(maturity_file)
    logger.info(f"Loaded maturity data for {len(maturity_df)} symbols")

    # Filter to HOT period only (date >= effectiveStartDate per symbol)
    positions_df = filter_hot_period(positions_df, maturity_df)

    return positions_df, maturity_df


def filter_hot_period(positions_df, maturity_df):
    """
    Filter positions data to HOT period only (date >= effectiveStartDate per symbol)

    HOT (High Observability Threshold) period begins when a symbol reaches
    80% coverage for 5 consecutive days. Only data from this point forward
    is considered reliable for pattern detection.

    Args:
        positions_df: DataFrame with columns ['symbol', 'date', 'broker', ...]
        maturity_df: DataFrame with columns ['symbol', 'effectiveStartDate', ...]

    Returns:
        Filtered positions DataFrame containing only HOT period data
    """
    logger.info("=" * 50)
    logger.info("Filtering to HOT Period Only")
    logger.info("=" * 50)

    # Convert dates to datetime
    positions_df = positions_df.copy()
    positions_df["date"] = pd.to_datetime(positions_df["date"])

    maturity_df = maturity_df.copy()

    # Filter to only symbols with valid effectiveStartDate (not null/NaN)
    hot_symbols = maturity_df[maturity_df["effectiveStartDate"].notna()].copy()
    hot_symbols["effectiveStartDate"] = pd.to_datetime(
        hot_symbols["effectiveStartDate"]
    )

    logger.info(f"Symbols with maturity data: {len(hot_symbols)}")
    logger.info(
        f"Symbols without maturity (COLD): {len(maturity_df) - len(hot_symbols)}"
    )

    if len(hot_symbols) == 0:
        logger.warning(
            "No symbols have reached HOT period (effectiveStartDate is null for all)"
        )
        logger.warning("Returning empty DataFrame - no HOT data available for analysis")
        return positions_df.iloc[0:0]  # Return empty DataFrame with same columns

    # Create a dictionary for quick lookup: symbol -> effectiveStartDate
    symbol_start_dates = dict(
        zip(hot_symbols["symbol"], hot_symbols["effectiveStartDate"])
    )

    # Filter positions to only include dates >= effectiveStartDate for each symbol
    # Use a merge-based approach for efficiency
    hot_positions = positions_df.merge(
        hot_symbols[["symbol", "effectiveStartDate"]], on="symbol", how="inner"
    )

    # Filter: keep only records where date >= effectiveStartDate
    hot_positions = hot_positions[
        hot_positions["date"] >= hot_positions["effectiveStartDate"]
    ]

    # Drop the effectiveStartDate column (was only needed for filtering)
    hot_positions = hot_positions.drop(columns=["effectiveStartDate"])

    logger.info(f"HOT period records: {len(hot_positions)}")
    logger.info(f"HOT period symbols: {hot_positions['symbol'].nunique()}")
    if len(hot_positions) > 0:
        logger.info(
            f"HOT period date range: {hot_positions['date'].min()} to {hot_positions['date'].max()}"
        )

    return hot_positions


def main():
    """Main execution"""
    logger.info("=" * 50)
    logger.info("Agent 2: Pattern Detection")
    logger.info("=" * 50)

    # Ensure output directory exists
    AGENT2_OUTPUT.mkdir(parents=True, exist_ok=True)

    # Load foundation data with HOT period filtering
    positions_df, maturity_df = load_foundation_data()

    if positions_df is None or positions_df.empty:
        logger.warning("No HOT period data available for analysis!")
        logger.info("This is expected if no symbols have reached maturity yet.")
        return

    logger.info("=" * 50)
    logger.info("Agent 2: Foundation Data Loaded")
    logger.info(
        f"Ready for pattern detection on {len(positions_df)} HOT period records"
    )
    logger.info("=" * 50)


if __name__ == "__main__":
    main()
