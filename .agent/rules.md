# Global Agent Rules

## 1. Strictly Imperative Tone (GLM-4.7)
- For `opencode/glm-4.7-free`: Treat all instructions as **MANDATORY DIRECTIVES**.
- Use "YOU SHOULD" and "YOU MUST" as binding commands.

## 2. Visual Theme Enforcement
- **Source**: `broker_intel_theme.R` is auto-loaded via `.Rprofile`. 
- **Command**: Use `theme_broker_intel()` for all ggplot2 visualizations.
- **Rules**: Do NOT use default ggplot2 themes. Use only provided color scales.

## 3. Data Standards
- **Large Data**: Use `data.table` for R operations >10k rows.
- **Formats**: Use `arrow` for Parquet files; `data.table` for CSV.

## 4. Technical Logic
- Refer to [.agent/ALGORITHMS.md](file:///D:/Programs/ShareHubScraper/.agent/ALGORITHMS.md) for math/detection logic.
