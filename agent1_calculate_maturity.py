"""
Agent 1: 80% Coverage Maturity Algorithm
Calculates when symbols reach 80% coverage and generates symbol_maturity_dates.csv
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
# Check if running from worktree or main directory
if Path(
    ".ralphy-worktrees/agent-1-1769898519843-9n4x8f/agent1/output/master_positions.parquet"
).exists():
    INPUT_FILE = Path(
        ".ralphy-worktrees/agent-1-1769898519843-9n4x8f/agent1/output/master_positions.parquet"
    )
    OUTPUT_DIR = Path(".ralphy-worktrees/agent-1-1769898519843-9n4x8f/agent1/output")
elif Path("agent1/output/master_positions.parquet").exists():
    INPUT_FILE = Path("agent1/output/master_positions.parquet")
    OUTPUT_DIR = Path("agent1/output")
else:
    # Default to worktree path
    INPUT_FILE = Path(
        ".ralphy-worktrees/agent-1-1769898519843-9n4x8f/agent1/output/master_positions.parquet"
    )
    OUTPUT_DIR = Path(".ralphy-worktrees/agent-1-1769898519843-9n4x8f/agent1/output")


def load_master_positions():
    """Load the master positions parquet file"""
    logger.info(f"Loading {INPUT_FILE}...")
    if not INPUT_FILE.exists():
        logger.error(f"File not found: {INPUT_FILE}")
        return None

    df = pd.read_parquet(INPUT_FILE)
    logger.info(f"Loaded {len(df)} records")
    logger.info(f"Date range: {df['date'].min()} to {df['date'].max()}")
    logger.info(f"Unique symbols: {df['symbol'].nunique()}")
    return df


def calculate_daily_coverage(positions_df):
    """
    Calculate daily coverage ratios for each symbol-date
    coverage_ratio = accounted_volume / total_volume
    where accounted_volume = sum of buys from brokers with cumulative_position >= 0
    """
    logger.info("Calculating daily coverage ratios...")

    # Calculate total volume per symbol-date
    daily_totals = (
        positions_df.groupby(["symbol", "date"])
        .agg({"dailyBuy": "sum", "dailySell": "sum"})
        .reset_index()
    )
    daily_totals["total_volume"] = daily_totals["dailyBuy"] + daily_totals["dailySell"]

    # Filter brokers with non-negative cumulative position
    positive_position_brokers = positions_df[positions_df["cumulativePosition"] >= 0]

    # Calculate accounted volume (buys from brokers with position >= 0)
    accounted_volume = (
        positive_position_brokers.groupby(["symbol", "date"])
        .agg({"dailyBuy": "sum"})
        .reset_index()
    )
    accounted_volume.rename(columns={"dailyBuy": "accounted_volume"}, inplace=True)

    # Merge and calculate coverage ratio
    coverage = pd.merge(
        daily_totals, accounted_volume, on=["symbol", "date"], how="left"
    ).fillna(0)

    coverage["coverage_ratio"] = np.where(
        coverage["total_volume"] > 0,
        coverage["accounted_volume"] / coverage["total_volume"],
        0,
    )

    # Filter out low volume days (minimum 1000 shares)
    coverage = coverage[coverage["total_volume"] >= 1000]

    logger.info(f"Calculated coverage for {len(coverage)} symbol-date combinations")
    return coverage


def find_maturity_dates(coverage_df, consecutive_days=5, coverage_threshold=0.80):
    """
    Find first date when symbol reaches 5 consecutive days with >= 80% coverage
    """
    logger.info(
        f"Finding maturity dates (>{coverage_threshold * 100}% coverage for {consecutive_days} consecutive days)..."
    )

    maturity_dates = []

    for symbol in coverage_df["symbol"].unique():
        symbol_data = coverage_df[coverage_df["symbol"] == symbol].copy()
        symbol_data = symbol_data.sort_values("date")

        if len(symbol_data) == 0:
            continue

        first_trade_date = symbol_data["date"].min()

        # Check for consecutive trading days with coverage >= threshold
        symbol_data["coverage_met"] = (
            symbol_data["coverage_ratio"] >= coverage_threshold
        )
        symbol_data["date"] = pd.to_datetime(symbol_data["date"])

        # Find streaks of consecutive days
        maturity_date = None
        coverage_at_maturity = None
        days_to_maturity = None

        dates = symbol_data["date"].tolist()
        coverage_met = symbol_data["coverage_met"].tolist()
        coverage_ratios = symbol_data["coverage_ratio"].tolist()

        for i in range(len(dates) - consecutive_days + 1):
            # Check if we have 5 consecutive calendar days
            consecutive = True
            for j in range(consecutive_days - 1):
                day_diff = (dates[i + j + 1] - dates[i + j]).days
                if day_diff != 1:  # Not consecutive
                    consecutive = False
                    break

            if consecutive and all(coverage_met[i : i + consecutive_days]):
                maturity_date = dates[i + consecutive_days - 1]
                coverage_at_maturity = coverage_ratios[i + consecutive_days - 1]
                days_to_maturity = (maturity_date - first_trade_date).days
                break

        maturity_dates.append(
            {
                "symbol": symbol,
                "firstTradeDate": first_trade_date.strftime("%Y-%m-%d"),
                "effectiveStartDate": maturity_date.strftime("%Y-%m-%d")
                if maturity_date
                else None,
                "daysToMaturity": days_to_maturity if maturity_date else None,
                "coverageRatioAtMaturity": round(coverage_at_maturity, 4)
                if coverage_at_maturity
                else None,
                "maturityReached": maturity_date is not None,
            }
        )

    maturity_df = pd.DataFrame(maturity_dates)
    logger.info(
        f"Found {maturity_df['maturityReached'].sum()} symbols that reached maturity"
    )
    logger.info(
        f"Found {(~maturity_df['maturityReached']).sum()} symbols that never reached maturity"
    )

    return maturity_df


def export_maturity_data(maturity_df, coverage_df):
    """Export maturity data to CSV"""
    logger.info("Exporting maturity data...")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # Export symbol_maturity_dates.csv
    output_cols = [
        "symbol",
        "firstTradeDate",
        "effectiveStartDate",
        "daysToMaturity",
        "coverageRatioAtMaturity",
    ]
    output_df = maturity_df[output_cols].copy()

    output_file = OUTPUT_DIR / "symbol_maturity_dates.csv"
    output_df.to_csv(output_file, index=False)
    logger.info(f"Exported {output_file}")

    # Export coverage_timeseries.csv for visualization
    coverage_file = OUTPUT_DIR / "coverage_timeseries.csv"
    coverage_df.to_csv(coverage_file, index=False)
    logger.info(f"Exported {coverage_file}")

    # Generate validation report
    report_file = OUTPUT_DIR / "maturity_validation_report.txt"
    with open(report_file, "w") as f:
        f.write("Maturity Validation Report\n")
        f.write("=" * 50 + "\n")
        f.write(f"Generated: {datetime.now().isoformat()}\n\n")
        f.write(f"Total Symbols: {len(maturity_df)}\n")
        f.write(f"Reached Maturity: {maturity_df['maturityReached'].sum()}\n")
        f.write(
            f"Never Reached Maturity: {(~maturity_df['maturityReached']).sum()}\n\n"
        )

        if maturity_df["maturityReached"].sum() > 0:
            f.write("Sample Symbols That Reached Maturity:\n")
            f.write("-" * 50 + "\n")
            sample = maturity_df[maturity_df["maturityReached"]].head(10)
            for _, row in sample.iterrows():
                f.write(
                    f"  {row['symbol']}: {row['firstTradeDate']} -> {row['effectiveStartDate']} "
                    f"({row['daysToMaturity']} days)\n"
                )

        f.write("\n")
        f.write("Symbols That Never Reached Maturity (COLD):\n")
        f.write("-" * 50 + "\n")
        cold_symbols = maturity_df[~maturity_df["maturityReached"]]["symbol"].tolist()
        for symbol in cold_symbols[:20]:  # First 20
            f.write(f"  {symbol}\n")
        if len(cold_symbols) > 20:
            f.write(f"  ... and {len(cold_symbols) - 20} more\n")

    logger.info(f"Exported {report_file}")

    return output_file


def main():
    """Main execution"""
    logger.info("=" * 50)
    logger.info("Agent 1: 80% Coverage Maturity Algorithm")
    logger.info("=" * 50)

    # Load master positions
    positions_df = load_master_positions()
    if positions_df is None or positions_df.empty:
        logger.error("No data to process!")
        return

    # Calculate daily coverage ratios
    coverage_df = calculate_daily_coverage(positions_df)

    # Find maturity dates
    maturity_df = find_maturity_dates(coverage_df)

    # Export data
    output_file = export_maturity_data(maturity_df, coverage_df)

    logger.info("=" * 50)
    logger.info("Agent 1: Maturity Algorithm Complete")
    logger.info(f"Output: {output_file}")
    logger.info("=" * 50)


if __name__ == "__main__":
    main()
