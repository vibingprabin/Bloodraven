#!/usr/bin/env Rscript
# ═══════════════════════════════════════════════════════════════════════════
# AGENT DEPLOYMENT SCRIPT - THEME ENFORCEMENT
# ═══════════════════════════════════════════════════════════════════════════
# PURPOSE: Set up agent directories with theme locked in
# LOCATION: D:\Programs\ShareHubScraper\
# ═══════════════════════════════════════════════════════════════════════════

suppressPackageStartupMessages({
  library(fs)
})

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CONFIGURATION                                                              │
# └───────────────────────────────────────────────────────────────────────────┘

BASE_DIR <- "D:/Programs/ShareHubScraper"
THEME_FILE <- "broker_intel_theme.R"

AGENTS <- c("agent1", "agent2", "agent3")

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ AGENT DIRECTORY STRUCTURE                                                  │
# └───────────────────────────────────────────────────────────────────────────┘

AGENT_STRUCTURE <- list(
  agent1 = c(
    "scripts",
    "output",
    "logs"
  ),
  agent2 = c(
    "scripts",
    "output",
    "logs"
  ),
  agent3 = c(
    "scripts",
    "dashboards",
    "output",
    "logs"
  )
)

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CREATE DIRECTORIES                                                         │
# └───────────────────────────────────────────────────────────────────────────┘

