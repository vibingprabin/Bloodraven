import os
import requests
import csv
import time
from datetime import datetime, timedelta
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
from requests.adapters import HTTPAdapter

# Relative Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPS_FILE = os.path.join(BASE_DIR, "Scrips.csv")
OUTPUT_DIR = os.path.join(BASE_DIR, "floorsheet")
BROKER_MAPPING_FILE = os.path.join(BASE_DIR, "brokers.csv")

BASE_URL = "https://sharehubnepal.com/live/api/v2/floorsheet"

# Global session for connection pooling with high limits for 132+ workers
session = requests.Session()
adapter = HTTPAdapter(pool_connections=200, pool_maxsize=1000) 
session.mount("https://", adapter)

def get_symbols():
    """Reads symbols from Scrips.csv using standard csv module"""
    symbols = []
    try:
        if not os.path.exists(SCRIPS_FILE):
            return []
        with open(SCRIPS_FILE, mode='r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                found_sym = None
                for k in row.keys():
                    if k.lower() == 'symbol':
                        found_sym = row[k].strip()
                        break
                if found_sym:
                    symbols.append(found_sym)
    except Exception:
        pass
    return symbols

def get_broker_mapping():
    """Reads the existing broker mapping from CSV using user's headers"""
    mapping = {}
    if os.path.exists(BROKER_MAPPING_FILE):
        try:
            with open(BROKER_MAPPING_FILE, mode='r', encoding='utf-8') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    bid = row.get('Broker No') or row.get('brokerId')
                    bname = row.get('Broker Name') or row.get('brokerName')
                    if bid:
                        mapping[str(bid)] = bname
        except Exception:
            pass
    return mapping

def update_broker_mapping(new_mappings):
    """Updates the broker mapping CSV with new entries without overwriting manual work"""
    if not new_mappings:
        return
    current = get_broker_mapping()
    updated = False
    for bid, bname in new_mappings.items():
        if bid not in current:
            current[bid] = bname
            updated = True
            
    if updated:
        try:
            with open(BROKER_MAPPING_FILE, mode='w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=["Broker No", "Broker Name"])
                writer.writeheader()
                for bid, bname in sorted(current.items(), key=lambda x: int(x[0]) if x[0].isdigit() else x[0]):
                    writer.writerow({"Broker No": bid, "Broker Name": bname})
        except Exception:
            pass

def fetch_floorsheet(date_str, symbol="", page=1, size=100):
    """Fetches a single page of floorsheet data using global session"""
    params = {"Size": size, "date": date_str, "page": page, "symbol": symbol}
    try:
        response = session.get(BASE_URL, params=params, timeout=10)
        if response.status_code == 200:
            return response.json()
        return {"success": False, "error": str(response.status_code)}
    except Exception:
        return {"success": False, "error": "Timeout"}

def save_data(data, symbol, date_str):
    """Saves list of trade objects to a CSV file"""
    if not data:
        return
    symbol_dir = os.path.join(OUTPUT_DIR, symbol)
    if not os.path.exists(symbol_dir):
        os.makedirs(symbol_dir, exist_ok=True)
    file_path = os.path.join(symbol_dir, f"{symbol}_{date_str}.csv")
    preferred_headers = ["contractId", "buyerMemberId", "sellerMemberId", "contractQuantity", "contractRate", "contractAmount", "tradeTime"]
    actual_headers = [h for h in preferred_headers if h in data[0]]
    try:
        with open(file_path, mode='w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=actual_headers, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(data)
    except Exception as e:
        print(f"Error saving {file_path}: {e}")

def save_metadata(date_str, status, symbol, total_trades=0, note=""):
    """Appends to a singular metadata.csv per symbol folder"""
    meta_dir = os.path.join(OUTPUT_DIR, symbol)
    if not os.path.exists(meta_dir):
        os.makedirs(meta_dir, exist_ok=True)
    meta_file = os.path.join(meta_dir, "metadata.csv")
    headers = ["Date", "Status", "Total Trades", "Note", "Timestamp"]
    file_exists = os.path.exists(meta_file)
    try:
        with open(meta_file, mode='a', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            if not file_exists:
                writer.writeheader()
            writer.writerow({"Date": date_str, "Status": status, "Total Trades": total_trades, "Note": note, "Timestamp": datetime.now().isoformat()})
    except Exception:
        pass

def is_already_scraped(symbol, date_str):
    """Checks if a symbol for a specific date has already been successfully scraped"""
    file_path = os.path.join(OUTPUT_DIR, symbol, f"{symbol}_{date_str}.csv")
    if os.path.exists(file_path):
        meta_file = os.path.join(OUTPUT_DIR, symbol, "metadata.csv")
        if os.path.exists(meta_file):
            try:
                with open(meta_file, mode='r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        if row["Date"] == date_str and row["Status"] in ["Success", "No Trades"]:
                            return True
            except Exception:
                pass
    return False

def find_latest_scraped_date():
    """Finds the maximum date recorded in any metadata.csv file"""
    max_date = None
    if not os.path.exists(OUTPUT_DIR):
        return None
    for folder in os.listdir(OUTPUT_DIR):
        meta_file = os.path.join(OUTPUT_DIR, folder, "metadata.csv")
        if os.path.exists(meta_file):
            try:
                with open(meta_file, mode='r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        d = row["Date"]
                        if not max_date or d > max_date:
                            max_date = d
            except Exception:
                pass
    return max_date

def scrape_symbol(date_str, symbol):
    """Worker function for parallel scraping of a single symbol"""
    if is_already_scraped(symbol, date_str):
        return -1 
    
    # Fetch first page to see total size and scrip listing status
    resp = fetch_floorsheet(date_str, symbol=symbol, page=1, size=100)
    if not resp or not resp.get("success"):
        if resp and resp.get("error") == "500":
            return -2 # Consistent with listed-check
        return 0
    
    total_trades = resp["data"]["totalItems"]
    all_content = resp["data"]["content"]
    new_brokers = {}
    
    def process_content(content):
        for trade in content:
            new_brokers[str(trade["buyerMemberId"])] = trade["buyerBrokerName"]
            new_brokers[str(trade["sellerMemberId"])] = trade["sellerBrokerName"]
    
    process_content(all_content)
    
    if not resp["data"]["hasNext"]:
        if all_content:
            save_data(all_content, symbol, date_str)
            save_metadata(date_str, "Success", symbol=symbol, total_trades=len(all_content))
            update_broker_mapping(new_brokers)
            return len(all_content)
        return 0

    total_pages = (total_trades + 99) // 100
    
    # USER REQUEST: If scrip has > 2.5k trades, parallelize by page with 1 worker per 25 pages (2.5k trades)
    if total_trades > 2500:
        # Calculate workers needed: 1 worker handles 25 pages
        extra_workers = max(1, (total_pages + 24) // 25)
        print(f"\n  [TURBO] {symbol} has {total_trades} trades ({total_pages} pages). Issuing {extra_workers} sub-workers.")
        
        with ThreadPoolExecutor(max_workers=extra_workers) as executor:
            # We fetch EVERY page as a separate task, the executor with extra_workers will handle them 
            # This ensures each worker effectively manages ~25 pages worth of load
            future_to_page = {executor.submit(fetch_floorsheet, date_str, symbol, p): p for p in range(2, total_pages + 1)}
            
            page_results = {}
            for future in as_completed(future_to_page):
                p = future_to_page[future]
                p_resp = future.result()
                if p_resp and p_resp.get("success"):
                    page_results[p] = p_resp["data"]["content"]
            
            # Combine in correct chronological/page order
            for p in range(2, total_pages + 1):
                if p in page_results:
                    content = page_results[p]
                    process_content(content)
                    all_content.extend(content)
    else:
        # Sequential paging for smaller scrips to avoid over-taxing worker pool
        for page in range(2, total_pages + 1):
            p_resp = fetch_floorsheet(date_str, symbol=symbol, page=page, size=100)
            if not p_resp or not p_resp.get("success"):
                break
            content = p_resp["data"]["content"]
            process_content(content)
            all_content.extend(content)
            time.sleep(0.01)
    
    if all_content:
        save_data(all_content, symbol, date_str)
        save_metadata(date_str, "Success", symbol=symbol, total_trades=len(all_content))
        update_broker_mapping(new_brokers)
        return len(all_content)
    
    return 0

def scrape_day(date_str, target_symbols, max_workers):
    """Scrapes trades for a given day in parallel with straggler detection"""
    first_page = fetch_floorsheet(date_str, size=1)
    if not first_page or not first_page.get("success"):
        return

    total_market_trades = first_page["data"]["totalItems"]
    print(f"Scraping {date_str} ({total_market_trades} trades)...")
    
    scraped_count = 0
    total = len(target_symbols)
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(scrape_symbol, date_str, sym): sym for sym in target_symbols}
        
        while futures:
            # Wait for any future to complete with a short 2s timeout
            done, not_done = wait(futures, timeout=2, return_when=FIRST_COMPLETED)
            
            for future in done:
                res = future.result()
                if res > 0:
                    scraped_count += 1
                del futures[future]
            
            processed = total - len(futures)
            if len(futures) > 0:
                print(f"  Progress: {processed}/{total} symbols processed...", end='\r')
                
                # Straggler Detection: If near end, log who we are waiting for
                if len(futures) <= 10 and len(futures) > 0:
                    stragglers = list(futures.values())
                    print(f"  Waiting for: {', '.join(stragglers)}          ", end='\r')
            else:
                print(f"  Progress: {processed}/{total} symbols processed...", end='\r')

    print(f"\r  Completed {date_str}. Scraped {scraped_count} symbols with data.             ")

def scrape_market_sequential(date_str):
    """Fallback: Linear market-wide fetch (one page at a time)"""
    first_page = fetch_floorsheet(date_str, size=1)
    if not first_page or not first_page.get("success"):
        return
        
    total_trades = first_page["data"]["totalItems"]
    total_pages = (total_trades + 99) // 100
    print(f"Market-wide fetch for {date_str}: {total_trades} trades, {total_pages} pages.")
    
    all_trades_by_symbol = {}
    new_brokers = {}
    
    for page in range(1, total_pages + 1):
        print(f"  Fetching page {page}/{total_pages}...", end='\r')
        resp = fetch_floorsheet(date_str, page=page, size=100)
        if resp and resp.get("success"):
            content = resp["data"]["content"]
            for trade in content:
                sym = trade["symbol"]
                if sym not in all_trades_by_symbol:
                    all_trades_by_symbol[sym] = []
                all_trades_by_symbol[sym].append(trade)
                new_brokers[str(trade["buyerMemberId"])] = trade["buyerBrokerName"]
                new_brokers[str(trade["sellerMemberId"])] = trade["sellerBrokerName"]
        time.sleep(0.01)
    
    print(f"\r  Saving data for {len(all_trades_by_symbol)} symbols...")
    for sym, trades in all_trades_by_symbol.items():
        save_data(trades, sym, date_str)
        save_metadata(date_str, "Success", symbol=sym, total_trades=len(trades))
    
    update_broker_mapping(new_brokers)
    print(f"  Market-wide fetch for {date_str} complete.")

def main():
    parser = argparse.ArgumentParser(description="ShareHub Floorsheet Scraper")
    parser.add_argument("--date", help="Single date or range (YYYY-MM-DD:YYYY-MM-DD)")
    parser.add_argument("--from-start", action="store_true", help="Scrape from start-date to today")
    parser.add_argument("--resume", action="store_true", help="Resume from the latest date in metadata")
    parser.add_argument("--market", action="store_true", help="Use sequential market-wide fetch")
    parser.add_argument("--start-date", default="2023-01-01", help="Default start date (YYYY-MM-DD)")
    parser.add_argument("--symbols", help="Comma separated symbols")
    parser.add_argument("--all-symbols", action="store_true", help="Scrape all symbols from Scrips.csv")
    parser.add_argument("--workers", type=int, default=15, help="Number of parallel workers")
    args = parser.parse_args()
    
    start_date = datetime.now()
    end_date = datetime.now()

    if args.resume:
        latest = find_latest_scraped_date()
        if latest:
            # Start FROM the latest date to catch any symbols that failed on that day (idempotency skips Success)
            start_date = datetime.strptime(latest, "%Y-%m-%d")
            print(f"Resuming from {start_date.strftime('%Y-%m-%d')} (checking for missing scrips on this day)...")
        else:
            start_date = datetime.strptime(args.start_date, "%Y-%m-%d")
    elif args.from_start:
        start_date = datetime.strptime(args.start_date, "%Y-%m-%d")
    elif args.date:
        if ":" in args.date:
            s, e = args.date.split(":")
            start_date = datetime.strptime(s, "%Y-%m-%d")
            end_date = datetime.strptime(e, "%Y-%m-%d")
        else:
            start_date = end_date = datetime.strptime(args.date, "%Y-%m-%d")

    target_symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else get_symbols()
    
    curr = start_date
    while curr <= end_date:
        d_str = curr.strftime("%Y-%m-%d")
        if args.market:
            scrape_market_sequential(d_str)
        else:
            scrape_day(d_str, target_symbols, args.workers)
        curr += timedelta(days=1)

if __name__ == "__main__":
    main()
