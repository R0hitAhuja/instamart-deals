"""Save a Zepto login for the scanner. Run on your own PC; you sign in yourself.

Opens a Chrome window on zepto.com with a fresh profile. Sign in with your phone number and OTP.
When Zepto shows you as signed in, the login cookies are saved:
  python zepto/zepto_login.py                 -> to ~/.zepto/session.json (local scans read it via ZP_SESSION_FILE)
  python zepto/zepto_login.py --github OWNER/REPO  -> also into that repo's ZP_SESSION secret (via the gh CLI)
  python zepto/zepto_login.py --saved --github OWNER/REPO  -> no sign-in: sends the login saved earlier to the secret
The cookies are never printed. Anyone holding them can use your Zepto account: keep the file private.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SESSION_FILE = Path(os.getenv("ZP_SESSION_FILE") or Path.home() / ".zepto" / "session.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
WAIT_MIN = 10


def signed_in(cookies: list[dict]) -> bool:
    jar = {c["name"]: c["value"] for c in cookies}
    return jar.get("isAuth", "").lower() == "true" and bool(jar.get("user_id"))


def upload(repo: str, blob: str) -> None:
    r = subprocess.run(["gh", "secret", "set", "ZP_SESSION", "-R", repo], input=blob, text=True,
                       capture_output=True)
    print("GitHub secret ZP_SESSION " + ("updated." if r.returncode == 0 else f"NOT updated: {r.stderr.strip()[:200]}"))


def main() -> None:
    repo = sys.argv[sys.argv.index("--github") + 1] if "--github" in sys.argv else None
    if "--saved" in sys.argv:
        # no new sign-in: send the login saved earlier (Zepto renews its 60-minute token from it on each run)
        if not (repo and SESSION_FILE.is_file()):
            sys.exit(f"Needs --github OWNER/REPO and a saved login at {SESSION_FILE}")
        upload(repo, SESSION_FILE.read_text(encoding="utf-8"))
        return
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            tempfile.mkdtemp(prefix="zepto_login_"), channel="chrome", headless=False,
            args=["--disable-blink-features=AutomationControlled"],
            user_agent=UA, viewport={"width": 1280, "height": 860})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.zepto.com", wait_until="load", timeout=60000)
        print(f"A Chrome window is open on zepto.com. Click Login and sign in (waiting up to {WAIT_MIN} min).", flush=True)
        end = time.time() + WAIT_MIN * 60
        while time.time() < end:
            if signed_in(ctx.cookies()):
                break
            page.wait_for_timeout(2000)
        else:
            ctx.close()
            sys.exit("Not signed in within the time limit: nothing saved.")
        page.wait_for_timeout(3000)
        cookies = [c for c in ctx.cookies() if "zepto" in (c.get("domain") or "")]
        ctx.close()

    keep = [{k: c[k] for k in ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite") if k in c}
            for c in cookies if c["name"] != "aws-waf-token"]
    blob = json.dumps(keep, separators=(",", ":"))
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(blob, encoding="utf-8")
    soonest = min((c["expires"] for c in keep if c.get("httpOnly") and c.get("expires", -1) > 0), default=None)
    left = f"{(soonest - time.time()) / 86400:.0f} days" if soonest else "unknown"
    print(f"Signed in. Saved {len(keep)} cookies to {SESSION_FILE} (login cookies expire in about {left}).")
    for c in keep:
        if c.get("httpOnly"):
            days = f"{(c['expires'] - time.time()) / 86400:.1f} days" if c.get("expires", -1) > 0 else "browser session"
            print(f"  hidden cookie {c['name']}: {days}")
    if repo:
        upload(repo, blob)


if __name__ == "__main__":
    main()
