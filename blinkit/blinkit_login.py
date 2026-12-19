"""Save a signed-in Blinkit session for the scanner. Run on your own PC.

Opens a Chrome window on blinkit.com with a fresh profile. Sign in and set your delivery address,
then press Enter here. The session cookies are saved (never printed) to ~/.blinkit/cookie.txt, and
a single test request checks whether plain HTTP accepts them:
  python blinkit/blinkit_login.py                                -> saves to ~/.blinkit/cookie.txt
  python blinkit/blinkit_login.py --github OWNER/REPO            -> also sets BLINKIT_COOKIE secret (gh CLI)
  python blinkit/blinkit_login.py --saved --github OWNER/REPO    -> checks and uploads the saved cookie
"""
import os
import subprocess
import sys
import tempfile

import blinkit


def upload(repo: str, cookie: str) -> None:
    r = subprocess.run(["gh", "secret", "set", "BLINKIT_COOKIE", "-R", repo],
                       input=cookie, text=True, capture_output=True)
    print("GitHub secret BLINKIT_COOKIE " + ("updated." if r.returncode == 0 else f"NOT updated: {r.stderr.strip()[:200]}"))


def check(cookie: str) -> bool:
    blinkit.load_dotenv()
    lat, lon = blinkit.location()
    if not (lat and lon):
        lat, lon = "12.9716", "77.5946"
        print("Note: BLINKIT_LAT/BLINKIT_LON not set; testing connectivity with default Bengaluru coords.")
    c = blinkit.BlinkitClient(lat, lon, cookie=cookie, gap_s=0)
    try:
        items = c.search_category("dairy", page=0)
    except blinkit.Blocked as e:
        print(f"Check failed: {e}. Plain HTTP was still blocked by Blinkit.")
        return False
    finally:
        c.close()
    print(f"Check: Blinkit returned {len(items)} item(s) for 'dairy'.")
    return bool(items)


def main() -> None:
    repo = sys.argv[sys.argv.index("--github") + 1] if "--github" in sys.argv else None
    cookie_file = blinkit.cookie_file()
    if "--saved" in sys.argv:
        if not (repo and cookie_file.is_file()):
            sys.exit(f"Needs --github OWNER/REPO and a saved cookie at {cookie_file}")
        cookie = cookie_file.read_text(encoding="utf-8").strip()
        if check(cookie):
            upload(repo, cookie)
        else:
            print("Not sent to GitHub: check failed.")
        return

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="blinkit_login_"), channel="chrome", headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            user_agent=blinkit.UA, viewport={"width": 1280, "height": 860})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(blinkit.ORIGIN, wait_until="domcontentloaded", timeout=60000)
        input("A Chrome window is open on blinkit.com. Sign in and set your delivery address there.\n"
              "When Blinkit shows your location, come back here and press Enter to save... ")
        cookies = [c for c in ctx.cookies() if "blinkit" in (c.get("domain") or "")]
        ctx.close()

    if not cookies:
        sys.exit("No Blinkit cookies found: nothing saved.")
    cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    cookie_file.write_text(cookie, encoding="utf-8")
    hidden = sorted(c["name"] for c in cookies if c.get("httpOnly"))
    print(f"Saved {len(cookies)} cookies to {cookie_file} (hidden ones included: {', '.join(hidden) or 'none'}).")
    if not check(cookie):
        print("Cookie saved locally, not sent to GitHub (plain HTTP check failed).")
        return
    if repo:
        upload(repo, cookie)


if __name__ == "__main__":
    main()
