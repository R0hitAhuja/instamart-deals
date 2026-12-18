"""Near-miss report for the Amazon Now scanner: in-stock products that came within AZ_NEAR_PCT (15) points of their
alert bar, per category, to set bars from evidence (user, 19 Dec 2026). The scanner records them in amazon.db's
near_miss table, once per product and price.

    python amazon/near_miss_report.py                 # last 7 days, from the latest database on GitHub
    python amazon/near_miss_report.py --days 14 --cat "Kitchen Utilities" --examples 20
    python amazon/near_miss_report.py --local         # data/amazon.db as it is, no download

Rules: category (the category's bar), collection (listed only in collections), brand / trusted_brand,
imitation_word, festive_word (the keyword bars).
"""
import argparse
import collections
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
REPO = "R0hitAhuja/rohit-deals"


def latest_db() -> Path:
    """Download amazon.db from the db-backup release (where each GitHub run saves it) into a temp folder."""
    d = Path(tempfile.mkdtemp(prefix="amazon_db_"))
    r = subprocess.run(["gh", "release", "download", "db-backup", "-p", "amazon.db", "-D", str(d), "-R", REPO],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"could not download amazon.db from GitHub ({r.stderr.strip()}); use --local or --db")
    return d / "amazon.db"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=float, default=7, help="near misses first seen in the last N days (default 7)")
    ap.add_argument("--cat", help="only this bar category (case-insensitive substring)")
    ap.add_argument("--examples", type=int, default=5, help="examples per category (default 5)")
    ap.add_argument("--local", action="store_true", help="use data/amazon.db instead of downloading")
    ap.add_argument("--db", help="a database file to read")
    a = ap.parse_args()
    path = Path(a.db) if a.db else BASE / "data" / "amazon.db" if a.local else latest_db()
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='near_miss'").fetchone():
        sys.exit(f"{path} has no near-miss data yet: it starts with the first scan after 19 Dec 2026")
    since = time.time() - a.days * 86400
    rows = db.execute("SELECT * FROM near_miss WHERE first_ts >= ? ORDER BY pct DESC", (since,)).fetchall()
    if a.cat:
        rows = [r for r in rows if a.cat.lower() in (r["bar_cat"] or "").lower()]
    if not rows:
        print(f"No near misses in the last {a.days:g} days.")
        return
    groups = collections.defaultdict(list)
    for r in rows:
        groups[r["bar_cat"] or "?"].append(r)
    print(f"Near misses, last {a.days:g} days: {len(rows)} (product, price) pairs, "
          f"{len({r['id'] for r in rows})} products, {len(groups)} categories\n")
    print(f"{'Category':34s} {'Bars':>11s} {'Products':>8s} {'% off':>9s}  Blocked by")
    order = sorted(groups.items(), key=lambda kv: -len({r["id"] for r in kv[1]}))
    for cat, rs in order:
        bars = sorted({r["need"] for r in rs})
        rules = collections.Counter(r["rule"] for r in rs)
        pcts = [r["pct"] for r in rs]
        print(f"{cat[:34]:34s} {'/'.join(f'{b:g}' for b in bars):>11s} {len({r['id'] for r in rs}):8d} "
              f"{min(pcts):>3.0f}-{max(pcts):<3.0f}%  " + ", ".join(f"{k} {n}" for k, n in rules.most_common()))
    if a.examples:
        for cat, rs in order:
            print(f"\n== {cat}")
            shown = set()
            for r in rs:
                if r["id"] in shown:
                    continue
                shown.add(r["id"])
                seen = f"seen {r['seen']}x" + (", still listed" if r["last_ts"] > time.time() - 3600 else "")
                print(f"  {r['pct']:3.0f}% (needs {r['need']:g}, {r['rule']})  Rs {r['price']:g} / MRP {r['mrp']:g}  "
                      f"{r['name'][:60]}  [{seen}]\n        {r['url']}")
                if len(shown) >= a.examples:
                    break


if __name__ == "__main__":
    main()
