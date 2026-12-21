"""Generuje raport dzienny (rozdz. 38). Docelowo: codziennie 19:00 America/Chicago.
Użycie: python3 run_daily_report.py  (raport trafia do reports/)
"""
import db
import market_data
import report as report_mod


def main():
    conn = db.connect()
    db.init_db(conn)
    prices = market_data.latest_prices(conn)
    path, text = report_mod.generate_report(conn, prices)
    print(text)
    print(f"\n[Zapisano: {path}]")
    conn.close()


if __name__ == "__main__":
    main()
