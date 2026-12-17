"""Run one Zepto scan pass, then exit (a GitHub Actions job runs this once per scheduled run).

Usage: python zepto_scan.py
"""
import os
import zepto

def main() -> None:
    zepto.slog.info("start", worker="zepto", categories=len(zepto.CATEGORIES),
                    alert_pct=zepto.ALERT_PCT, gap_s=zepto.GAP_S, mode=zepto.MODE, where="github")

    browser = zepto.ZeptoBrowser(gap_s=zepto.GAP_S)
    db_path = os.getenv("ZP_DB_PATH", str(zepto.BASE / "data" / "zepto.db"))
    db = zepto.db_open(db_path)
    try:
        stats = zepto.run_once(db, browser=browser)
    finally:
        browser.close()
    db.close()
    print(f"worker=zepto items={stats.get('items')} sent={stats.get('sent')} "
          f"deals={stats.get('deals')} errors={stats.get('errors')}")


if __name__ == "__main__":
    main()
