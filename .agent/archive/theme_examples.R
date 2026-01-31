#!/usr/bin/env Rscript
# ═══════════════════════════════════════════════════════════════════════════
# BROKER INTELLIGENCE THEME - USAGE EXAMPLES
# ═══════════════════════════════════════════════════════════════════════════
# This file demonstrates CORRECT theme usage for all chart types
# ═══════════════════════════════════════════════════════════════════════════

source("broker_intel_theme.R")

suppressPackageStartupMessages({
  library(ggplot2)
  library(dplyr)
  library(tidyr)
})

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXAMPLE 1: ACCUMULATION HEATMAP                                           │
# └───────────────────────────────────────────────────────────────────────────┘

example_accumulation_heatmap <- function() {
  # Simulate broker accumulation data
  set.seed(42)
  data <- expand.grid(
    broker = paste0("Broker ", 1:15),
    symbol = c("NICA", "ADBL", "AHL", "ACLBSL", "AHPC")
  ) %>%
    mutate(
      accumulation_pct = runif(n(), -5, 15)  # -5% to +15% of float
    )
  
  # Create heatmap
  p <- ggplot(data, aes(x = symbol, y = broker, fill = accumulation_pct)) +
    geom_tile(color = BROKER_COLORS$border_white, linewidth = 1) +
    geom_text(
      aes(label = sprintf("%.1f%%", accumulation_pct)),
      color = ifelse(abs(data$accumulation_pct) > 7, 
                     BROKER_COLORS$bg,      # White text on dark tiles
                     BROKER_COLORS$text),   # Dark text on light tiles
      size = 3,
      fontface = "bold"
    ) +
    scale_fill_gradient2(
      low = BROKER_COLORS$alert_red,       # Negative (selling)
      mid = BROKER_COLORS$bg,              # Neutral
      high = BROKER_COLORS$success_green,  # Positive (accumulating)
      midpoint = 0,
      name = "% Float"
    ) +
    labs(
      title = "🔥 Broker Accumulation Heatmap (Last 30 Days)",
      subtitle = "Positive values = accumulating | Negative = distributing",
      x = "Stock Symbol",
      y = "Broker ID"
    ) +
    theme_broker_heatmap()
  
  return(p)
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXAMPLE 2: GHOST SELLING TIMELINE                                         │
# └───────────────────────────────────────────────────────────────────────────┘

example_ghost_selling_timeline <- function() {
  # Simulate ghost selling events
  set.seed(123)
  data <- tibble(
    date = seq.Date(as.Date("2024-01-01"), as.Date("2024-02-01"), by = "day")
  ) %>%
    mutate(
      ghost_sells = rpois(n(), lambda = 2),
      maturity_status = case_when(
        date < as.Date("2024-01-15") ~ "COLD",
        date < as.Date("2024-01-25") ~ "WARMING",
        TRUE ~ "HOT"
      )
    )
  
  p <- ggplot(data, aes(x = date, y = ghost_sells)) +
    # Background shading by maturity period
    geom_rect(
      data = data %>% filter(maturity_status == "COLD"),
      aes(xmin = min(date), xmax = max(date), 
          ymin = -Inf, ymax = Inf),
      fill = BROKER_COLORS$alert_red,
      alpha = 0.1,
      inherit.aes = FALSE
    ) +
    geom_rect(
      data = data %>% filter(maturity_status == "WARMING"),
      aes(xmin = min(date), xmax = max(date), 
          ymin = -Inf, ymax = Inf),
      fill = BROKER_COLORS$warning_orange,
      alpha = 0.1,
      inherit.aes = FALSE
    ) +
    geom_rect(
      data = data %>% filter(maturity_status == "HOT"),
      aes(xmin = min(date), xmax = max(date), 
          ymin = -Inf, ymax = Inf),
      fill = BROKER_COLORS$success_green,
      alpha = 0.1,
      inherit.aes = FALSE
    ) +
    # Actual line chart
    geom_line(
      color = BROKER_COLORS$high_intensity,
      linewidth = 1.2
    ) +
    geom_point(
      aes(color = maturity_status),
      size = 3
    ) +
    scale_color_manual(
      values = c(
        "COLD" = BROKER_COLORS$alert_red,
        "WARMING" = BROKER_COLORS$warning_orange,
        "HOT" = BROKER_COLORS$success_green
      ),
      name = "Confidence"
    ) +
    labs(
      title = "👻 Ghost Selling Detection Timeline",
      subtitle = "Only HOT period alerts are actionable (post-maturity)",
      x = "Date",
      y = "Ghost Sell Count",
      caption = "Shaded areas: Red = COLD (ignore) | Orange = WARMING | Green = HOT (trust)"
    ) +
    theme_broker_timeseries()
  
  return(p)
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXAMPLE 3: TOP ACCUMULATOR BAR CHART                                      │
# └───────────────────────────────────────────────────────────────────────────┘

example_top_accumulators <- function() {
  # Simulate top brokers
  set.seed(99)
  data <- tibble(
    broker = paste0("Broker ", sample(1:100, 10)),
    net_position = runif(10, 50000, 500000)
  ) %>%
    arrange(desc(net_position)) %>%
    mutate(
      broker = factor(broker, levels = broker)  # Maintain sort order
    )
  
  p <- ggplot(data, aes(x = broker, y = net_position, fill = net_position)) +
    geom_col(width = 0.7) +
    geom_text(
      aes(label = scales::comma(net_position)),
      vjust = -0.5,
      color = BROKER_COLORS$text,
      size = 3.5,
      fontface = "bold"
    ) +
    scale_fill_gradient(
      low = BROKER_COLORS$low_intensity,
      high = BROKER_COLORS$high_intensity,
      labels = scales::comma
    ) +
    labs(
      title = "🏆 Top 10 Accumulators (NICA)",
      subtitle = "Net position in shares (last 30 days)",
      x = NULL,
      y = "Net Shares Accumulated"
    ) +
    scale_y_continuous(labels = scales::comma) +
    theme_broker_intel(grid_x = FALSE, legend_position = "none") +
    theme(
      axis.text.x = element_text(angle = 45, hjust = 1)
    )
  
  return(p)
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXAMPLE 4: BROKER CONFIDENCE DONUT                                        │
# └───────────────────────────────────────────────────────────────────────────┘

example_confidence_donut <- function() {
  # Simulate confidence distribution
  data <- tibble(
    status = c("VERIFIED", "HOT", "WARMING", "COLD"),
    count = c(45, 120, 85, 30)
  ) %>%
    mutate(
      fraction = count / sum(count),
      status = factor(status, levels = c("VERIFIED", "HOT", "WARMING", "COLD"))
    ) %>%
    arrange(desc(fraction)) %>%
    mutate(
      ymax = cumsum(fraction),
      ymin = c(0, head(ymax, -1)),
      label_pos = (ymax + ymin) / 2,
      label_text = paste0(round(fraction * 100, 1), "%")
    )
  
  # Color mapping
  colors_map <- c(
    "VERIFIED" = BROKER_COLORS$mid_intensity,
    "HOT" = BROKER_COLORS$success_green,
    "WARMING" = BROKER_COLORS$warning_orange,
    "COLD" = BROKER_COLORS$alert_red
  )
  
  p <- ggplot(data, aes(ymax = ymax, ymin = ymin, xmax = 4, xmin = 2.5, fill = status)) +
    geom_rect(color = BROKER_COLORS$border_white, linewidth = 1.2) +
    coord_polar(theta = "y") +
    scale_fill_manual(values = colors_map) +
    geom_text(
      aes(x = 3.25, y = label_pos, label = label_text),
      color = "white",
      fontface = "bold",
      size = 5
    ) +
    xlim(c(0, 4.5)) +
    labs(
      title = "🎯 Broker-Symbol Confidence Distribution",
      subtitle = "Only VERIFIED and HOT pairs are trade-worthy",
      caption = "Total: 280 broker-symbol pairs tracked"
    ) +
    theme_broker_donut()
  
  return(p)
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXAMPLE 5: PREMARKET IMPACT SCATTER                                       │
# └───────────────────────────────────────────────────────────────────────────┘

example_premarket_impact <- function() {
  # Simulate premarket vs daily return data
  set.seed(777)
  data <- tibble(
    date = seq.Date(as.Date("2024-01-01"), as.Date("2024-01-31"), by = "day"),
    premarket_net = rnorm(31, mean = 0, sd = 50000),
    daily_return = rnorm(31, mean = 0, sd = 2) + premarket_net / 100000  # Correlation
  ) %>%
    mutate(
      impact = case_when(
        premarket_net > 25000 ~ "Strong Buy Pressure",
        premarket_net < -25000 ~ "Strong Sell Pressure",
        TRUE ~ "Neutral"
      )
    )
  
  p <- ggplot(data, aes(x = premarket_net, y = daily_return, color = impact)) +
    geom_hline(
      yintercept = 0,
      color = BROKER_COLORS$grid_light,
      linewidth = 1,
      linetype = "dashed"
    ) +
    geom_vline(
      xintercept = 0,
      color = BROKER_COLORS$grid_light,
      linewidth = 1,
      linetype = "dashed"
    ) +
    geom_point(size = 4, alpha = 0.7) +
    geom_smooth(
      method = "lm",
      se = TRUE,
      color = BROKER_COLORS$high_intensity,
      fill = BROKER_COLORS$low_intensity,
      alpha = 0.2
    ) +
    scale_color_manual(
      values = c(
        "Strong Buy Pressure" = BROKER_COLORS$success_green,
        "Neutral" = BROKER_COLORS$neutral_gray,
        "Strong Sell Pressure" = BROKER_COLORS$alert_red
      )
    ) +
    labs(
      title = "⏰ Pre-Market Activity vs Daily Returns",
      subtitle = "Trades before 11:00 AM correlation with EOD performance",
      x = "Pre-Market Net Position (shares)",
      y = "Daily Return (%)",
      color = "Pre-Market Signal"
    ) +
    scale_x_continuous(labels = scales::comma) +
    theme_broker_intel()
  
  return(p)
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ GENERATE ALL EXAMPLES                                                      │
# └───────────────────────────────────────────────────────────────────────────┘

generate_examples <- function(output_dir = "theme_examples") {
  
  if(!dir.exists(output_dir)) {
    dir.create(output_dir, recursive = TRUE)
  }
  
  cat("\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("  GENERATING THEME EXAMPLES\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("\n")
  
  # 1. Accumulation Heatmap
  cat("[1/6] Creating accumulation heatmap...\n")
  p1 <- example_accumulation_heatmap()
  ggsave(
    file.path(output_dir, "01_accumulation_heatmap.png"),
    p1,
    width = 10,
    height = 8,
    dpi = 300
  )
  
  # 2. Ghost Selling Timeline
  cat("[2/6] Creating ghost selling timeline...\n")
  p2 <- example_ghost_selling_timeline()
  ggsave(
    file.path(output_dir, "02_ghost_selling_timeline.png"),
    p2,
    width = 12,
    height = 6,
    dpi = 300
  )
  
  # 3. Top Accumulators
  cat("[3/6] Creating top accumulators chart...\n")
  p3 <- example_top_accumulators()
  ggsave(
    file.path(output_dir, "03_top_accumulators.png"),
    p3,
    width = 10,
    height = 6,
    dpi = 300
  )
  
  # 4. Confidence Donut
  cat("[4/6] Creating confidence donut...\n")
  p4 <- example_confidence_donut()
  ggsave(
    file.path(output_dir, "04_confidence_donut.png"),
    p4,
    width = 8,
    height = 6,
    dpi = 300
  )
  
  # 5. Premarket Impact
  cat("[5/6] Creating premarket impact scatter...\n")
  p5 <- example_premarket_impact()
  ggsave(
    file.path(output_dir, "05_premarket_impact.png"),
    p5,
    width = 10,
    height = 7,
    dpi = 300
  )
  
  # 6. Color Palette Reference
  cat("[6/6] Creating color palette reference...\n")
  png(file.path(output_dir, "00_color_palette.png"), width = 1200, height = 600, res = 150)
  show_broker_palette()
  dev.off()
  
  cat("\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("  COMPLETE - Examples saved to:", output_dir, "\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("\n")
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ RUN EXAMPLES                                                               │
# └───────────────────────────────────────────────────────────────────────────┘

# Uncomment to generate examples:
# generate_examples()
