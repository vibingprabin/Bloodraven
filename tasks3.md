# Agent 3 Tasks: Visualization & Dashboards
Model: Strictly GLM-4.7 (`opencode/glm-4.7-free`)

## Accumulation Heatmap

### Load Data
- [ ] Read broker_float_holdings.csv from agent1/output/
- [ ] Filter to brokers with positions >1% float
- [ ] Pivot data to broker × symbol matrix

### Create Interactive Heatmap
- [ ] Generate heatmap with geom_tile() using theme_broker_heatmap()
- [ ] Color scale: diverging red (negative) to green (positive)
- [ ] Add text labels showing float percentage
- [ ] Include hover tooltips with broker name, symbol, exact position

### Export Heatmap
- [ ] Save static PNG to agent3/output/charts/accumulation_heatmap.png
- [ ] Create interactive plotly version with plotly_broker_theme()
- [ ] Generate HTML report embedding the heatmap

## Ghost Selling Alert Table

### Load Alert Data
- [ ] Read ghost_selling_events.csv from agent2/output/
- [ ] Sort by severity (SEVERE > MODERATE > MINOR) then by date

### Create Interactive Table
- [ ] Use DT::datatable() with dt_broker_theme()
- [ ] Color-code severity column: SEVERE = red, MODERATE = orange, MINOR = gray
- [ ] Add search/filter functionality
- [ ] Enable CSV export button

### Export Table
- [ ] Save as standalone HTML file agent3/output/tables/ghost_alerts.html
- [ ] Include summary statistics at top (total events, broker distribution)

## Pre-Market Impact Visualization

### Load Signal Data
- [ ] Read premarket_signals.csv from agent2/output/
- [ ] Calculate signal categories based on premarket_net magnitude

### Create Scatter Plot
- [ ] Plot premarket_net (x) vs daily_return (y) using theme_broker_intel()
- [ ] Color points by signal strength using scale_broker_alert()
- [ ] Add regression line with confidence interval
- [ ] Include correlation coefficient annotation

### Export Chart
- [ ] Save static PNG to agent3/output/charts/premarket_impact.png
- [ ] Create interactive plotly version
- [ ] Add symbol filtering capability in interactive version

## Temporal Pattern Visualization

### Load Temporal Data
- [ ] Read temporal_patterns.csv from agent2/output/
- [ ] Aggregate by hour bucket across all dates

### Create Hourly Volume Chart
- [ ] Generate stacked bar chart showing buy vs sell volume per hour
- [ ] Use theme_broker_intel() with custom colors (buy = green, sell = red)
- [ ] Add average volume line overlay
- [ ] Annotate peak activity hours

### Export Chart
- [ ] Save static PNG to agent3/output/charts/hourly_volume_patterns.png
- [ ] Create interactive version with symbol selector dropdown

## Operator Playbook Viewer

### Load Playbook Data
- [ ] Read playbook_summary.csv from agent2/output/
- [ ] Read individual HTML playbooks from operator_playbooks/ directory

### Create Playbook Dashboard
- [ ] Build flexdashboard with sidebar navigation listing all stocks
- [ ] Each tab shows one playbook with phase timeline charts
- [ ] Include key metrics panel (accumulation %, peak gain, distribution speed)
- [ ] Add comparison table across all playbooks

### Export Dashboard
- [ ] Render as agent3/dashboards/operator_playbooks_dashboard.html
- [ ] Ensure theme consistency using plotly_broker_theme()
- [ ] Include download links for underlying data

## Smart Money Rankings Visualization

### Load Ranking Data
- [ ] Read broker_rankings.csv from agent2/output/
- [ ] Filter to top 20 performers by smart_money_score

### Create Ranking Chart
- [ ] Generate horizontal bar chart sorted by score using theme_broker_intel()
- [ ] Color bars by score magnitude using scale_broker_gradient()
- [ ] Add win_rate labels on bars
- [ ] Include broker names as y-axis labels

### Export Chart
- [ ] Save static PNG to agent3/output/charts/smart_money_rankings.png
- [ ] Create interactive table with sorting by any column

## Main Dashboard Integration

### Design Dashboard Layout
- [ ] Create 4-panel flexdashboard: Accumulation, Alerts, Signals, Patterns
- [ ] Use consistent color scheme throughout (BROKER_COLORS palette)
- [ ] Add date range selector affecting all panels
- [ ] Include refresh timestamp

### Build Dashboard Components
- [ ] Panel 1: Top accumulators table with sparklines
- [ ] Panel 2: Recent ghost selling alerts with severity badges
- [ ] Panel 3: Pre-market signal strength gauge
- [ ] Panel 4: Hourly trading pattern heatmap

### Add Interactivity
- [ ] Link symbol selection across panels (click symbol in one panel filters others)
- [ ] Add export buttons for each panel's data
- [ ] Include summary statistics boxes at top

### Export Dashboard
- [ ] YOU SHOULD RENDER as agent3/dashboards/main_dashboard.html
- [ ] YOU SHOULD GENERATE PDF report version for static distribution
- [ ] YOU SHOULD CREATE mobile-responsive layout

## Finalize & Deploy
- [ ] Verify all dashboards in `agent3/dashboards/`
- [ ] Update `agent3/README.md` with user guidelines
