import duckdb

try:
    con = duckdb.connect(r"C:\Users\prabi\bloodraven_rebuild.duckdb")

    # Clean counts
    res = con.execute(
        "SELECT COUNT(*) FROM sharesansar_indices WHERE Date != 'No data available in table'"
    ).fetchone()[0]
    print(f"Valid sharesansar_indices rows: {res:,}")

    min_max = con.execute(
        "SELECT MIN(Date), MAX(Date) FROM sharesansar_indices WHERE Date != 'No data available in table'"
    ).fetchone()
    print(f"Date range: {min_max[0]} to {min_max[1]}")

    types = con.execute('SELECT DISTINCT "Type" FROM sharesansar_indices').fetchall()
    print(f"Types tracked: {[t[0] for t in types]}")

except Exception as e:
    print(f"Error: {e}")
