"""Run one local Blinkit scan pass, then exit.

Usage:
  python blinkit/blinkit_scan.py                # scan all 50 categories (dry run unless BL_MODE=send)
  python blinkit/blinkit_scan.py chips milk     # quick test for selected search terms
"""
import os
import sys

import blinkit


def main() -> None:
    blinkit.load_dotenv()
    blinkit.MODE = os.getenv("BL_MODE", blinkit.MODE)
    only = sys.argv[1:] or None
    lat, lon = blinkit.location()
    if not (lat and lon):
        blinkit.slog.error("bl_no_location", why="set BLINKIT_LAT and BLINKIT_LON (or IM_LAT and IM_LNG) in .env")
        sys.exit(2)
    blinkit.USE_BROWSER = os.getenv("BL_USE_BROWSER", str(blinkit.USE_BROWSER)).lower() in ("true", "1", "yes")
    blinkit.slog.info("start", worker="blinkit", mode=blinkit.MODE, use_browser=blinkit.USE_BROWSER,
                      gap_s=blinkit.GAP_S, pages=blinkit.PAGES, only=",".join(only) if only else "all")
    cls = blinkit.BlinkitBrowserClient if blinkit.USE_BROWSER else blinkit.BlinkitClient
    client = cls(lat, lon, cookie=blinkit.load_cookie(), gap_s=blinkit.GAP_S)
    db = blinkit.db_open(os.getenv("BL_DB_PATH", blinkit.DB_PATH))
    try:
        stats = blinkit.run_once(db, client=client, only=only)
    finally:
        client.close()
        db.close()
    print("worker=blinkit " + " ".join(f"{k}={v}" for k, v in stats.items()))
    if not stats.get("items") or stats.get("blocked"):
        sys.exit(1)


if __name__ == "__main__":
    main()
