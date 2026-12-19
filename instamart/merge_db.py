"""Merge the workers' databases into one file with the same layout as instamart.db.

Usage: python instamart/merge_db.py OUT.db IN1.db [IN2.db ...]

items: one row per product; where two workers saw it, the most recently seen row wins, and the latest alert
       (breaking ties by cheapest alerted price) is kept so re-alert timestamps are not lost.
runs:  price history from every worker; a stretch several workers extended keeps its latest end.
meta:  'seeded' is kept if any worker was seeded.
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
        instamart.db_open(path).close()  # brings an older file up to the current layout (adds ckey)
        db.execute(f"ATTACH DATABASE ? AS w{i}", (path,))
        src = f"w{i}"
        cols = "spin, pid, name, qty, cat, sub, price, mrp, pct, in_stock, low, first_seen, last_seen, alerted_price, alert_ts, ckey"
        # Latest sighting wins for what the product looks like now...
        db.execute(f"""INSERT INTO items ({cols}) SELECT {cols} FROM {src}.items WHERE true
                       ON CONFLICT(spin) DO UPDATE SET pid=excluded.pid, name=excluded.name, qty=excluded.qty,
                       cat=excluded.cat, sub=excluded.sub, price=excluded.price, mrp=excluded.mrp, pct=excluded.pct,
                       in_stock=excluded.in_stock, last_seen=excluded.last_seen, ckey=excluded.ckey
                       WHERE excluded.last_seen > items.last_seen""")
        # ...but every worker's alerts count, whichever order the files come in: keep the latest alert (so a
        # same-price re-alert advances alert_ts instead of reverting to an older timestamp), breaking ties by the
        # cheapest alerted price.
        db.execute(f"""UPDATE items SET
                       low=MIN(COALESCE(items.low, s.low), COALESCE(s.low, items.low)),
                       first_seen=MIN(items.first_seen, s.first_seen),
                       alert_ts=CASE WHEN s.alerted_price IS NOT NULL AND (
                                         items.alerted_price IS NULL
                                         OR COALESCE(s.alert_ts, 0) > COALESCE(items.alert_ts, 0)
                                         OR (COALESCE(s.alert_ts, 0) = COALESCE(items.alert_ts, 0) AND s.alerted_price < items.alerted_price))
                                     THEN s.alert_ts ELSE items.alert_ts END,
                       alerted_price=CASE WHEN s.alerted_price IS NOT NULL AND (
                                              items.alerted_price IS NULL
                                              OR COALESCE(s.alert_ts, 0) > COALESCE(items.alert_ts, 0)
                                              OR (COALESCE(s.alert_ts, 0) = COALESCE(items.alert_ts, 0) AND s.alerted_price < items.alerted_price))
                                          THEN s.alerted_price ELSE items.alerted_price END
                       FROM {src}.items s WHERE s.spin=items.spin""")
        # Price history: the same stretch extended by several workers keeps its latest end and most checks.
        db.execute(f"""UPDATE runs SET last_ts=MAX(runs.last_ts, r.last_ts), checks=MAX(runs.checks, r.checks)
                       FROM {src}.runs r WHERE r.spin=runs.spin AND r.first_ts=runs.first_ts AND r.price=runs.price""")
        db.execute(f"""INSERT INTO runs SELECT * FROM {src}.runs r WHERE NOT EXISTS (
                       SELECT 1 FROM runs x WHERE x.spin=r.spin AND x.first_ts=r.first_ts AND x.price=r.price)""")
        seeded.append(db.execute(f"SELECT v FROM {src}.meta WHERE k='seeded'").fetchone())
        db.commit()
        db.execute(f"DETACH DATABASE {src}")
    # 17 Dec 2026: kept if ANY worker was seeded. With "every worker", one worker whose download of the shared file
    # failed (so it started empty) made the whole next run silent.
    done = [s[0] for s in seeded if s]
    if done:
        db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('seeded', ?)", (max(done),))
    db.commit()
    stats = {"workers": len(inputs), "items": db.execute("SELECT COUNT(*) FROM items").fetchone()[0],
             "runs": db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], "seeded": bool(done)}
    db.execute("VACUUM")
    db.close()
    return stats


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(merge(sys.argv[1], sys.argv[2:]))
