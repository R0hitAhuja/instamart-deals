"""One Instamart pass, then exit (a GitHub Actions job runs this once per schedule).

The database (data/instamart.db) is restored from and saved to the Actions cache by the workflow, so alerts are not
repeated between runs. Exit code 0 even when Swiggy cuts the pass short: the next scheduled run simply tries again.

Usage: python scan.py [worker_name]
  worker_name  One of the WORKERS keys below. Each worker scans a subset of categories so they can run in parallel
               on separate GitHub Actions runners (each runner = separate IP). Omit to scan all categories on one runner.
"""
import os
import sys
import instamart

WORKERS = {
    "fresh":      [("Fresh Vegetables", "Speciality taxonomy 1"), ("Fresh Fruits", "Speciality taxonomy 1"),
                   ("Dairy, Bread and Eggs", "Speciality taxonomy 1"), ("Meat and Seafood", "Speciality taxonomy 1")],
    "grocery":    [("Atta, Rice and Dal", "taxonomy 5"), ("Masalas", "taxonomy 5"), ("Oils and Ghee", "taxonomy 5"),
                   ("Cereals and Breakfast", "taxonomy 5")],
    "munchies":   [("Chips and Namkeens", "taxonomy 10"), ("Chocolates", "taxonomy 10"),
                   ("Biscuits and Cakes", "taxonomy 10"), ("Dry Fruits and Seeds Mix", "taxonomy 10"),
                   ("Noodles, Pasta, Vermicelli", "taxonomy 10"), ("Frozen Food", "taxonomy 10")],
    "beverages":  [("Cold Drinks and Juices", "taxonomy 10"), ("Ice Creams and Frozen Desserts", "taxonomy 10"),
                   ("Tea, Coffee and Milk drinks", "taxonomy 10"), ("Sauces and Spreads", "taxonomy 10"),
                   ("Sweet Corner", "taxonomy 10"), ("Paan Corner", "taxonomy 10")],
    "personal":   [("Bath and Body", "taxonomy 14"), ("Hair Care", "taxonomy 14"), ("Skincare", "taxonomy 14"),
                   ("Makeup", "taxonomy 14"), ("Feminine Hygiene", "taxonomy 14"), ("Sexual Wellness", "taxonomy 14"),
                   ("Health and Pharma", "taxonomy 14"), ("Baby Care", "taxonomy 14")],
    "household":  [("Home and Kitchen", "IM Meatsy"), ("Cleaners and Repellents", "IM Meatsy"),
                   ("Toys and Stationery", "IM Meatsy"), ("Puja Store", "IM Meatsy")],
    "lifestyle":  [("Electronics and Appliances", "IM Meatsy"), ("Fashion", "IM Meatsy")],
}


def main() -> None:
    worker = sys.argv[1] if len(sys.argv) > 1 else None
    if worker and worker not in WORKERS:
        print(f"Unknown worker '{worker}'. Available: {', '.join(WORKERS)}")
        sys.exit(1)

    cats = WORKERS[worker] if worker else None
    label = worker or "all"
    instamart.slog.info("start", worker=label, categories=len(cats) if cats else "all",
                        alert_pct=instamart.ALERT_PCT, gap_s=instamart.GAP_S, mode=instamart.MODE, where="github",
                        use_browser=instamart.USE_BROWSER)

    # Use Playwright browser client on GitHub, curl_cffi locally
    if instamart.USE_BROWSER:
        client = instamart.BrowserClient(gap_s=instamart.GAP_S)
    else:
        client = instamart.Client(gap_s=instamart.GAP_S)

    db_path = os.getenv("DB_PATH", str(instamart.BASE / "data" / "instamart.db"))
    db = instamart.db_open(db_path)
    try:
        stats = instamart.run_once(db, client=client,
                                   fetch=lambda c, sid, **kw: instamart.fetch_all(c, sid, categories=cats, **kw))
    finally:
        client.close()
    db.close()
    print(f"worker={label} items={stats.get('items')} sent={stats.get('sent')} throttled={stats.get('throttled')} "
          f"error={stats.get('error') or '-'}")


if __name__ == "__main__":
    main()
