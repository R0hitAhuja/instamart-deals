"""One Instamart pass for one worker, then exit (a GitHub Actions job runs this once per scheduled run).

The workflow downloads the shared database (the db-backup release's instamart.db) before the pass and merges every
worker's copy back into it afterwards, so a deal alerted by any worker in any earlier run is not sent again.

Usage: python instamart/scan.py [worker_name]
  worker_name  One of the workers in thresholds.json (fresh, grocery, treats, munchies, beverages, personal,
               lifestyle, household, clearance). Each scans the subcategories listed for it, at that subcategory's
               minimum % off. Omit to scan every category on one runner with the old fixed thresholds.
"""
import os
import sys

import instamart
import rules

WORKERS = list(rules.DATA["workers"])


def plan_for(worker: str, client) -> list[dict]:
    """The worker's plan; the catch-all worker also takes any live category that no worker lists."""
    plan = rules.worker_plan(worker)
    if worker == rules.CATCH_ALL:
        live, source = instamart.categories(client)
        known = rules.known_categories()
        extra = [(c, tt) for c, tt in live if rules.norm(c) not in known]
        if extra:
            instamart.slog.info("im_extra_categories", names=[c for c, _ in extra], min_pct=rules.DEFAULT, source=source)
        plan += [{"cat": c, "tt": tt, "subs": {}, "fallback": rules.DEFAULT} for c, tt in extra]
    return plan


def main() -> None:
    worker = sys.argv[1] if len(sys.argv) > 1 else None
    if worker and worker not in WORKERS:
        print(f"Unknown worker '{worker}'. Available: {', '.join(WORKERS)}")
        sys.exit(1)

    label = worker or "all"
    instamart.slog.info("start", worker=label, min_pct=rules.DATA["workers"][worker]["default"] if worker else "mixed",
                        gap_s=instamart.GAP_S, mode=instamart.MODE, where="github", use_browser=instamart.USE_BROWSER)

    # Use Playwright browser client on GitHub, curl_cffi locally
    if instamart.USE_BROWSER:
        client = instamart.BrowserClient(gap_s=instamart.GAP_S)
    else:
        client = instamart.Client(gap_s=instamart.GAP_S)

    db_path = os.getenv("DB_PATH", str(instamart.BASE / "data" / "instamart.db"))
    db = instamart.db_open(db_path)
    try:
        if worker:
            fetch = lambda c, sid, **kw: instamart.fetch_all(c, sid, plan=plan_for(worker, c), **kw)
        else:
            fetch = instamart.fetch_all
        stats = instamart.run_once(db, client=client, fetch=fetch)
    finally:
        client.close()
    db.close()
    print(f"worker={label} items={stats.get('items')} sent={stats.get('sent')} throttled={stats.get('throttled')} "
          f"error={stats.get('error') or '-'}")


if __name__ == "__main__":
    main()
