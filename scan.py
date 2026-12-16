"""One Instamart pass, then exit (a GitHub Actions job runs this once per schedule).

The database (data/instamart.db) is restored from and saved to the Actions cache by the workflow, so alerts are not
repeated between runs. Exit code 0 even when Swiggy cuts the pass short: the next scheduled run simply tries again.
"""
import instamart


def main() -> None:
    instamart.slog.info("start", alert_pct=instamart.ALERT_PCT, pages=instamart.PAGES, gap_s=instamart.GAP_S,
                        mode=instamart.MODE, where="github")
    db = instamart.db_open()
    stats = instamart.run_once(db)
    db.close()
    print(f"items={stats.get('items')} sent={stats.get('sent')} throttled={stats.get('throttled')} "
          f"error={stats.get('error') or '-'}")


if __name__ == "__main__":
    main()
