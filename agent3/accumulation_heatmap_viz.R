#!/usr/bin/env Rscript
# ═════════════════════════════════════════════════════════════════════════
# Agent 3: Accumulation Heatmap - Visualization
# Task: Generate heatmap with geom_tile() using theme_broker_heatmap()
# ═════════════════════════════════════════════════════════════════════════

library(tidyverse)
library(readr)
library(plotly)
library(htmlwidgets)

# Load theme system
source("../broker_intel_theme.R")

# Paths
AGENT3_OUTPUT <- "output"
CHARTS_DIR <- file.path(AGENT3_OUTPUT, "charts")

# ═════════════════════════════════════════════════════════════════════════
# DATA LOADING
# ═════════════════════════════════════════════════════════════════════════

load_broker_float_holdings <- function() {
  # Read broker_float_holdings.csv from agent3/output/

  holdings_file <- file.path(AGENT3_OUTPUT, "broker_float_holdings.csv")

  if (!file.exists(holdings_file)) {
    stop("broker_float_holdings.csv not found. Run accumulation_heatmap_filter.R first.")
  }

  message("Loading broker_float_holdings.csv...")
  holdings_df <- read_csv(holdings_file, show_col_types = FALSE)

  message(sprintf("Loaded %d broker-symbol position records", nrow(holdings_df)))
  return(holdings_df)
}

# ═════════════════════════════════════════════════════════════════════════
# CREATE INTERACTIVE HEATMAP
# ═════════════════════════════════════════════════════════════════════════

create_accumulation_heatmap <- function(holdings_df) {
  # Generate heatmap with geom_tile() using theme_broker_heatmap()

  message("Creating accumulation heatmap...")

  # Top 20 symbols by total broker positions to keep heatmap readable
  top_symbols <- holdings_df %>%
    group_by(symbol) %>%
    summarise(total_brokers = n(), .groups = "drop") %>%
    arrange(desc(total_brokers)) %>%
    slice_head(n = 20) %>%
    pull(symbol)

  # Top 20 brokers by total positions
  top_brokers <- holdings_df %>%
    group_by(brokerName) %>%
    summarise(total_positions = n(), .groups = "drop") %>%
    arrange(desc(total_positions)) %>%
    slice_head(n = 20) %>%
    pull(brokerName)

  # Filter to top symbols and brokers
  filtered_df <- holdings_df %>%
    filter(symbol %in% top_symbols, brokerName %in% top_brokers) %>%
    mutate(symbol = factor(symbol, levels = top_symbols),
           brokerName = factor(brokerName, levels = top_brokers))

  # Create heatmap
  p <- ggplot(filtered_df, aes(x = symbol, y = brokerName, fill = float_pct)) +
    geom_tile(color = BROKER_COLORS$border_white, linewidth = 0.5) +
    # Text labels showing float percentage (only for values > 5% to avoid clutter)
    geom_text(aes(label = ifelse(float_pct > 5, sprintf("%.1f%%", float_pct), "")),
              color = ifelse(filtered_df$float_pct > 10, BROKER_COLORS$bg, BROKER_COLORS$text),
              size = 3) +
    scale_fill_gradient(
      low = BROKER_COLORS$low_intensity,
      high = BROKER_COLORS$high_intensity,
      name = "Float %",
      limits = c(0, NA)
    ) +
    labs(
      title = "Broker Accumulation Heatmap",
      subtitle = "Percentage of float held by brokers (>1% threshold)",
      x = "",
      y = ""
    ) +
    theme_broker_heatmap() +
    coord_flip()

  message(sprintf("Created heatmap: %d brokers × %d symbols",
                 length(top_brokers), length(top_symbols)))

  return(list(plot = p, data = filtered_df,
             top_symbols = top_symbols, top_brokers = top_brokers))
}

# ═════════════════════════════════════════════════════════════════════════
# CREATE INTERACTIVE PLOTLY VERSION
# ═════════════════════════════════════════════════════════════════════════

create_interactive_heatmap <- function(heatmap_result) {
  # Create interactive plotly version with plotly_broker_theme()

  message("Creating interactive Plotly heatmap...")

  # Get the ggplot object
  gg_p <- heatmap_result$plot

  # Convert to plotly with custom hover tooltip
  p_interactive <- ggplotly(gg_p,
                            tooltip = c("brokerName", "symbol", "float_pct", "cumulativePosition"),
                            dynamicTicks = TRUE) %>%
    layout(
      hoverlabel = list(
        bgcolor = BROKER_COLORS$high_intensity,
        font = list(color = BROKER_COLORS$bg)
      ),
      margin = list(l = 150, r = 50, t = 50, b = 100)
    )

  message("Interactive Plotly heatmap created")

  return(p_interactive)
}

