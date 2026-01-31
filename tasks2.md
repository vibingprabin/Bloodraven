# Agent 2 Tasks: Pattern Detection
Model: Kimi-K2.5 (`opencode/kimi-k2.5-free`)

## Ghost Selling Detection

### Load Foundation Data
- [ ] Read master_positions.parquet from agent1/output/
- [ ] Read symbol_maturity_dates.csv from agent1/output/
- [ ] Filter data to HOT period only (date >= effectiveStartDate per symbol)

### Identify Negative Positions
- [ ] For each broker-symbol pair in HOT period, find dates where cumulativePosition < 0
- [ ] Calculate magnitude = abs(cumulativePosition) for each event
- [ ] Track duration = consecutive days position stayed negative
- [ ] Identify recovery_date = first date position returned to >= 0

### Classify Severity
- [ ] Assign "SEVERE" if magnitude > 1000 shares AND duration > 5 days
- [ ] Assign "MODERATE" if magnitude > 500 OR duration > 3 days
- [ ] Assign "MINOR" otherwise
- [ ] Cross-reference with T+2 settlement cycle to exclude legitimate delays

### Export Ghost Alerts
- [ ] Create ghost_selling_events.csv with all flagged events
- [ ] Generate ghost_selling_summary.csv with broker-level aggregates
- [ ] Produce visualization: ghost selling timeline heatmap (use theme_broker_heatmap())

## Volume Cycling Detection

### Calculate Cycling Scores
- [ ] For each broker-symbol pair, create rolling 5-day windows
- [ ] Calculate cycling_score = sum(abs(daily_net)) / abs(cumulative_change)
- [ ] Flag windows where cycling_score > 5

### Cross-Check Price Action
- [ ] For flagged windows, calculate price_change = (end_price - start_price) / start_price
- [ ] Mark as "HIGH_CONFIDENCE" if cycling_score > 10 AND price_change < 1%
- [ ] Mark as "PROBABLE" if cycling_score > 5 AND price_change < 3%
- [ ] Mark as "POSSIBLE" if cycling_score > 3 AND price_change < 5%

### Export Cycling Data
- [ ] Create volume_cycling.csv with all detected patterns
- [ ] Generate cycling_patterns_summary.csv with symbol-level statistics
- [ ] Produce visualization: cycling score heatmap by broker-symbol

## Pre-Market Analysis

### Segment Trades by Time
- [ ] Extract tradeTime from floorsheet data
- [ ] Classify as premarket (< 11:00), early (11:00-13:00), late (13:00-15:00)
- [ ] Calculate net position changes per segment per symbol-date

### Correlate with Price Performance
- [ ] Obtain OHLC price data for each symbol-date
- [ ] Calculate daily_return = (close - open) / open * 100
- [ ] Compute correlation(premarket_net, daily_return) for each symbol
- [ ] Test significance using Pearson r-test

### Generate Signal Strength
- [ ] For dates with |premarket_net| > threshold, classify as strong signal
- [ ] Track prediction accuracy: premarket_buy predicting positive daily_return
- [ ] Calculate signal_strength score per symbol

### Export Pre-Market Data
- [ ] Create premarket_signals.csv with daily segments and returns
- [ ] Generate premarket_correlation_stats.csv with correlation coefficients
- [ ] Produce visualization: scatter plot premarket_net vs daily_return (use theme_broker_intel())

## Temporal Pattern Analysis

### Create Hourly Buckets
- [ ] Aggregate trades into hourly bins: 11-12, 12-13, 13-14, 14-15
- [ ] Calculate volume per hour per symbol-date
- [ ] Track buy vs sell volume per hour

### Detect Concentration
- [ ] Calculate concentration_ratio = max(hourly_volume) / mean(hourly_volume)
- [ ] Flag dates where concentration_ratio > 2 as "CONCENTRATED_TRADING"
- [ ] Identify which hour has peak activity

### Find Coordination Patterns
- [ ] For each hour bucket, identify top 10 brokers by volume
- [ ] If >= 3 large brokers trading same direction in same hour, flag as "POTENTIAL_COORDINATION"
- [ ] Track frequency of coordination events per symbol

### Export Temporal Data
- [ ] Create temporal_patterns.csv with hourly breakdowns
- [ ] Generate coordination_alerts.csv with suspected coordination events
- [ ] Produce visualization: hourly volume heatmap (use theme_broker_heatmap())

## Operator Playbook Generation

### Identify Qualifying Stocks
- [ ] Find symbols where price rose >30% within dataset period
- [ ] Filter to those that subsequently fell >20% from peak
- [ ] Require effective_start_date exists (full cycle observable)

### Map Accumulation Phase
- [ ] For each qualifying stock, identify period with: price sideways/declining, volume below average, net broker accumulation
- [ ] Extract brokers involved in accumulation
- [ ] Calculate accumulation duration and total shares accumulated

### Identify Manipulation Phase
- [ ] Detect volume spikes without sustained price movement
- [ ] Cross-reference with ghost selling events
- [ ] Identify volume cycling patterns during this period

### Track Markup Phase
- [ ] Find period of sustained price increase with rising volume
- [ ] Monitor if accumulators are holding or selling
- [ ] Calculate markup velocity (% gain per day)

### Document Distribution Phase
- [ ] Identify period near peak with high volume and net selling by accumulators
- [ ] Track distribution speed and price decline
- [ ] Calculate operator exit timing relative to peak

### Export Playbooks
- [ ] Create operator_playbooks/[SYMBOL]_playbook.html for each qualifying stock
- [ ] Generate playbook_summary.csv with key metrics across all playbooks
- [ ] Include phase timelines, broker involvement, and outcome statistics

## Smart Money Ranking

### Calculate Forward Returns
- [ ] For each broker buy transaction, calculate return_3d, return_7d, return_14d
- [ ] Track price at T, T+3, T+7, T+14 for each buy

### Compute Win Rates
- [ ] Calculate win_rate_3d = % of trades with return_3d > 0
- [ ] Calculate win_rate_7d, win_rate_14d similarly
- [ ] Track average gain on winning trades, average loss on losing trades

### Generate Smart Money Scores
- [ ] Calculate smart_money_score = (win_rate * avg_gain) - ((1-win_rate) * avg_loss)
- [ ] Rank all brokers by smart_money_score
- [ ] Separate rankings for 3d, 7d, 14d timeframes

### Export Ranking Data
- [ ] Create broker_rankings.csv with all metrics
- [ ] Generate top_performers.csv (top 20 brokers)
- [ ] Produce visualization: smart money score distribution (use theme_broker_intel())

## Finalize & Document
- [ ] Verify outputs in `agent2/output/`
- [ ] Update `agent2/README.md` with pattern definitions
