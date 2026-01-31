# NEPSE Broker Intelligence: Core Algorithms

This document serves as the technical reference for the logic implemented across all agents.

## 1. Position Tracking Math
For every transaction in the floorsheet:
- **Buyer Position**: `position[buyer] += contractQuantity`
- **Seller Position**: `position[seller] -= contractQuantity`
- **Cumulative Position**: Running sum from project start date (2023-06-27).

## 2. 80% Coverage Maturity (Agent 1)
Determines when a broker's trading history for a specific symbol is "mature" enough for reliable ghost selling detection.

**Algorithm:**
1. Compute `total_volume` for a symbol-date.
2. Identify brokers with `cumulative_position >= 0`.
3. `accounted_volume` = sum of buys/sells from these "non-negative" brokers.
4. `coverage_ratio = accounted_volume / total_volume`.
5. **Maturity**: First occurrence of 5 consecutive trading days with `coverage >= 80%`.

**Periods:**
- **COLD**: Before maturity (track buys only).
- **HOT**: After maturity (ghost detection active).

## 3. Ghost Selling Detection (Agent 2)
Applicable only in the **HOT** period.

**Logic:**
- Flag when a broker's `cumulative_position` goes negative.
- **Classification**:
    - **SEVERE**: Magnitude > 1000 shares AND Duration > 5 days.
    - **MODERATE**: Magnitude > 500 OR Duration > 3 days.
    - **MINOR**: All other negative positions.
- *Note: Account for T+2 settlement cycle delays.*

## 4. Volume Cycling Scoring (Agent 2)
Detects artificial volume generation by brokers trading back and forth.

**Math:**
`cycling_score = sum(abs(daily_net_trades)) / abs(cumulative_position_change)`

**Flagging Rules:**
- **Cycling**: `cycling_score > 5` AND `price_change < 3%`.
- **High Confidence**: `cycling_score > 10` AND `price_change < 1%`.

## 5. Domain Rules (NEPSE)
- **Settlement**: T+2 (shares credit 2 days after trade).
- **Market Hours**: 11:00 - 15:00 NST.
- **Pre-market**: Trades before 11:00 AM (often ~10:46).
- **Format**: Floorsheet CSVs contain 7 mandatory fields.
