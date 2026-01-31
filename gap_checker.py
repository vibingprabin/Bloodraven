import os
import csv
import argparse
import requests
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

# Relative Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "floorsheet")
BASE_URL = "https://sharehubnepal.com/live/api/v2/floorsheet"

def get_trading_days(start_date, end_date):
    """Checks each day in range to see if it was a trading day according to API"""
    trading_days = []
    curr = start_date
    print(f"Scanning for trading days from {start_date.strftime('%Y-%m-%d')} to {end_date.strftime('%Y-%m-%d')}...")
    
    # Use a small pool to check market status quickly
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = {}
        while curr <= end_date:
            d_str = curr.strftime("%Y-%m-%d")
            futures[executor.submit(requests.get, BASE_URL, params={"Size": 1, "date": d_str}, timeout=10)] = d_str
            curr += timedelta(days=1)
            
        for future in as_completed(futures):
            d_str = futures[future]
            try:
                resp = future.result()
                if resp.status_code == 200:
                    trading_days.append(d_str)
            except Exception:
                pass
    return sorted(trading_days)

def check_gaps(start_date_str, end_date_str, symbols=None):
    """Checks for missing dates in metadata for the given symbols"""
    start_date = datetime.strptime(start_date_str, "%Y-%m-%d")
    end_date = datetime.strptime(end_date_str, "%Y-%m-%d")
    
    trading_days = get_trading_days(start_date, end_date)
    print(f"Found {len(trading_days)} trading days in range.")
    
    if not symbols:
        # Just check one well-known symbol to find general gaps
        symbols = ["API"] 

    missing_dates = set()
    
    for symbol in symbols:
        meta_file = os.path.join(OUTPUT_DIR, symbol, "metadata.csv")
        existing_dates = set()
        if os.path.exists(meta_file):
            try:
                with open(meta_file, mode='r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        if row["Status"] in ["Success", "No Trades"]:
                            existing_dates.add(row["Date"])
            except Exception:
                pass
        
        for d in trading_days:
            if d not in existing_dates:
                missing_dates.add(d)
                
    return sorted(list(missing_dates))

def main():
    parser = argparse.ArgumentParser(description="ShareHub Metadata Gap Checker")
    parser.add_argument("--start", default="2023-01-01", help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end", default=datetime.now().strftime("%Y-%m-%d"), help="End date (YYYY-MM-DD)")
    parser.add_argument("--run", action="store_true", help="Automatically run scraper for missing dates")
    args = parser.parse_args()
    
    gaps = check_gaps(args.start, args.end)
    
    if not gaps:
        print("No gaps found!")
        return
        
    print(f"\nFound {len(gaps)} missing trading days:")
    for d in gaps:
        print(f"  - {d}")
        
    if args.run:
        print("\nStarting recovery...")
        for d in gaps:
            cmd = f"python scraper.py --date {d} --all-symbols --workers 20"
            print(f"Executing: {cmd}")
            os.system(cmd)
    else:
        print(f"\nTo fix these gaps, run:")
        print(f"python gap_checker.py --start {args.start} --run")

if __name__ == "__main__":
    main()
