#!/usr/bin/env Rscript
# ═══════════════════════════════════════════════════════════════════════════
# Agent 3: Accumulation Heatmap - Pivot Logic
# Task: Pivot data to broker × symbol matrix
# ═══════════════════════════════════════════════════════════════════════════

library(tidyverse)
library(readr)
library(arrow)  # For reading parquet files

# Paths
AGENT1_OUTPUT <- "../.ralphy-worktrees/agent-1-*/agent1/output"
AGENT3_OUTPUT <- "output"

# Load theme system
source("../broker_intel_theme.R")

# ═══════════════════════════════════════════════════════════════════════════
# DATA LOADING
# ═══════════════════════════════════════════════════════════════════════════

load_master_positions <- function() {
  # Load master_positions.parquet from agent1/output/

  # Find agent1 output directory
  agent1_dirs <- Sys.glob(AGENT1_OUTPUT)

  if (length(agent1_dirs) == 0) {
    stop("agent1/output directory not found. Run agent1 aggregation first.")
  }

  # Find master_positions.parquet
  master_file <- file.path(agent1_dirs[1], "master_positions.parquet")

  if (!file.exists(master_file)) {
    stop("master_positions.parquet not found. Run agent1 tasks to generate it first.")
  }

  message("Loading master_positions.parquet...")
  positions_df <- read_parquet(master_file)

  message(sprintf("Loaded %d position records", nrow(positions_df)))
  return(positions_df)
}

load_scrips <- function() {
  # Load Scrips.csv for float shares data

  scrips_file <- "../Scrips.csv"

  if (!file.exists(scrips_file)) {
    stop("Scrips.csv not found.")
  }

  message("Loading Scrips.csv...")
  scrips <- read_csv(scrips_file, show_col_types = FALSE)

  # Normalize column names
  names(scrips) <- trimws(names(scrips))

  # Find required columns
  symbol_col <- which(tolower(names(scrips)) == "symbol")
  float_col <- which(grepl("float", tolower(names(scrips))) & !grepl("market", tolower(names(scrips))))

  if (length(symbol_col) == 0) {
    stop("Symbol column not found in Scrips.csv")
  }
  if (length(float_col) == 0) {
    stop("Floated Shares column not found in Scrips.csv")
  }

  # Extract column names
  symbol_col_name <- names(scrips)[symbol_col]
  float_col_name <- names(scrips)[float_col]

  # Use backticks to select column with space in name, then rename
  scrips_dict <- scrips %>%
    select(symbol = all_of(symbol_col_name), float_temp = all_of(float_col_name)) %>%
    rename(floatedShares = float_temp) %>%
    mutate(floatedShares = as.numeric(floatedShares))

  message(sprintf("Loaded float data for %d symbols", nrow(scrips_dict)))
  return(scrips_dict)
}

# ═══════════════════════════════════════════════════════════════════════════
# CALCULATE FLOAT PERCENTAGES
# ═══════════════════════════════════════════════════════════════════════════

calculate_broker_float_holdings <- function(positions_df, scrips_df) {
  # Calculate float percentage for each broker-symbol position

  message("Calculating broker float holdings...")

  # Get latest positions per broker-symbol
  latest_positions <- positions_df %>%
    group_by(symbol, brokerId, brokerName) %>%
    arrange(desc(date)) %>%
    slice(1) %>%
    ungroup() %>%
    select(symbol, brokerId, brokerName, cumulativePosition) %>%
    mutate(symbol = as.character(symbol))

  # Filter to positive positions
  positive_positions <- latest_positions %>%
    filter(cumulativePosition > 0)

  message(sprintf("Found %d positive position records", nrow(positive_positions)))

  # Join with scrips to get float shares
  broker_holdings <- positive_positions %>%
    left_join(scrips_df %>% mutate(symbol = as.character(symbol)), by = "symbol") %>%
    filter(!is.na(floatedShares) & floatedShares > 0) %>%
    mutate(float_pct = round((cumulativePosition / floatedShares) * 100, 4))

  message(sprintf("Calculated float percentages for %d positions", nrow(broker_holdings)))

  return(broker_holdings)
}

# ═══════════════════════════════════════════════════════════════════════════
# FILTERING LOGIC: Brokers with positions >1% float
# ═══════════════════════════════════════════════════════════════════════════