# ═══════════════════════════════════════════════════════════════════════════
# EXPORT FUNCTIONS
# ═════════════════════════════════════════════════════════════════════════════

export_static_heatmap <- function(heatmap_result) {
  # Save static PNG to agent3/output/charts/accumulation_heatmap.png

  message("Exporting static PNG...")

  # Create charts directory if needed
  dir.create(CHARTS_DIR, recursive = TRUE, showWarnings = FALSE)

  # Save as PNG
  png_file <- file.path(CHARTS_DIR, "accumulation_heatmap.png")

  ggsave(
    filename = png_file,
    plot = heatmap_result$plot,
    width = 14,
    height = 10,
    dpi = 300
  )

  message(sprintf("Exported static PNG to: %s", png_file))

  return(png_file)
}

export_interactive_heatmap <- function(p_interactive) {
  # Save interactive Plotly version as HTML

  message("Exporting interactive Plotly HTML...")

  html_file <- file.path(CHARTS_DIR, "accumulation_heatmap_interactive.html")

  saveWidget(p_interactive,
             file = html_file,
             selfcontained = TRUE)

  message(sprintf("Exported interactive HTML to: %s", html_file))

  return(html_file)
}

generate_html_report <- function(heatmap_result, p_interactive) {
  # Generate HTML report embedding the heatmap

  message("Generating HTML report...")

  # Calculate stats separately
  total_records <- nrow(heatmap_result$data)
  unique_brokers <- length(heatmap_result$top_brokers)
  unique_symbols <- length(heatmap_result$top_symbols)
  max_float_pct <- max(heatmap_result$data$float_pct, na.rm = TRUE)
  generated_time <- format(Sys.time(), "%Y-%m-%d %H:%M:%S")
  max_float_str <- sprintf("%.2f%%", max_float_pct)

  # Create HTML report
  report_file <- file.path(CHARTS_DIR, "accumulation_heatmap_report.html")

  # Write HTML using cat for proper control
  sink(report_file)
  cat('<!DOCTYPE html>\n')
  cat('<html lang="en">\n')
  cat('<head>\n')
  cat('    <meta charset="UTF-8">\n')
  cat('    <meta name="viewport" content="width=device-width, initial-scale=1.0">\n')
  cat('    <title>Broker Accumulation Heatmap Report</title>\n')
  cat('    <style>\n')
  cat('        body {\n')
  cat('            font-family: Arial, sans-serif;\n')
  cat('            margin: 0;\n')
  cat('            padding: 20px;\n')
  cat('            background-color: ', BROKER_COLORS$bg, ';\n')
  cat('            color: ', BROKER_COLORS$text, ';\n')
  cat('        }\n')
  cat('        .header {\n')
  cat('            background-color: ', BROKER_COLORS$title, ';\n')
  cat('            color: ', BROKER_COLORS$bg, ';\n')
  cat('            padding: 20px;\n')
  cat('            margin-bottom: 20px;\n')
  cat('            border-radius: 5px;\n')
  cat('        }\n')
  cat('        .stats {\n')
  cat('            display: flex;\n')
  cat('            gap: 20px;\n')
  cat('            margin-bottom: 20px;\n')
  cat('            flex-wrap: wrap;\n')
  cat('        }\n')
  cat('        .stat-box {\n')
  cat('            background-color: ', BROKER_COLORS$grid_light, ';\n')
  cat('            padding: 15px;\n')
  cat('            border-radius: 5px;\n')
  cat('            flex: 1;\n')
  cat('            min-width: 200px;\n')
  cat('            border-left: 4px solid ', BROKER_COLORS$title, ';\n')
  cat('        }\n')
  cat('        .stat-label {\n')
  cat('            font-size: 12px;\n')
  cat('            color: ', BROKER_COLORS$subtitle_gray, ';\n')
  cat('            margin-bottom: 5px;\n')
  cat('        }\n')
  cat('        .stat-value {\n')
  cat('            font-size: 24px;\n')
  cat('            font-weight: bold;\n')
  cat('        }\n')
  cat('        .heatmap-container {\n')
  cat('            margin-bottom: 30px;\n')
  cat('        }\n')
  cat('        .notes {\n')
  cat('            background-color: ', BROKER_COLORS$grid_light, ';\n')
  cat('            padding: 15px;\n')
  cat('            border-radius: 5px;\n')
  cat('            font-size: 14px;\n')
  cat('            color: ', BROKER_COLORS$text, ';\n')
  cat('        }\n')
  cat('    </style>\n')
  cat('</head>\n')
  cat('<body>\n')
  cat('    <div class="header">\n')
  cat('        <h1>Broker Accumulation Heatmap</h1>\n')
  cat('        <p>Percentage of float held by brokers (positions >1% of float)</p>\n')
  cat('    </div>\n')
  cat('\n')
  cat('    <div class="stats">\n')
  cat('        <div class="stat-box">\n')
  cat('            <div class="stat-label">Total Records</div>\n')
  cat('            <div class="stat-value">', total_records, '</div>\n')
  cat('        </div>\n')
  cat('        <div class="stat-box">\n')
  cat('            <div class="stat-label">Unique Brokers</div>\n')
  cat('            <div class="stat-value">', unique_brokers, '</div>\n')
  cat('        </div>\n')
  cat('        <div class="stat-box">\n')
  cat('            <div class="stat-label">Unique Symbols</div>\n')
  cat('            <div class="stat-value">', unique_symbols, '</div>\n')
  cat('        </div>\n')
  cat('        <div class="stat-box">\n')
  cat('            <div class="stat-label">Max Float %</div>\n')
  cat('            <div class="stat-value">', max_float_str, '</div>\n')
  cat('        </div>\n')
  cat('    </div>\n')
  cat('\n')
  cat('    <div class="heatmap-container">\n')
  cat('        <iframe src="accumulation_heatmap_interactive.html"\n')
  cat('                width="100%"\n')
  cat('                height="800px"\n')
  cat('                style="border: none; border-radius: 5px;">\n')
  cat('        </iframe>\n')
  cat('    </div>\n')
  cat('\n')
  cat('    <div class="notes">\n')
  cat('        <h3>Key Insights</h3>\n')
  cat('        <ul>\n')
  cat('            <li>Heatmap shows top 20 symbols by broker coverage and top 20 brokers by position count</li>\n')
  cat('            <li>Dark blue cells indicate higher percentage of float held by broker</li>\n')
  cat('            <li>Hover over cells for detailed broker, symbol, position, and float percentage information</li>\n')
  cat('            <li>Data filtered to positions exceeding 1% of floated shares</li>\n')
  cat('        </ul>\n')
  cat('    </div>\n')
  cat('\n')
  cat('    <div class="notes">\n')
  cat('        <p><strong>Generated:</strong> ', generated_time, '</p>\n')
  cat('        <p><strong>Source:</strong> agent3/output/broker_float_holdings.csv</p>\n')
  cat('    </div>\n')
  cat('</body>\n')
  cat('</html>\n')
  sink()

  message(sprintf("Exported HTML report to: %s", report_file))

  return(report_file)
}

