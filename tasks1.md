# Agent 1 Tasks: Data Foundation
Model: Slow, High Reasoning (GPT-4 / Claude Opus / equivalent)

## Core Data Aggregation

### Load Floorsheet Data
- [ ] Create script to recursively read all CSVs from floorsheet/ directory structure
- [ ] Parse 7-field format (contractId, buyerMemberId, sellerMemberId, contractQuantity, contractRate, contractAmount, tradeTime)
- [ ] Handle missing files and corrupted data gracefully
- [ ] Validate timestamp format (tradeTime within market hours 11:00-15:00)
- [ ] Output consolidated data.table object with all trades

### Merge Broker Metadata
- [ ] Load brokers.csv into memory
- [ ] Join broker names to buyerMemberId and sellerMemberId
- [ ] Flag unknown broker IDs (not in brokers.csv)
- [ ] Create broker lookup cache for performance

### Merge Stock Fundamentals
- [ ] Load Scrips.csv with Symbol, Floated Shares columns
- [ ] Join float data to each symbol
- [ ] Calculate total shares outstanding where available
- [ ] Flag symbols missing from Scrips.csv

### Calculate Running Positions
- [ ] For each transaction, update cumulative positions: broker_position[buyer] += qty, broker_position[seller] -= qty
- [ ] Track daily net positions per broker-symbol pair
- [ ] Store running cumulative position at each date
- [ ] Verify no arithmetic errors in position calculations

### Export Master Database
- [ ] Write master_positions.parquet with columns: date, symbol, brokerId, brokerName, dailyBuy, dailySell, dailyNet, cumulativePosition
- [ ] Create daily_summary.csv aggregating total volume, unique brokers per symbol-date
- [ ] Generate data quality report showing coverage statistics
- [ ] Log all processing steps with timestamps

## 80% Coverage Maturity Algorithm

### Calculate Daily Coverage Ratios
- [ ] For each symbol-date, compute total_volume = sum of all trades
- [ ] Identify brokers with non-negative cumulative position on that date
- [ ] Calculate accounted_volume = sum of buys from brokers with position >= 0
- [ ] Store coverage_ratio = accounted_volume / total_volume

### Detect Maturity Dates
- [ ] For each symbol, scan dates chronologically from 2023-06-27
- [ ] Find first instance of 5 consecutive trading days with coverage >= 80%
- [ ] Mark that date as effective_start_date for the symbol
- [ ] Flag symbols that never reach 80% as perpetual COLD

### Handle Edge Cases
- [ ] Exclude non-trading days (weekends, holidays) from consecutive count
- [ ] Require minimum volume threshold (e.g., 1000 shares) to avoid low-volume false positives
- [ ] Handle symbols with sparse trading (long gaps between trades)
- [ ] Validate maturity dates against known market events

### Export Maturity Data
- [ ] Create symbol_maturity_dates.csv with columns: symbol, firstTradeDate, effectiveStartDate, daysToMaturity, coverageRatioAtMaturity
- [ ] Generate coverage_timeseries.csv showing daily ratios for visualization
- [ ] Produce maturity validation report with manual verification samples

## Float Percentage Calculations

### Compute Broker Holdings
- [ ] For each broker-symbol pair with cumulative_position > 0
- [ ] Calculate float_pct = (cumulative_position / floated_shares) * 100
- [ ] Rank all holdings by float percentage

### Flag Significant Accumulators
- [ ] Mark positions > 2% float as "Significant"
- [ ] Mark positions > 5% float as "Major"
- [ ] Mark positions > 10% float as "Dominant"

### Export Accumulation Data
- [ ] Create broker_float_holdings.csv with all positive positions
- [ ] Generate significant_accumulators.csv filtered to >2% float
- [ ] Produce top accumulator rankings per symbol

## Data Quality Checks

### Identify Data Gaps
- [ ] Find missing trading dates per symbol
- [ ] Flag symbols with >7 consecutive days without trades
- [ ] Compare against NEPSE official trading calendar

### Validate Data Integrity
- [ ] Check for impossible price movements (>50% daily change)
- [ ] Verify all transactions have valid broker IDs
- [ ] Detect duplicate contractId entries
- [ ] Ensure all timestamps within market hours

### Generate Quality Reports
- [ ] Produce data_quality_report.csv with flagged issues
- [ ] Create gap_analysis.csv listing missing dates
- [ ] Output summary statistics (total trades, unique symbols, date range)

## Finalize & Document
- [ ] Verify outputs in `agent1/output/`
- [ ] Update `agent1/README.md` with dataset schemas