filter_brokers_above_1pct_float <- function(broker_holdings) {
  # Filter broker holdings to only include positions > 1% of float

  message("Filtering to brokers with positions > 1% float...")

  # Filter to > 1% float
  filtered_data <- broker_holdings %>%
    filter(float_pct > 1) %>%
    arrange(desc(float_pct))

  message(sprintf("After filtering > 1%% float: %d broker-symbol pairs", nrow(filtered_data)))

  # Add metadata about filtering
  filter_summary <- tibble(
    filter_criteria = "float_pct > 1%",
    total_positive_positions = nrow(broker_holdings),
    filtered_positions = nrow(filtered_data),
    filter_retention_rate = round(nrow(filtered_data) / nrow(broker_holdings) * 100, 2),
    unique_brokers_filtered = filtered_data %>% pull(brokerId) %>% unique() %>% length(),
    unique_symbols_filtered = filtered_data %>% pull(symbol) %>% unique() %>% length()
  )

  # Print summary
  message(paste(rep("─", 50), collapse = ""))
  message("FILTER SUMMARY")
  message(paste(rep("─", 50), collapse = ""))
  message(sprintf("Total positive positions: %d", filter_summary$total_positive_positions))
  message(sprintf("Filtered (>1%% float): %d", filter_summary$filtered_positions))
  message(sprintf("Retention rate: %.2f%%", filter_summary$filter_retention_rate))
  message(sprintf("Unique brokers: %d", filter_summary$unique_brokers_filtered))
  message(sprintf("Unique symbols: %d", filter_summary$unique_symbols_filtered))
  message(paste(rep("─", 50), collapse = ""))

  return(list(
    filtered_data = filtered_data,
    filter_summary = filter_summary
  ))
}

# ═══════════════════════════════════════════════════════════════════════════
# DATA TRANSFORMATION: Pivot to broker × symbol matrix
# ═══════════════════════════════════════════════════════════════════════════

pivot_to_broker_symbol_matrix <- function(filtered_data) {
  # Pivot filtered data to broker × symbol wide matrix
  # Rows = brokers, Columns = symbols, Values = float_pct

  message("Pivoting data to broker × symbol wide matrix...")

  # Create wide matrix: rows = brokers, columns = symbols, values = float_pct
  broker_symbol_wide <- filtered_data %>%
    select(brokerName, symbol, float_pct) %>%
    pivot_wider(
      names_from = symbol,
      values_from = float_pct,
      values_fill = 0
    )

  message(sprintf("Created broker × symbol matrix: %d brokers × %d symbols",
                  nrow(broker_symbol_wide), ncol(broker_symbol_wide) - 1))

  return(broker_symbol_wide)
}

pivot_to_heatmap_matrix <- function(filtered_data) {
  # Pivot filtered data to broker × symbol matrix for heatmap visualization
  # Returns data in long format suitable for ggplot heatmap

  message("Preparing heatmap data in long format...")

  # Create heatmap-ready data in long format
  heatmap_data <- filtered_data %>%
    select(symbol, brokerName, float_pct, cumulativePosition) %>%
    rename(
      broker = brokerName,
      position_pct = float_pct,
      shares = cumulativePosition
    )

  # Add quartile classification for color scaling
  heatmap_data <- heatmap_data %>%
    group_by(symbol) %>%
    mutate(
      position_quartile = ntile(position_pct, 4),
      quartile_label = case_when(
        position_quartile == 4 ~ "Q4 (Top 25%)",
        position_quartile == 3 ~ "Q3",
        position_quartile == 2 ~ "Q2",
        position_quartile == 1 ~ "Q1 (Bottom 25%)",
        TRUE ~ NA_character_
      )
    ) %>%
    ungroup()

  message(sprintf("Created heatmap long format: %d broker-symbol cells", nrow(heatmap_data)))

  return(heatmap_data)
}

# ═══════════════════════════════════════════════════════════════════════════
# EXPORT FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════

export_filtered_data <- function(filtered_data, filter_summary) {
  # Export filtered data and summary statistics

  # Create output directory if needed
  dir.create(AGENT3_OUTPUT, recursive = TRUE, showWarnings = FALSE)

  # Export filtered holdings (equivalent to broker_float_holdings.csv)
  filtered_file <- file.path(AGENT3_OUTPUT, "broker_float_holdings.csv")
  filtered_data %>%
    write_csv(filtered_file)
  message(sprintf("Exported broker_float_holdings.csv to: %s", filtered_file))

  # Export filter summary
  summary_file <- file.path(AGENT3_OUTPUT, "filter_summary_1pct.csv")
  filter_summary %>%
    write_csv(summary_file)
  message(sprintf("Exported filter summary to: %s", summary_file))

  # Export broker-level summary
  broker_summary <- filtered_data %>%
    group_by(brokerId, brokerName) %>%
    summarise(
      total_positions = n(),
      total_shares = sum(cumulativePosition),
      avg_float_pct = mean(float_pct),
      max_float_pct = max(float_pct),
      .groups = "drop"
    ) %>%
    arrange(desc(total_positions))

  broker_summary_file <- file.path(AGENT3_OUTPUT, "broker_summary_filtered_1pct.csv")
  broker_summary %>%
    write_csv(broker_summary_file)
  message(sprintf("Exported broker summary to: %s", broker_summary_file))

  # Export symbol-level summary
  symbol_summary <- filtered_data %>%
    group_by(symbol) %>%
    summarise(
      total_brokers = n(),
      total_shares = sum(cumulativePosition),
      avg_float_pct = mean(float_pct),
      max_float_pct = max(float_pct),
      top_broker = brokerName[which.max(float_pct)],
      .groups = "drop"
    ) %>%
    arrange(desc(total_brokers))

  symbol_summary_file <- file.path(AGENT3_OUTPUT, "symbol_summary_filtered_1pct.csv")
  symbol_summary %>%
    write_csv(symbol_summary_file)
  message(sprintf("Exported symbol summary to: %s", symbol_summary_file))

  return(list(
    broker_summary = broker_summary,
    symbol_summary = symbol_summary
  ))
}