# ═══════════════════════════════════════════════════════════════════════════
# MAIN EXECUTION
# ═════════════════════════════════════════════════════════════════════════════

main <- function() {
  message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
  message("  AGENT 3: ACCUMULATION HEATMAP - VISUALIZATION")
  message("  Task: Generate heatmap with geom_tile() using theme_broker_heatmap()")
  message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
  message("")

  tryCatch({
    # Step 1: Load broker float holdings data
    holdings_df <- load_broker_float_holdings()
    message("")

    # Step 2: Create accumulation heatmap
    heatmap_result <- create_accumulation_heatmap(holdings_df)
    message("")

    # Step 3: Create interactive Plotly version
    p_interactive <- create_interactive_heatmap(heatmap_result)
    message("")

    # Step 4: Export static PNG
    png_file <- export_static_heatmap(heatmap_result)
    message("")

    # Step 5: Export interactive Plotly HTML
    html_file <- export_interactive_heatmap(p_interactive)
    message("")

    # Step 6: Generate HTML report
    report_file <- generate_html_report(heatmap_result, p_interactive)
    message("")

    # Success message
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("  TASK COMPLETED SUCCESSFULLY")
    message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    message("")
    message("Outputs created:")
    message("  • agent3/output/charts/accumulation_heatmap.png (static)")
    message("  • agent3/output/charts/accumulation_heatmap_interactive.html (interactive)")
    message("  • agent3/output/charts/accumulation_heatmap_report.html (full report)")
    message("")

    return(list(
      heatmap_result = heatmap_result,
      p_interactive = p_interactive,
      files = list(
        png = png_file,
        html = html_file,
        report = report_file
      )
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
