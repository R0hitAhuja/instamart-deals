"""Merge the workers' databases into one file with the same layout as instamart.db.

Usage: python merge_db.py OUT.db IN1.db [IN2.db ...]

items: one row per product; where two workers saw it, the most recently seen row wins.
runs:  price history from every worker, exact duplicates dropped.
meta:  'seeded' is kept only if every worker was seeded.
"""
import sqlite3
import sys
from pathlib import Path

import instamart


def merge(out: str, inputs: list[str]) -> dict:
    Path(out).unlink(missing_ok=True)
    db = instamart.db_open(out)
    seeded = []
    for i, path in enumerate(inputs):
        db.execute(f"ATTACH DATABASE ? AS w{i}", (path,))
        src = f"w{i}"
        db.execute(f"""INSERT INTO items SELECT * FROM {src}.items WHERE true
                       ON CONFLICT(spin) DO UPDATE SET pid=excluded.pid, name=excluded.name, qty=excluded.qty,
                       cat=excluded.cat, sub=excluded.sub, price=excluded.price, mrp=excluded.mrp, pct=excluded.pct,
                       in_stock=excluded.in_stock, last_seen=excluded.last_seen,
                       low=MIN(items.low, excluded.low), first_seen=MIN(items.first_seen, excluded.first_seen),
                       alerted_price=COALESCE(excluded.alerted_price, items.alerted_price),
                       alert_ts=COALESCE(excluded.alert_ts, items.alert_ts)
                       WHERE excluded.last_seen > items.last_seen""")
        db.execute(f"""INSERT INTO runs SELECT * FROM {src}.runs r WHERE NOT EXISTS (
                       SELECT 1 FROM runs x WHERE x.spin=r.spin AND x.first_ts=r.first_ts AND x.price=r.price)""")
        seeded.append(db.execute(f"SELECT v FROM {src}.meta WHERE k='seeded'").fetchone())
        db.commit()
        db.execute(f"DETACH DATABASE {src}")
    if seeded and all(seeded):
        db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('seeded', ?)", (max(s[0] for s in seeded),))
    db.commit()
    stats = {"workers": len(inputs), "items": db.execute("SELECT COUNT(*) FROM items").fetchone()[0],
             "runs": db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], "seeded": bool(seeded and all(seeded))}
    db.execute("VACUUM")
    db.close()
    return stats


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(merge(sys.argv[1], sys.argv[2:]))