export_broker_symbol_matrix <- function(broker_symbol_wide) {
  # Export broker × symbol wide matrix

  # Create charts directory
  charts_dir <- file.path(AGENT3_OUTPUT, "charts")
  dir.create(charts_dir, recursive = TRUE, showWarnings = FALSE)

  # Export wide matrix
  matrix_file <- file.path(charts_dir, "broker_symbol_matrix.csv")
  broker_symbol_wide %>%
    write_csv(matrix_file)
  message(sprintf("Exported broker × symbol wide matrix to: %s", matrix_file))

  return(matrix_file)
}

export_heatmap_matrix <- function(heatmap_data) {
  # Export heatmap data for visualization

  # Create charts directory
  charts_dir <- file.path(AGENT3_OUTPUT, "charts")
  dir.create(charts_dir, recursive = TRUE, showWarnings = FALSE)

  # Export heatmap data
  heatmap_file <- file.path(charts_dir, "accumulation_heatmap_data.csv")
  heatmap_data %>%
    write_csv(heatmap_file)
  message(sprintf("Exported heatmap data to: %s", heatmap_file))

  return(heatmap_file)
}

# ═══════════════════════════════════════════════════════════════════════════
# MAIN EXECUTION
# ═══════════════════════════════════════════════════════════════════════════

main <- function() {
  message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
  message("  AGENT 3: ACCUMULATION HEATMAP - PIVOT LOGIC")
  message("  Task: Pivot data to broker × symbol matrix")
  message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
  message("")

  tryCatch({
    # Step 1: Load data
    positions_df <- load_master_positions()
    message("")

    scrips_df <- load_scrips()
    message("")

    # Step 2: Calculate float percentages
    broker_holdings <- calculate_broker_float_holdings(positions_df, scrips_df)
    message("")

    # Step 3: Filter to > 1% float
    filter_result <- filter_brokers_above_1pct_float(broker_holdings)
    filtered_data <- filter_result$filtered_data
    filter_summary <- filter_result$filter_summary
    message("")

    # Step 4: Pivot to broker × symbol wide matrix
    broker_symbol_wide <- pivot_to_broker_symbol_matrix(filtered_data)
    message("")

    # Step 5: Create heatmap long format
    heatmap_data <- pivot_to_heatmap_matrix(filtered_data)
    message("")

    # Step 6: Export filtered data
    summaries <- export_filtered_data(filtered_data, filter_summary)
    message("")

    # Step 7: Export broker × symbol matrix
    export_broker_symbol_matrix(broker_symbol_wide)
    message("")

    # Step 8: Export heatmap matrix
    export_heatmap_matrix(heatmap_data)
    message("")

    # Success message
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("  TASK COMPLETED SUCCESSFULLY")
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("")
    message("Outputs created:")
    message("  • agent3/output/broker_float_holdings.csv")
    message("  • agent3/output/filter_summary_1pct.csv")
    message("  • agent3/output/broker_summary_filtered_1pct.csv")
    message("  • agent3/output/symbol_summary_filtered_1pct.csv")
    message("  • agent3/output/charts/broker_symbol_matrix.csv (wide matrix)")
    message("  • agent3/output/charts/accumulation_heatmap_data.csv (long format)")
    message("")

    return(list(
      broker_holdings = broker_holdings,
      filtered_data = filtered_data,
      broker_symbol_wide = broker_symbol_wide,
      heatmap_data = heatmap_data,
      summaries = summaries
    ))

  }, error = function(e) {
    message("")
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("  ERROR OCCURRED")
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("")
    message(sprintf("Error message: %s", e$message))
    message("")
    stop(e)
  })
}

# Execute main function
if (!interactive()) {
  result <- main()
}
