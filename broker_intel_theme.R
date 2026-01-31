#!/usr/bin/env Rscript
# ═══════════════════════════════════════════════════════════════════════════
# BROKER INTELLIGENCE THEME SYSTEM v1.0
# ═══════════════════════════════════════════════════════════════════════════
# MISSION: Ensure ALL agents use IDENTICAL visual styling
# ENFORCEMENT: This file is the SINGLE SOURCE OF TRUTH for all aesthetics
# ═══════════════════════════════════════════════════════════════════════════

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ COLOR PALETTE - EXTRACTED FROM USER'S THEME                               │
# └───────────────────────────────────────────────────────────────────────────┘

BROKER_COLORS <- list(
  # Core Intensity Gradient (Dark → Light)
  high_intensity = "#2B2D42",  # Dark Navy (High values, danger, accumulation)
  mid_intensity  = "#118AB2",  # Rich Blue (Medium values)
  low_intensity  = "#A8DADC",  # Pale Blue (Low values, safe zones)
  
  # Accent Colors
  title          = "#EF476F",  # Pink (Chart titles, alerts)
  bg             = "#FFFFFF",  # White (Background)
  text           = "#2B2D42",  # Dark Navy (Text, labels)
  
  # Extended Palette for Broker Intelligence
  alert_red      = "#FF6B6B",  # Ghost selling alerts
  warning_orange = "#FFA500",  # Medium risk warnings
  success_green  = "#06D6A0",  # Profitable trades, good signals
  neutral_gray   = "#95A5A6",  # Neutral/uncertain states
  
  # Subtle UI Elements
  grid_light     = "#F0F0F0",  # Major gridlines
  subtitle_gray  = "#666666",  # Subtitles
  caption_gray   = "#AAAAAA",  # Captions
  border_white   = "#FFFFFF"   # Clean separators
)


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CORE THEME FUNCTION - BASE FOR ALL VISUALIZATIONS                         │
# └───────────────────────────────────────────────────────────────────────────┘

