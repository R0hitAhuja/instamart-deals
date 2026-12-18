"""Save a signed-in Amazon Now session for the scanner. Run on your own PC.

Opens a Chrome window on Amazon Now with a fresh profile. Sign in (your saved address picks the store), then press
Enter here. The session cookies are saved, including the hidden sign-in ones that document.cookie and the Console
cannot read, and a few test requests check them:
  python amazon/amazon_login.py                                -> to ~/.amazon/cookie.txt (local scans read it)
  python amazon/amazon_login.py --github OWNER/REPO            -> also into that repo's AZ_COOKIE secret (gh CLI)
  python amazon/amazon_login.py --saved --github OWNER/REPO    -> no browser: checks and sends the cookie saved earlier
The cookie values are never printed.
"""
import subprocess
import sys
import tempfile

import amazon


def upload(repo: str, cookie: str) -> None:
    r = subprocess.run(["gh", "secret", "set", "AZ_COOKIE", "-R", repo], input=cookie, text=True, capture_output=True)
    print("GitHub secret AZ_COOKIE " + ("updated." if r.returncode == 0 else f"NOT updated: {r.stderr.strip()[:200]}"))


def check(cookie: str) -> bool:
    """Scanner requests with the saved cookie: is there an Amazon Now store for it, and does a category list
    products there."""
    store = amazon.AmazonNow(cookie=cookie, rps=0)
    try:
        store.find_store()
        prods, _, _ = store.read_category("204924570031")  # Chips & Munchies
    except amazon.Blocked as e:
        print(f"Check failed: {e}. Sign in on the Chrome window before pressing Enter.")
        return False
    finally:
        store.close()
    print(f"Check: Amazon Now has a store for this session; Chips & Munchies lists {len(prods)} products there.")
    if not prods:
        print("  No products: Amazon Now may not deliver to this address.")
        return False
    return True


def main() -> None:
    repo = sys.argv[sys.argv.index("--github") + 1] if "--github" in sys.argv else None
    if "--saved" in sys.argv:
        if not (repo and amazon.COOKIE_FILE.is_file()):
            sys.exit(f"Needs --github OWNER/REPO and a saved cookie at {amazon.COOKIE_FILE}")
        cookie = amazon.COOKIE_FILE.read_text(encoding="utf-8").strip()
        if check(cookie):
            upload(repo, cookie)
        else:
            print("Not sent to GitHub: the check failed. Run without --saved to sign in again.")
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="amazon_login_"), channel="chrome", headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            user_agent=amazon.UA, viewport={"width": 430, "height": 900}, is_mobile=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.amazon.in/tez/browse/home", wait_until="load", timeout=60000)
        input("A Chrome window is open on Amazon Now. Sign in there (your saved address is used).\n"
              "When the page shows your address, come back here and press Enter to save... ")
        cookies = [c for c in ctx.cookies() if (c.get("domain") or "").endswith("amazon.in")]
        ctx.close()

    cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    amazon.COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
    amazon.COOKIE_FILE.write_text(cookie, encoding="utf-8")
    hidden = sorted(c["name"] for c in cookies if c.get("httpOnly"))
    print(f"Saved {len(cookies)} cookies to {amazon.COOKIE_FILE} (hidden ones included: {', '.join(hidden) or 'none'}).")
    if not check(cookie):
        print("Not sent to GitHub: the check failed.")
        return
    if repo:
        upload(repo, cookie)


if __name__ == "__main__":
    main()
