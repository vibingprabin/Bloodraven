"""
Agent 3: Pivot Data to Broker × Symbol Matrix
Pivots broker_float_holdings.csv for Accumulation Heatmap visualization
"""

import pandas as pd
import numpy as np
from pathlib import Path
import logging

# Setup logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Paths
AGENT1_OUTPUT = Path("agent1/output")
AGENT3_OUTPUT = Path("agent3/output")


def load_broker_float_holdings():
    """Load broker_float_holdings.csv from agent1/output"""
    logger.info("Loading broker_float_holdings.csv...")

    input_file = AGENT1_OUTPUT / "broker_float_holdings.csv"

    if not input_file.exists():
        logger.error(f"File not found: {input_file}")
        logger.error("Run float calculation script first to generate this file.")
        return pd.DataFrame()

    df = pd.read_csv(input_file)
    logger.info(f"Loaded {len(df)} broker-symbol position records")

    return df


def classify_positions(df):
    """Classify positions by float percentage significance"""
    logger.info("Classifying positions by float percentage...")

    # Classify by float percentage thresholds
    conditions = [
        df["float_pct"] > 10,
        df["float_pct"] > 5,
        df["float_pct"] > 2,
    ]
    choices = ["Dominant", "Major", "Significant"]

    df["positionClass"] = np.select(conditions, choices, default="Normal")

    # Count classifications
    class_counts = df["positionClass"].value_counts()

    for cls, count in class_counts.items():
        logger.info(f"  {cls}: {count} positions")

    return df


def filter_significant_positions(df, min_float_pct=1.0):
    """Filter to brokers with positions >1% float"""
    logger.info(f"Filtering to positions > {min_float_pct}% float...")

    filtered = df[df["float_pct"] > min_float_pct].copy()

    logger.info(f"Filtered from {len(df)} to {len(filtered)} positions")
    logger.info(f"Unique brokers: {filtered['brokerName'].nunique()}")
    logger.info(f"Unique symbols: {filtered['symbol'].nunique()}")

    return filtered


def pivot_to_broker_symbol_matrix(df, value_col="float_pct"):
    """
    Pivot data to broker × symbol matrix

    Args:
        df: DataFrame with columns ['brokerName', 'symbol', value_col]
        value_col: Column to use for matrix values (default: float_pct)

    Returns:
        Pivot table with brokers as index, symbols as columns, float_pct as values
    """
    logger.info(f"Pivoting data to broker × symbol matrix using {value_col}...")

    # Create pivot table
    pivot_df = df.pivot_table(
        index="brokerName",
        columns="symbol",
        values=value_col,
        aggfunc="sum",  # In case of duplicates, sum them
        fill_value=0,  # Fill empty cells with 0
    )

    logger.info(f"Pivot matrix shape: {pivot_df.shape}")
    logger.info(
        f"Matrix dimensions: {pivot_df.shape[0]} brokers × {pivot_df.shape[1]} symbols"
    )

    return pivot_df


def create_pivot_matrices(df):
    """
    Create multiple pivot matrices for different use cases
    Returns a dictionary of pivot tables
    """
    logger.info("Creating multiple pivot matrices...")

    matrices = {}

    # 1. Float percentage matrix (primary)
    matrices["broker_symbol_float_matrix"] = pivot_to_broker_symbol_matrix(
        df, "float_pct"
    )

    # 2. Cumulative position matrix
    matrices["broker_symbol_position_matrix"] = pivot_to_broker_symbol_matrix(
        df, "cumulativePosition"
    )

    # 3. Position classification matrix (encoded as numbers for visualization)
    class_encoding = {"Dominant": 3, "Major": 2, "Significant": 1, "Normal": 0}
    df["positionClassEncoded"] = df["positionClass"].map(class_encoding)
    matrices["broker_symbol_class_matrix"] = pivot_to_broker_symbol_matrix(
        df, "positionClassEncoded"
    )

    logger.info(f"Created {len(matrices)} pivot matrices")

    return matrices


def export_matrices(matrices):
    """Export all pivot matrices"""
    logger.info("Exporting pivot matrices...")

    AGENT3_OUTPUT.mkdir(parents=True, exist_ok=True)

    exported_files = []

    for name, matrix in matrices.items():
        output_file = AGENT3_OUTPUT / f"{name}.csv"
        matrix.to_csv(output_file)
        exported_files.append(output_file)
        logger.info(f"Exported {output_file}")

        # Also export as Parquet for faster loading in R/Python
        parquet_file = AGENT3_OUTPUT / f"{name}.parquet"
        matrix.to_parquet(parquet_file)
        logger.info(f"Exported {parquet_file}")

    return exported_files


def generate_summary_report(df, matrices):
    """Generate summary report of the pivot operation"""
    logger.info("Generating summary report...")

    report = []
    report.append("=" * 60)
    report.append("Broker × Symbol Pivot Matrix Report")
    report.append("=" * 60)
    report.append("")

    # Input data summary
    report.append("Input Data (broker_float_holdings.csv):")
    report.append(f"  Total positions: {len(df)}")
    report.append(f"  Unique brokers: {df['brokerName'].nunique()}")
    report.append(f"  Unique symbols: {df['symbol'].nunique()}")
    report.append("")

    # Position classification summary
    if "positionClass" in df.columns:
        class_counts = df["positionClass"].value_counts()
        report.append("Position Classification:")
        for cls, count in class_counts.items():
            pct = (count / len(df)) * 100
            report.append(f"  {cls}: {count} ({pct:.2f}%)")
        report.append("")

    # Matrix summaries
    report.append("Generated Matrices:")
    for name, matrix in matrices.items():
        report.append(f"  {name}:")
        report.append(f"    Shape: {matrix.shape[0]} × {matrix.shape[1]}")
        report.append(f"    Non-zero cells: {(matrix != 0).sum().sum()}")
        report.append(
            f"    Density: {((matrix != 0).sum().sum() / matrix.size * 100):.2f}%"
        )
        report.append("")

    report.append("=" * 60)

    return "\n".join(report)


def main():
    """Main execution"""
    logger.info("=" * 60)
    logger.info("Agent 3: Pivot Data to Broker × Symbol Matrix")
    logger.info("=" * 60)
    logger.info("")

    try:
        # Step 1: Load broker float holdings
        holdings_df = load_broker_float_holdings()
        if holdings_df.empty:
            logger.error("No data found. Exiting.")
            return

        # Step 2: Filter to positions >1% float
        filtered_df = filter_significant_positions(holdings_df, min_float_pct=1.0)

        logger.info("")

        # Step 2.5: Classify positions
        filtered_df = classify_positions(filtered_df)

        logger.info("")

        # Step 3: Create pivot matrices
        matrices = create_pivot_matrices(filtered_df)

        logger.info("")

        # Step 4: Export matrices
        exported_files = export_matrices(matrices)

        logger.info("")

        # Step 5: Generate summary report
        report = generate_summary_report(filtered_df, matrices)
        print(report)

        # Save report to file
        report_file = AGENT3_OUTPUT / "pivot_matrix_report.txt"
        with open(report_file, "w") as f:
            f.write(report)
        logger.info(f"Saved report to {report_file}")

        logger.info("")
        logger.info("=" * 60)
        logger.info("Pivot Complete")
        logger.info("=" * 60)
        logger.info("")
        logger.info("Outputs created:")
        for f in exported_files:
            logger.info(f"  • {f}")
        logger.info(f"  • {report_file}")

    except Exception as e:
        logger.error(f"Error occurred: {e}")
        import traceback

        traceback.print_exc()


if __name__ == "__main__":
    main()