create_agent_dirs <- function() {
  for(agent in AGENTS) {
    agent_path <- file.path(BASE_DIR, agent)
    
    # Create agent root
    if(!dir.exists(agent_path)) {
      dir.create(agent_path, recursive = TRUE)
      cat("✓ Created:", agent_path, "\n")
    }
    
    # Create subdirectories
    for(subdir in AGENT_STRUCTURE[[agent]]) {
      subdir_path <- file.path(agent_path, subdir)
      if(!dir.exists(subdir_path)) {
        dir.create(subdir_path, recursive = TRUE)
        cat("  ↳", subdir, "\n")
      }
    }
  }
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ DEPLOY THEME TO EACH AGENT                                                │
# └───────────────────────────────────────────────────────────────────────────┘

deploy_theme <- function() {
  theme_source <- file.path(BASE_DIR, THEME_FILE)
  
  if(!file.exists(theme_source)) {
    stop("ERROR: Theme file not found at: ", theme_source)
  }
  
  for(agent in AGENTS) {
    theme_dest <- file.path(BASE_DIR, agent, THEME_FILE)
    file.copy(theme_source, theme_dest, overwrite = TRUE)
    cat("✓ Deployed theme to:", agent, "\n")
  }
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CREATE AGENT-SPECIFIC .Rprofile (AUTO-LOAD THEME)                         │
# └───────────────────────────────────────────────────────────────────────────┘

create_rprofile <- function() {
  rprofile_content <- '# AUTO-GENERATED - DO NOT EDIT
# This file ensures the broker theme is ALWAYS loaded

.First <- function() {
  theme_path <- file.path(getwd(), "broker_intel_theme.R")
  
  if(file.exists(theme_path)) {
    source(theme_path)
    cat("\\n")
    cat("═══════════════════════════════════════════════════════\\n")
    cat("  BROKER THEME ACTIVE - All plots will use theme\\n")
    cat("═══════════════════════════════════════════════════════\\n")
    cat("\\n")
  } else {
    warning("Theme file not found! Visual consistency NOT guaranteed.")
  }
}

# Prevent accidental theme override
options(
  ggplot2.continuous.colour = "viridis",  # Backup if scale not specified
  ggplot2.continuous.fill = "viridis"
)
'
  
  for(agent in AGENTS) {
    rprofile_path <- file.path(BASE_DIR, agent, ".Rprofile")
    writeLines(rprofile_content, rprofile_path)
    cat("✓ Created .Rprofile for:", agent, "\n")
  }
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CREATE THEME ENFORCEMENT CHECKLIST                                        │
# └───────────────────────────────────────────────────────────────────────────┘

create_checklist <- function() {
  checklist <- '# THEME ENFORCEMENT CHECKLIST
# ═══════════════════════════════════════════════════════════════════════════
# Every script MUST follow these rules to maintain visual consistency
# ═══════════════════════════════════════════════════════════════════════════

## MANDATORY AT TOP OF EVERY SCRIPT:

```r
# Load theme (required in every script)
source("broker_intel_theme.R")

# Load required packages
library(ggplot2)
library(dplyr)
# ... other packages
```

## PLOTTING RULES:

### For Standard Plots:
```r
ggplot(data) +
  geom_XXX() +
  theme_broker_intel()  # ← REQUIRED
```

### For Heatmaps:
```r
ggplot(data) +
  geom_tile() +
  theme_broker_heatmap()  # ← USE THIS VARIANT
```

### For Time Series:
```r
ggplot(data) +
  geom_line() +
  theme_broker_timeseries()  # ← USE THIS VARIANT
```

### For Color Scales:
```r
# Continuous gradient (accumulation %)
+ scale_broker_gradient()

# Diverging (profit/loss)
+ scale_broker_diverging()

# Alert levels
+ scale_broker_alert()
```

## FORBIDDEN:

❌ theme_minimal()
❌ theme_bw()
❌ scale_fill_viridis()
❌ scale_fill_brewer()
❌ Any manual hex colors NOT from BROKER_COLORS

## COLOR REFERENCE:

Use ONLY these colors:
- BROKER_COLORS$high_intensity  (#2B2D42)
- BROKER_COLORS$mid_intensity   (#118AB2)
- BROKER_COLORS$low_intensity   (#A8DADC)
- BROKER_COLORS$title           (#EF476F)
- BROKER_COLORS$alert_red       (#FF6B6B)
- BROKER_COLORS$success_green   (#06D6A0)

## VERIFICATION:

Before committing any script, run:
```r
# Visual check
print(p)  # Should match brand colors

# Color extraction test
ggplot_build(p)$data[[1]]$fill  # Should only show approved hex codes
```

═══════════════════════════════════════════════════════════════════════════
IF IN DOUBT: Look at broker_intel_theme.R for examples
═══════════════════════════════════════════════════════════════════════════
'
  
  checklist_path <- file.path(BASE_DIR, "THEME_ENFORCEMENT.md")
  writeLines(checklist, checklist_path)
  cat("✓ Created theme enforcement checklist\n")
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ CREATE README FOR EACH AGENT                                              │
# └───────────────────────────────────────────────────────────────────────────┘

create_agent_readmes <- function() {
  
  # Agent 1 README
  readme_agent1 <- '# Agent 1: Data Aggregator

## Purpose
Load floorsheet CSVs, merge broker names, calculate running positions

## Key Scripts
- `01_load_floorsheets.R` - Batch load all CSVs
- `02_merge_broker_names.R` - Join brokers.csv
- `03_calculate_positions.R` - Running buy/sell balances
- `04_reset_period_calc.R` - Calculate confidence maturity dates

## Outputs
- `output/master_positions.parquet` - Main position database
- `output/maturity_dates.csv` - Broker-symbol confidence levels

## Theme Usage
ALL plots must use `theme_broker_intel()`. See THEME_ENFORCEMENT.md
'
  
  # Agent 2 README
  readme_agent2 <- '# Agent 2: Pattern Detector

## Purpose
Identify ghost selling, fake volume, and trading patterns

## Key Scripts
- `01_ghost_selling.R` - Post-maturity negative positions
- `02_fake_volume_cycles.R` - Detect buy-sell-buy loops
- `03_premarket_analysis.R` - Trades before 11:00 AM
- `04_smart_money_ranking.R` - Broker profitability scores

## Outputs
- `output/ghost_alerts.csv` - Suspicious selling
- `output/volume_manipulation.csv` - Cycling patterns
- `output/smart_money_scores.csv` - Broker rankings

## Theme Usage
ALL plots must use `theme_broker_intel()`. See THEME_ENFORCEMENT.md
'
  
  # Agent 3 README
  readme_agent3 <- '# Agent 3: Visualization Engine

## Purpose
Create dashboards, heatmaps, and interactive visualizations

## Key Scripts
- `01_accumulation_heatmap.R` - Broker × Symbol matrix
- `02_ghost_alerts_table.R` - Interactive DT table
- `03_premarket_impact.R` - Pre-11am vs daily return
- `dashboards/broker_intel_dashboard.Rmd` - Main dashboard

## Outputs
- `dashboards/*.html` - Interactive dashboards
- `output/*.png` - Static charts

## Theme Usage
STRICTLY enforced. Use:
- `theme_broker_heatmap()` for heatmaps
- `theme_broker_timeseries()` for time series
- `plotly_broker_theme()` for plotly charts

See THEME_ENFORCEMENT.md for full rules
'
  
  readmes <- list(
    agent1 = readme_agent1,
    agent2 = readme_agent2,
    agent3 = readme_agent3
  )
  
  for(agent in AGENTS) {
    readme_path <- file.path(BASE_DIR, agent, "README.md")
    writeLines(readmes[[agent]], readme_path)
    cat("✓ Created README for:", agent, "\n")
  }
}

# ┌───────────────────────────────────────────────────────────────────────────┐
# │ MAIN EXECUTION                                                             │
# └───────────────────────────────────────────────────────────────────────────┘

main <- function() {
  cat("\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("  DEPLOYING BROKER INTELLIGENCE AGENTS\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("\n")
  
  cat("[1/5] Creating agent directories...\n")
  create_agent_dirs()
  cat("\n")
  
  cat("[2/5] Deploying theme files...\n")
  deploy_theme()
  cat("\n")
  
  cat("[3/5] Creating .Rprofile auto-loaders...\n")
  create_rprofile()
  cat("\n")
  
  cat("[4/5] Creating enforcement checklist...\n")
  create_checklist()
  cat("\n")
  
  cat("[5/5] Creating agent READMEs...\n")
  create_agent_readmes()
  cat("\n")
  
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("  DEPLOYMENT COMPLETE\n")
  cat("═══════════════════════════════════════════════════════════════════\n")
  cat("\n")
  cat("Next steps:\n")
  cat("  1. Review THEME_ENFORCEMENT.md\n")
  cat("  2. Navigate to agent1/ and start coding\n")
  cat("  3. Theme will auto-load when you open R in any agent dir\n")
  cat("\n")
  cat("Theme is LOCKED. Any deviation will be visually obvious.\n")
  cat("\n")
}

# RUN
main()
