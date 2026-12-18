"""Run one Amazon Now catalogue pass, then exit.

Usage: python amazon/amazon_scan.py [204924530031 ...]   (category ids limit a test run to those categories)
"""
import faulthandler
import os
import shlex
import sys
import threading
import time

import amazon

STALL_S = float(os.getenv("AZ_STALL_S", "600"))


def _watchdog() -> None:
    while True:
        time.sleep(30)
        idle = time.time() - amazon.LAST_PROGRESS[0]
        if idle > STALL_S:
            amazon.slog.error("az_stuck", idle_s=round(idle), why="no category finished: exiting, see trace")
            faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
            sys.stderr.flush()
            os._exit(3)


def main() -> None:
    only = sys.argv[1:] or shlex.split(os.getenv("ONLY", "")) or None
    if not amazon.COOKIE:
        amazon.slog.error("az_no_cookie", why="set AZ_COOKIE: Amazon Now shows nothing without a session")
        sys.exit(2)
    amazon.slog.info("start", worker="amazon", alert_pct=amazon.ALERT_PCT, inflated_pct=amazon.INFLATED_PCT,
                     max_price=amazon.MAX_PRICE, mode=amazon.MODE, rps=amazon.RPS, workers=amazon.WORKERS,
                     only=",".join(only) if only else "all")
    amazon.LAST_PROGRESS[0] = time.time()
    threading.Thread(target=_watchdog, daemon=True).start()
    store = amazon.AmazonNow()
    db = amazon.db_open(os.getenv("AZ_DB_PATH", amazon.DB_PATH))
    try:
        stats = amazon.run_once(db, store=store, only=only)
    finally:
        store.close()
        db.close()
    print("worker=amazon " + " ".join(f"{k}={v}" for k, v in stats.items()))
    if not stats.get("items") or stats.get("blocked"):
        sys.exit(1)  # nothing scanned or blocked: show the run as failed (and keep the old database)


if __name__ == "__main__":
    main()