theme_broker_intel <- function(base_size = 13, 
                               legend_position = "right",
                               grid_x = TRUE,
                               grid_y = TRUE) {
  
  ggplot2::theme_minimal(base_size = base_size) %+replace%
    ggplot2::theme(
      # ═══ BACKGROUNDS ═══
      plot.background   = ggplot2::element_rect(fill = BROKER_COLORS$bg, color = NA),
      panel.background  = ggplot2::element_rect(fill = BROKER_COLORS$bg, color = NA),
      
      # ═══ TITLES (Pink, Bold) ═══
      plot.title        = ggplot2::element_text(
        color   = BROKER_COLORS$title,
        face    = "bold",
        size    = base_size + 3,
        hjust   = 0,
        margin  = ggplot2::margin(b = 8)
      ),
      
      plot.subtitle     = ggplot2::element_text(
        color   = BROKER_COLORS$subtitle_gray,
        size    = base_size - 3,
        margin  = ggplot2::margin(b = 15)
      ),
      
      plot.caption      = ggplot2::element_text(
        color   = BROKER_COLORS$caption_gray,
        size    = base_size - 5,
        hjust   = 1
      ),
      
      # ═══ AXES ═══
      axis.text         = ggplot2::element_text(
        color   = BROKER_COLORS$text,
        size    = base_size - 3
      ),
      
      axis.title        = ggplot2::element_text(
        color   = BROKER_COLORS$text,
        face    = "bold",
        size    = base_size - 3
      ),
      
      axis.ticks        = ggplot2::element_line(color = BROKER_COLORS$grid_light),
      
      # ═══ GRID ═══
      panel.grid.major.x = if(grid_x) {
        ggplot2::element_line(color = BROKER_COLORS$grid_light, linewidth = 0.5)
      } else {
        ggplot2::element_blank()
      },
      
      panel.grid.major.y = if(grid_y) {
        ggplot2::element_line(color = BROKER_COLORS$grid_light, linewidth = 0.5)
      } else {
        ggplot2::element_blank()
      },
      
      panel.grid.minor  = ggplot2::element_blank(),
      
      # ═══ LEGEND ═══
      legend.position   = legend_position,
      legend.background = ggplot2::element_rect(fill = BROKER_COLORS$bg, color = NA),
      legend.text       = ggplot2::element_text(
        size  = base_size - 4,
        color = BROKER_COLORS$text
      ),
      legend.title      = ggplot2::element_blank(),
      legend.key        = ggplot2::element_rect(fill = BROKER_COLORS$bg, color = NA),
      
      # ═══ FACETS ═══
      strip.background  = ggplot2::element_rect(
        fill  = BROKER_COLORS$low_intensity,
        color = NA
      ),
      strip.text        = ggplot2::element_text(
        color = BROKER_COLORS$text,
        face  = "bold",
        size  = base_size - 2
      ),
      
      # ═══ MARGINS ═══
      plot.margin       = ggplot2::margin(10, 10, 10, 10)
    )
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ SPECIALIZED THEME VARIANTS                                                │
# └───────────────────────────────────────────────────────────────────────────┘

# For Heatmaps (no axes, clean)
theme_broker_heatmap <- function() {
  theme_broker_intel(legend_position = "right", grid_x = FALSE, grid_y = FALSE) +
    ggplot2::theme(
      axis.title = ggplot2::element_blank(),
      axis.text.x = ggplot2::element_text(angle = 45, hjust = 1),
      panel.grid = ggplot2::element_blank()
    )
}

# For Time Series (emphasized x-axis)
theme_broker_timeseries <- function() {
  theme_broker_intel(grid_x = FALSE, grid_y = TRUE) +
    ggplot2::theme(
      axis.text.x = ggplot2::element_text(angle = 45, hjust = 1)
    )
}

# For Donuts/Polar Charts (minimal everything)
theme_broker_donut <- function() {
  theme_broker_intel() +
    ggplot2::theme(
      axis.title = ggplot2::element_blank(),
      axis.text  = ggplot2::element_blank(),
      axis.ticks = ggplot2::element_blank(),
      panel.grid = ggplot2::element_blank()
    )
}

# For Tables/Data Displays
theme_broker_table <- function() {
  list(
    bg_color = BROKER_COLORS$bg,
    header_bg = BROKER_COLORS$high_intensity,
    header_text = BROKER_COLORS$bg,
    row_odd = BROKER_COLORS$bg,
    row_even = BROKER_COLORS$grid_light,
    text_color = BROKER_COLORS$text,
    accent_color = BROKER_COLORS$title
  )
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ COLOR SCALE GENERATORS                                                     │
# └───────────────────────────────────────────────────────────────────────────┘

# Intensity Gradient (for continuous variables like accumulation %)
scale_broker_gradient <- function(reverse = FALSE, ...) {
  if(reverse) {
    ggplot2::scale_fill_gradient(
      low = BROKER_COLORS$low_intensity,
      high = BROKER_COLORS$high_intensity,
      ...
    )
  } else {
    ggplot2::scale_fill_gradient(
      low = BROKER_COLORS$high_intensity,
      high = BROKER_COLORS$low_intensity,
      ...
    )
  }
}

# Multi-level gradient (for 3+ categories)
scale_broker_gradient_n <- function(n = 5, reverse = FALSE, ...) {
  colors <- grDevices::colorRampPalette(
    c(BROKER_COLORS$high_intensity, 
      BROKER_COLORS$mid_intensity, 
      BROKER_COLORS$low_intensity)
  )(n)
  
  if(reverse) colors <- rev(colors)
  
  ggplot2::scale_fill_manual(values = colors, ...)
}

# Diverging scale (for profit/loss, buy/sell)
scale_broker_diverging <- function(...) {
  ggplot2::scale_fill_gradient2(
    low = BROKER_COLORS$alert_red,
    mid = BROKER_COLORS$neutral_gray,
    high = BROKER_COLORS$success_green,
    midpoint = 0,
    ...
  )
}

# Alert-based colors (for risk levels)
scale_broker_alert <- function(...) {
  ggplot2::scale_fill_manual(
    values = c(
      "High" = BROKER_COLORS$alert_red,
      "Medium" = BROKER_COLORS$warning_orange,
      "Low" = BROKER_COLORS$success_green,
      "Neutral" = BROKER_COLORS$neutral_gray
    ),
    ...
  )
}

# Status-based colors (for confidence levels)
scale_broker_status <- function(...) {
  ggplot2::scale_fill_manual(
    values = c(
      "COLD" = BROKER_COLORS$alert_red,
      "WARMING" = BROKER_COLORS$warning_orange,
      "HOT" = BROKER_COLORS$success_green,
      "VERIFIED" = BROKER_COLORS$mid_intensity
    ),
    ...
  )
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ PLOTLY CONVERSION (For Interactive Charts)                                │
# └───────────────────────────────────────────────────────────────────────────┘

plotly_broker_theme <- function() {
  list(
    # Layout
    paper_bgcolor = BROKER_COLORS$bg,
    plot_bgcolor = BROKER_COLORS$bg,
    
    # Font
    font = list(
      family = "Arial, sans-serif",
      color = BROKER_COLORS$text
    ),
    
    # Title
    title = list(
      font = list(
        color = BROKER_COLORS$title,
        size = 16
      )
    ),
    
    # Axes
    xaxis = list(
      gridcolor = BROKER_COLORS$grid_light,
      zerolinecolor = BROKER_COLORS$grid_light
    ),
    yaxis = list(
      gridcolor = BROKER_COLORS$grid_light,
      zerolinecolor = BROKER_COLORS$grid_light
    ),
    
    # Hover
    hoverlabel = list(
      bgcolor = BROKER_COLORS$high_intensity,
      font = list(color = BROKER_COLORS$bg)
    )
  )
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ DT TABLE STYLING (For Interactive Data Tables)                            │
# └───────────────────────────────────────────────────────────────────────────┘

dt_broker_theme <- function() {
  DT::datatable(
    ...,
    options = list(
      pageLength = 25,
      dom = 'Bfrtip',
      buttons = c('copy', 'csv', 'excel')
    ),
    style = 'bootstrap4',
    class = 'table-striped table-hover',
    rownames = FALSE
  ) %>%
    DT::formatStyle(
      columns = colnames(.),
      backgroundColor = BROKER_COLORS$bg,
      color = BROKER_COLORS$text
    ) %>%
    DT::formatStyle(
      0,  # Row names column
      target = 'row',
      backgroundColor = DT::styleEqual(
        c(0, 1),
        c(BROKER_COLORS$bg, BROKER_COLORS$grid_light)
      )
    )
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ HELPER FUNCTIONS                                                           │
# └───────────────────────────────────────────────────────────────────────────┘

# Get color by name
get_broker_color <- function(name) {
  BROKER_COLORS[[name]]
}

# Display all colors (for reference)
show_broker_palette <- function() {
  n <- length(BROKER_COLORS)
  par(mar = c(0, 0, 2, 0))
  plot(1:n, rep(1, n), 
       pch = 15, 
       cex = 8, 
       col = unlist(BROKER_COLORS),
       axes = FALSE,
       main = "Broker Intelligence Color Palette",
       xlab = "", ylab = "")
  text(1:n, rep(0.5, n), 
       names(BROKER_COLORS), 
       srt = 45, 
       adj = 1,
       cex = 0.7)
  text(1:n, rep(1.5, n), 
       unlist(BROKER_COLORS), 
       cex = 0.6,
       col = "#000000")
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ THEME ENFORCEMENT WRAPPER                                                  │
# └───────────────────────────────────────────────────────────────────────────┘

# This function FORCES the theme on any ggplot object
enforce_broker_theme <- function(plot_object, 
                                theme_variant = "default") {
  
  theme_func <- switch(
    theme_variant,
    "default" = theme_broker_intel,
    "heatmap" = theme_broker_heatmap,
    "timeseries" = theme_broker_timeseries,
    "donut" = theme_broker_donut,
    theme_broker_intel  # Default fallback
  )
  
  plot_object + theme_func()
}


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ AUTO-APPLY ON LOAD (Optional - Uncomment to force globally)               │
# └───────────────────────────────────────────────────────────────────────────┘

# Uncomment below to make theme_broker_intel() the DEFAULT theme for all plots
# ggplot2::theme_set(theme_broker_intel())


# ┌───────────────────────────────────────────────────────────────────────────┐
# │ EXPORT MESSAGE                                                             │
# └───────────────────────────────────────────────────────────────────────────┘

message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
message("  BROKER INTELLIGENCE THEME SYSTEM v1.0 - LOADED")
message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
message("")
message("Available Functions:")
message("  • theme_broker_intel()       - Main theme")
message("  • theme_broker_heatmap()     - For heatmaps")
message("  • theme_broker_timeseries()  - For time series")
message("  • theme_broker_donut()       - For polar charts")
message("  • scale_broker_gradient()    - Intensity colors")
message("  • scale_broker_diverging()   - Profit/loss colors")
message("  • scale_broker_alert()       - Risk level colors")
message("  • plotly_broker_theme()      - Plotly styling")
message("")
message("Color Palette:")
message("  High Intensity: ", BROKER_COLORS$high_intensity)
message("  Mid Intensity:  ", BROKER_COLORS$mid_intensity)
message("  Low Intensity:  ", BROKER_COLORS$low_intensity)
message("  Title Pink:     ", BROKER_COLORS$title)
message("  Alert Red:      ", BROKER_COLORS$alert_red)
message("  Success Green:  ", BROKER_COLORS$success_green)
message("")
message("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
