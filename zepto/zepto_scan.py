"""Run one Zepto catalogue pass, then exit.

Usage: python zepto/zepto_scan.py [subcategory-slug ...]   (slugs limit a test run, e.g. chips-crisps)
"""
import faulthandler
import os
import sys
import threading
import time

import zepto

STALL_S = float(os.getenv("ZP_STALL_S", "600"))


def _watchdog() -> None:
    """A run once sat idle for 23 minutes; exit loudly instead, saying where it was stuck."""
    while True:
        time.sleep(30)
        idle = time.time() - zepto.LAST_PROGRESS[0]
        if idle > STALL_S:
            zepto.slog.error("zp_stuck", idle_s=round(idle), why="no subcategory finished: exiting, see trace")
            faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            sys.stderr.flush()
            os._exit(3)


def main() -> None:
    only = sys.argv[1:] or None
    zepto.slog.info("start", worker="zepto", alert_pct=zepto.ALERT_PCT, max_price=zepto.MAX_PRICE,
                    mode=zepto.MODE, only=",".join(only) if only else "all")
    zepto.LAST_PROGRESS[0] = time.time() + 300  # setup (location, category walk, login) takes ~3 min
    threading.Thread(target=_watchdog, daemon=True).start()
    browser = zepto.ZeptoBrowser()
    db = zepto.db_open(os.getenv("ZP_DB_PATH", zepto.DB_PATH))
    try:
        stats = zepto.run_once(db, browser=browser, only=only)
    finally:
        browser.close()
        db.close()
    print("worker=zepto " + " ".join(f"{k}={v}" for k, v in stats.items()))
    if not stats.get("items"):
        sys.exit(1)  # nothing scanned: show the run as failed (and keep the old database)


if __name__ == "__main__":
    main()
