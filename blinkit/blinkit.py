"""Blinkit local deals scanner.

Built for local runs first (Blinkit sits behind Cloudflare, so datacenter CI IPs often get 403).
Uses Blinkit's web search layout endpoint (modeled on MIT-licensed jairaj26/blinkit-deals):
  POST https://blinkit.com/v1/layout/search?q=<category>&...&sort=discount_desc
Plain httpx (no browser required). Reads BLINKIT_LAT/BLINKIT_LON (or IM_LAT/IM_LNG), optional
BLINKIT_COOKIE, and IN_TELEGRAM_BOT_TOKEN/IN_TELEGRAM_CHAT_ID from env or repo .env.

Never logs cookies, tokens, or exact coordinates.
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse as up
from pathlib import Path

import httpx

BASE = Path(__file__).resolve().parent.parent  # repo root
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE / "shared"))
import logger as slog  # noqa: E402

MODE = os.getenv("BL_MODE", "log")
USE_BROWSER = os.getenv("BL_USE_BROWSER", "true").lower() in ("true", "1", "yes")
GAP_S = float(os.getenv("BL_GAP_S", "1.2"))
PAGES = int(os.getenv("BL_MAX_PAGES", os.getenv("BL_PAGES", "10")))
STOP_MARGIN = float(os.getenv("BL_STOP_MARGIN", "5"))
PAGE_LIMIT = int(os.getenv("BL_LIMIT", "15"))
DROP_AGAIN_PCT = float(os.getenv("BL_DROP_AGAIN_PCT", "5"))
MAX_PRICE = float(os.getenv("BL_MAX_PRICE", "0"))
HISTORY_DAYS = 30
MAX_THROTTLE_STREAK = 5
BACKOFF_S = (5, 15, 30, 60, 120)
DB_PATH = str(BASE / "data" / "blinkit.db")
ORIGIN = "https://blinkit.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

TRINKET_RE = re.compile(
    r"\b(?:bracelets?|anklets?|diyas?|pooja|puja|rakhi|earrings?|jhumkas?|nose\s*rings?|necklace|pendant|bangle|keychains?|"
    r"cables?|mouse\s*pads?|agarbatti|incense|camphor|havan|dhoop|batti)\b", re.I)
STRING_LIGHTS_RE = re.compile(r"\bstring\s+(?:fairy\s+)?lights?\b|\bfairy\s+lights?\b", re.I)
BEDDING_RE = re.compile(r"\bbed\s*sheets?\b", re.I)
_LIGHTING = re.compile(
    r"\b(?:bulb|bulbs|batten|battens|tubelight|tube\s*light|b22|e27|e14|cfl|night\s*lamp|led\s*light|"
    r"spot\s*light|downlight|string\s*light|fairy\s*light|strip\s*light|rope\s*light)\b", re.I)


def load_dotenv(path: Path | None = None) -> None:
    """Populate os.environ from repo .env without overriding already-set variables."""
    p = path or (BASE / ".env")
    if not p.is_file():
        return
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except OSError:
        pass


def location() -> tuple[str, str]:
    lat = (os.getenv("BLINKIT_LAT") or os.getenv("IM_LAT") or "").strip()
    lon = (os.getenv("BLINKIT_LON") or os.getenv("IM_LNG") or "").strip()
    return lat, lon


def cookie_file() -> Path:
    return Path(os.getenv("BLINKIT_COOKIE_FILE") or Path.home() / ".blinkit" / "cookie.txt")


def load_cookie() -> str:
    """Read BLINKIT_COOKIE from env, else lazily from ~/.blinkit/cookie.txt (never at import time)."""
    ck = os.getenv("BLINKIT_COOKIE", "").strip()
    if ck:
        return ck
    p = cookie_file()
    try:
        return p.read_text(encoding="utf-8").strip() if p.is_file() else ""
    except OSError:
        return ""


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _pattern(key: str) -> re.Pattern:
    p = re.escape(key.strip().lower())
    p = p.replace(r"\@", r"[\s@]+").replace(r"\-", r"[\s\-]+").replace(r"\&", r"(?:&|and)").replace(r"\ ", r"[\s\-_]+")
    return re.compile(rf"(^|[^a-zA-Z0-9]){p}([^a-zA-Z0-9]|$)", re.I)


def _load_thresholds():
    cats, default, flash, trinket_max, brands, brand_caps, collections = {}, 70.0, 5.0, 15.0, {}, {}, []
    try:
        b = json.loads((HERE / "blinkit_thresholds.json").read_text(encoding="utf-8"))
        default = float(b.get("default", 70))
        flash = float(b.get("flash_price", 5))
        trinket_max = float(b.get("trinket_max_price", 15))
        cats = {k.strip().lower(): float(v) for k, v in b.get("categories", {}).items() if k.strip()}
        collections = list(b.get("collections", []))
        for k, v in b.get("brands", {}).items():
            if k.strip():
                brands[k.strip()] = max(float(v), brands.get(k.strip(), 0.0))
    except (OSError, ValueError):
        slog.warn("bl_thresholds_missing", why="using defaults")
    try:
        im = json.loads((BASE / "instamart" / "thresholds.json").read_text(encoding="utf-8"))
        for k, v in im.get("brands", {}).items():
            if k.strip():
                brands[k.strip()] = max(float(v), brands.get(k.strip(), 0.0))
        for k, v in im.get("brand_max_prices", {}).items():
            if k.strip():
                brand_caps[k.strip()] = float(v)
    except (OSError, ValueError):
        pass
    compiled_brands = sorted(((k, v, _pattern(k)) for k, v in brands.items()), key=lambda x: -len(x[0]))
    compiled_caps = [(k, v, _pattern(k)) for k, v in brand_caps.items()]
    return cats, default, flash, trinket_max, compiled_brands, compiled_caps, collections


CAT_PCT, DEFAULT_PCT, FLASH_PRICE, TRINKET_MAX_PRICE, _BRANDS, _CAPS, COLLECTIONS = _load_thresholds()
CATEGORIES = list(CAT_PCT)


class Blocked(Exception):
    """Cloudflare 403, HTML challenge, or repeated 429/5xx."""


def _tx(v) -> str:
    if isinstance(v, dict):
        return str(v.get("text") or "")
    return str(v) if v is not None else ""


def _to_num(s) -> float:
    val = _tx(s).replace(",", "")
    m = re.search(r"(-?\d+(?:\.\d+)?)", val)
    return float(m.group(1)) if m else 0.0


def parse_items(data, cat: str = "", sub: str = "") -> list[dict]:
    """Recursively extract Blinkit product items from a search or listing_widgets JSON reply."""
    out: list[dict] = []
    seen: set[str] = set()

    def walk(node):
        if not node:
            return
        if isinstance(node, list):
            for n in node:
                walk(n)
            return
        if not isinstance(node, dict):
            return
        d = node.get("data")
        if isinstance(d, dict):
            ci = ((d.get("atc_action") or {}).get("add_to_cart") or {}).get("cart_item") or {}
            name = (_tx(d.get("name")) or _tx(ci.get("display_name")) or _tx(ci.get("product_name"))).strip()
            price = _to_num(d.get("normal_price")) or _to_num(ci.get("price"))
            mrp = _to_num(d.get("mrp")) or _to_num(ci.get("mrp"))
            if name and price > 0:
                if mrp <= 0 or mrp < price:
                    mrp = price
                disc = round((mrp - price) / mrp * 100) if mrp > price else 0
                pid = str(d.get("product_id") or ci.get("product_id") or "").strip()
                key = pid or _norm(name)
                if key and key not in seen:
                    seen.add(key)
                    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"
                    url = f"{ORIGIN}/prn/{slug}/prid/{pid}" if pid else f"{ORIGIN}/s/?q={up.quote(name)}"
                    brand = _tx(d.get("brand_name") or d.get("brand") or ci.get("brand")).strip()
                    qty = _tx(d.get("unit") or d.get("variant") or ci.get("unit")).strip()
                    state = str(d.get("product_state") or ci.get("product_state") or "").strip().lower()
                    bad_state = bool(state) and state != "available"
                    sold_out = (bool(d.get("is_sold_out")) or ci.get("inventory") == 0
                                or d.get("inventory") == 0 or bad_state)
                    out.append({
                        "id": key, "pid": pid, "name": name, "brand": brand, "qty": qty,
                        "cat": cat, "sub": sub, "price": price, "mrp": mrp, "discount": disc,
                        "outOfStock": sold_out, "url": url,
                    })
        for v in node.values():
            walk(v)

    walk(data.get("response", data) if isinstance(data, dict) else data)
    return out


class BlinkitClient:
    """Plain httpx client for Blinkit's web search layout endpoint."""

    def __init__(self, lat: str, lon: str, cookie: str = "", gap_s: float = GAP_S, sleep=time.sleep):
        self.lat, self.lon, self.cookie, self.gap, self.sleep = str(lat), str(lon), cookie.strip(), gap_s, sleep
        self.requests = self.throttled = self._streak = 0
        self._last = 0.0
        headers = {
            "content-type": "application/json",
            "accept": "*/*",
            "accept-language": "en-IN,en-US;q=0.9,en;q=0.8",
            "app_client": "consumer_web",
            "lat": self.lat,
            "lon": self.lon,
            "origin": ORIGIN,
            "referer": ORIGIN + "/",
            "user-agent": UA,
        }
        if self.cookie:
            headers["cookie"] = self.cookie
        self._c = httpx.Client(headers=headers, timeout=15)

    def close(self) -> None:
        self._c.close()

    def _pace(self) -> None:
        wait = self._last + self.gap - time.time()
        if wait > 0:
            self.sleep(wait)
        self._last = time.time()

    def _collection_req(self, uuid: str, group_id: str, page: int, limit: int):
        offset = page * limit
        url = (f"{ORIGIN}/v1/layout/listing_widgets?collection_uuid={up.quote(uuid)}"
               f"&collection_group_id={up.quote(group_id)}&sort=discount_desc")
        body = {
            "offset": str(offset), "limit": str(limit), "collection_filters": "[]",
            "collection_group_id": group_id,
            "collection_properties": json.dumps([{"id": 4179, "name": "NEXT_PRODUCT_RECOMMENDATION", "value": "true"}]),
            "collection_uuid": uuid, "exclude_combos": "false",
            "last_snippet_type": "product_card_snippet_type_2", "last_widget_type": "product_container",
            "oos_visibility": "false", "page_index": str(page), "products": "[]",
            "total_entities_processed": str(offset), "total_pagination_items": str(limit * 200),
            "applied_filters": None, "sort": "discount_desc",
        }
        return url, body

    def _post(self, url: str, body: dict, label: str, cat: str, sub: str = "") -> list[dict]:
        for attempt in range(MAX_THROTTLE_STREAK + 1):
            self._pace()
            self.requests += 1
            try:
                r = self._c.post(url, json=body)
            except httpx.HTTPError as e:
                slog.warn("bl_http_error", query=label, error=type(e).__name__)
                if attempt >= 2:
                    return []
                self.sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
                continue
            if r.status_code == 403 or r.status_code == 202:
                raise Blocked(f"http {r.status_code} (Cloudflare/WAF block)")
            if r.status_code == 429 or r.status_code >= 500:
                self.throttled += 1
                self._streak += 1
                if self._streak >= MAX_THROTTLE_STREAK:
                    raise Blocked(f"throttled {self._streak} times in a row (http {r.status_code})")
                wait = BACKOFF_S[min(self._streak - 1, len(BACKOFF_S) - 1)]
                slog.warn("bl_throttled", query=label, status=r.status_code, wait_s=wait)
                self.sleep(wait)
                continue
            self._streak = 0
            if r.status_code != 200:
                slog.warn("bl_http", query=label, status=r.status_code)
                return []
            try:
                data = r.json()
            except ValueError:
                raise Blocked("non-JSON reply (possible bot check)")
            return parse_items(data, cat=cat, sub=sub)
        return []

    def search_category(self, query: str, page: int = 0, limit: int = PAGE_LIMIT) -> list[dict]:
        offset = page * limit
        url = (f"{ORIGIN}/v1/layout/search?q={up.quote(query)}&search_type=type_to_search"
               f"&page_index={page}&offset={offset}&limit={limit}&oos_visibility=false&sort=discount_desc")
        body = {
            "query": query, "q": query, "search_query": query,
            "page_index": page, "offset": offset, "limit": limit,
            "oos_visibility": "false", "sort": "discount_desc",
        }
        return self._post(url, body, label=query, cat=query)

    def fetch_collection(self, uuid: str, group_id: str, cat: str, sub: str = "", page: int = 0, limit: int = PAGE_LIMIT) -> list[dict]:
        url, body = self._collection_req(uuid, group_id, page, limit)
        return self._post(url, body, label=f"{cat}/{sub}:{group_id}", cat=cat, sub=sub)


_STALE_CF_COOKIES = {"cf_clearance", "__cf_bm", "_cfuvid", "gr_1_lat", "gr_1_lon", "gr_1_locality", "gr_1_landmark", "city"}

_BROWSER_FETCH_JS = """
async ([url, bodyObj, latStr, lonStr]) => {
    try {
        const res = await fetch(url, {
            method: 'POST',
            headers: {
                'content-type': 'application/json',
                'accept': '*/*',
                'app_client': 'consumer_web',
                'lat': latStr,
                'lon': lonStr
            },
            body: JSON.stringify(bodyObj),
            credentials: 'include'
        });
        const text = await res.text();
        return { ok: true, status: res.status, text };
    } catch (e) {
        return { ok: false, status: 0, text: e.message || String(e) };
    }
}
"""


def parse_cookie_header(raw: str) -> list[dict]:
    """Parse 'k=v; k2=v2' into Playwright cookie dicts, stripping stale Cloudflare and location cookies."""
    out = []
    for part in (raw or "").split(";"):
        k, sep, v = part.strip().partition("=")
        k, v = k.strip(), v.strip()
        if sep and k and k not in _STALE_CF_COOKIES:
            out.append({"name": k, "value": v, "domain": ".blinkit.com", "path": "/"})
    return out


class BlinkitBrowserClient:
    """Playwright-backed client matching instamart.BrowserClient: opens blinkit.com once and runs
    POST /v1/layout/search via page.evaluate(fetch) with credentials:'include' (no login required)."""

    def __init__(self, lat: str, lon: str, cookie: str = "", gap_s: float = GAP_S, sleep=time.sleep):
        self.lat, self.lon, self.cookie, self.gap, self.sleep = str(lat), str(lon), cookie.strip(), gap_s, sleep
        self.requests = self.throttled = self._streak = 0
        self._last = 0.0
        self._pw = self._browser = self._page = None

    def _ensure_browser(self) -> None:
        if self._page is not None:
            return
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(
                channel="chrome", headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
        except Exception:
            self._browser = self._pw.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"])
        ctx = self._browser.new_context(
            user_agent=UA, viewport={"width": 1280, "height": 960},
            geolocation={"latitude": float(self.lat), "longitude": float(self.lon)},
            permissions=["geolocation"])
        cookies = parse_cookie_header(self.cookie)
        names = {c["name"] for c in cookies}
        if "gr_1_lat" not in names:
            cookies.append({"name": "gr_1_lat", "value": self.lat, "domain": ".blinkit.com", "path": "/"})
        if "gr_1_lon" not in names:
            cookies.append({"name": "gr_1_lon", "value": self.lon, "domain": ".blinkit.com", "path": "/"})
        ctx.add_cookies(cookies)
        self._page = ctx.new_page()
        slog.info("bl_browser_navigating", url=ORIGIN)
        resp = self._page.goto(ORIGIN, wait_until="domcontentloaded", timeout=45000)
        status = resp.status if resp else None
        slog.info("bl_browser_loaded", status=status)
        if status == 403:
            raise Blocked("http 403 on blinkit.com home page (Cloudflare/WAF block)")
        self.sleep(3)

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._page = self._browser = self._pw = None

    def _pace(self) -> None:
        wait = self._last + self.gap - time.time()
        if wait > 0:
            self.sleep(wait)
        self._last = time.time()

    def discover_categories(self) -> list[dict]:
        """Discover all live Blinkit categories/subcategories from https://blinkit.com/categories."""
        self._ensure_browser()
        self._page.goto(f"{ORIGIN}/categories", wait_until="domcontentloaded", timeout=30000)
        self.sleep(3)
        links = self._page.evaluate(
            """() => Array.from(document.querySelectorAll('a[href*="collection_uuid="]'))
                .map(a => ({href: a.getAttribute('href'), text: (a.innerText || '').trim()}))""")
        out, seen_keys = [], set()
        for l in links or []:
            href = l.get("href") or ""
            m = re.search(r"/dc/([^/]+)/([^/?]+)/", href)
            q = up.parse_qs(up.urlsplit(href).query)
            uuid = (q.get("collection_uuid") or [""])[0]
            gid = (q.get("collection_group_id") or [""])[0]
            if m and uuid and gid and (uuid, gid) not in seen_keys:
                seen_keys.add((uuid, gid))
                out.append({"cat": m.group(1), "sub": m.group(2), "uuid": uuid, "group_id": gid,
                            "label": l.get("text") or m.group(2)})
        slog.info("bl_discovered", subcategories=len(out),
                  categories=len({x["cat"] for x in out}))
        return out

    def _post(self, url: str, body: dict, label: str, cat: str, sub: str = "") -> list[dict]:
        self._ensure_browser()
        for attempt in range(MAX_THROTTLE_STREAK + 1):
            self._pace()
            self.requests += 1
            try:
                res = self._page.evaluate(_BROWSER_FETCH_JS, [url, body, self.lat, self.lon])
            except Exception as e:
                slog.warn("bl_browser_error", query=label, error=type(e).__name__)
                if attempt >= 2:
                    return []
                self.sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
                continue
            if not res or not res.get("ok"):
                slog.warn("bl_fetch_error", query=label, error=(res or {}).get("text", "unknown")[:120])
                if attempt >= 2:
                    return []
                self.sleep(BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)])
                continue
            status = res.get("status", 0)
            text = res.get("text", "")
            if status in (403, 202):
                raise Blocked(f"http {status} (Cloudflare/WAF block in browser)")
            if status == 429 or status >= 500:
                self.throttled += 1
                self._streak += 1
                if self._streak >= MAX_THROTTLE_STREAK:
                    raise Blocked(f"throttled {self._streak} times in a row (http {status})")
                wait = BACKOFF_S[min(self._streak - 1, len(BACKOFF_S) - 1)]
                slog.warn("bl_throttled", query=label, status=status, wait_s=wait)
                self.sleep(wait)
                continue
            self._streak = 0
            if status != 200:
                slog.warn("bl_http", query=label, status=status)
                return []
            try:
                return parse_items(json.loads(text), cat=cat, sub=sub)
            except ValueError:
                raise Blocked("non-JSON reply in browser (possible bot check)")
        return []

    def search_category(self, query: str, page: int = 0, limit: int = PAGE_LIMIT) -> list[dict]:
        offset = page * limit
        url = (f"{ORIGIN}/v1/layout/search?q={up.quote(query)}&search_type=type_to_search"
               f"&page_index={page}&offset={offset}&limit={limit}&oos_visibility=false&sort=discount_desc")
        body = {
            "query": query, "q": query, "search_query": query,
            "page_index": page, "offset": offset, "limit": limit,
            "oos_visibility": "false", "sort": "discount_desc",
        }
        return self._post(url, body, label=query, cat=query)

    def fetch_collection(self, uuid: str, group_id: str, cat: str, sub: str = "", page: int = 0, limit: int = PAGE_LIMIT) -> list[dict]:
        offset = page * limit
        url = (f"{ORIGIN}/v1/layout/listing_widgets?collection_uuid={up.quote(uuid)}"
               f"&collection_group_id={up.quote(group_id)}&sort=discount_desc")
        body = {
            "offset": str(offset), "limit": str(limit), "collection_filters": "[]",
            "collection_group_id": group_id,
            "collection_properties": json.dumps([{"id": 4179, "name": "NEXT_PRODUCT_RECOMMENDATION", "value": "true"}]),
            "collection_uuid": uuid, "exclude_combos": "false",
            "last_snippet_type": "product_card_snippet_type_2", "last_widget_type": "product_container",
            "oos_visibility": "false", "page_index": str(page), "products": "[]",
            "total_entities_processed": str(offset), "total_pagination_items": str(limit * 200),
            "applied_filters": None, "sort": "discount_desc",
        }
        return self._post(url, body, label=f"{cat}/{sub}:{group_id}", cat=cat, sub=sub)


def _brand_hit(key: str, pat: re.Pattern, brand: str, name: str) -> bool:
    if brand and brand.lower() == key.lower():
        return True
    return bool(pat.search(brand) or pat.search(name))


def brand_threshold(item: dict) -> tuple[str, float] | None:
    brand = (item.get("brand") or "").strip().lower()
    name = (item.get("name") or "").strip().lower()
    cat = (item.get("cat") or "").strip().lower()
    for key, thr, pat in _BRANDS:
        k = key.lower()
        if k == "capsicum" and (any(w in cat for w in ("vegetable", "produce", "fresh"))
                                or re.search(r"\b(?:green|red|yellow)\s+capsicum\b|\bshimla\s*mirch\b", name)):
            continue
        if k == "ant":
            if (re.search(r"\b(?:pest|insect|cockroach|roach|mosquito|bug|termite|lizard|rat|rodent)\b", name)
                    or re.search(r"\bant\s*(?:&|\band\b)?\s*.*?(?:killer|repellent|spray|chalk|bait|trap|powder)\b", name)
                    or "clean" in cat):
                continue
            if not (brand == "ant" or brand.startswith("ant ") or re.search(r"\bant\b", name)):
                continue
        if k == "noise" and brand != "noise" and re.search(
                r"\b(?:active\s+noise|noise\s+(?:cancellation|cancelling|reduction|isolation|maker))\b", name):
            continue
        if k == "plush" and brand != "plush" and re.search(
                r"\b(?:toy|toys|teddy|bear|cushion|pillow|blanket|velvet|fleece|plushie)\b", name):
            continue
        if k in ("philips", "bajaj", "syska", "havells", "wipro") and not _LIGHTING.search(name):
            continue
        if _brand_hit(key, pat, brand, name):
            return key, thr
    return None


def brand_price_cap(item: dict) -> tuple[str, float] | None:
    brand = (item.get("brand") or "").strip().lower()
    name = (item.get("name") or "").strip().lower()
    for key, cap, pat in _CAPS:
        if _brand_hit(key, pat, brand, name):
            return key, cap
    return None


def needed_pct(item: dict) -> float:
    need = CAT_PCT.get((item.get("cat") or "").strip().lower(), DEFAULT_PCT)
    b = brand_threshold(item)
    if b:
        need = max(need, b[1])
    name = item.get("name") or ""
    if STRING_LIGHTS_RE.search(name):
        need = max(need, 96.0)
    if BEDDING_RE.search(name):
        need = max(need, 90.0)
    return need


def is_deal(item: dict) -> bool:
    if item.get("outOfStock") or item["price"] <= 0:
        return False
    cap = brand_price_cap(item)
    if cap and item["price"] > cap[1]:
        return False
    if item["price"] <= FLASH_PRICE:
        return True
    if TRINKET_RE.search(item.get("name") or "") and item["price"] > TRINKET_MAX_PRICE:
        return False
    if MAX_PRICE > 0 and item["price"] > MAX_PRICE:
        return False
    return item["discount"] >= needed_pct(item)


def db_open(path: str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS items (
        id TEXT PRIMARY KEY, pid TEXT, name TEXT, brand TEXT, qty TEXT, cat TEXT, sub TEXT,
        price REAL, mrp REAL, pct REAL, in_stock INTEGER, url TEXT,
        first_seen REAL, last_seen REAL, alerted_price REAL, alert_ts REAL)""")
    if "sub" not in {r[1] for r in db.execute("PRAGMA table_info(items)")}:
        db.execute("ALTER TABLE items ADD COLUMN sub TEXT")
    db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT, price REAL, first_ts REAL, last_ts REAL, checks INTEGER)")
    db.execute("CREATE INDEX IF NOT EXISTS runs_id ON runs (id, last_ts)")
    db.commit()
    return db


def _ago(seconds: float) -> str:
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def _rs(x: float) -> str:
    return f"{x:,.0f}" if x == int(x) else f"{x:,.2f}"


def record_price(db: sqlite3.Connection, pid: str, price: float, now: float) -> None:
    row = db.execute("SELECT rowid, price FROM runs WHERE id=? ORDER BY last_ts DESC LIMIT 1", (pid,)).fetchone()
    if row and abs(row[1] - price) < 0.005:
        db.execute("UPDATE runs SET last_ts=?, checks=checks+1 WHERE rowid=?", (now, row[0]))
    else:
        db.execute("INSERT INTO runs VALUES (?,?,?,?,1)", (pid, price, now, now))


def prune_history(db: sqlite3.Connection, now: float) -> None:
    db.execute("DELETE FROM runs WHERE last_ts < ?", (now - HISTORY_DAYS * 86400,))


def history_line(db: sqlite3.Connection, pid: str, now: float, current: float, runs: int = 4) -> str:
    rows = db.execute("SELECT price, first_ts, last_ts, checks FROM runs WHERE id=? AND last_ts>=? AND last_ts<? "
                      "ORDER BY last_ts", (pid, now - HISTORY_DAYS * 86400, now)).fetchall()
    if not rows:
        return ""
    steps = [[p, a, b] for p, a, b, _ in rows]
    prices = [p for p, *_ in rows]
    tail = f"{HISTORY_DAYS}d low {_rs(min(prices))} / high {_rs(max(prices))} ({sum(r[3] for r in rows)} checks)"
    if abs(steps[-1][0] - current) < 0.005:
        since = steps.pop()[1]
        head = f"Same price since {_ago(now - since)}" + ("" if steps else " (all checks)")
        if not steps:
            return f"{head} | {tail}"
        prev = ", ".join(f"{_rs(p)} (until {_ago(now - b)})" for p, _, b in reversed(steps[-(runs - 1):]))
        return f"{head} · before: {prev} | {tail}"
    prev = ", ".join(f"{_rs(p)} (until {_ago(now - b)})" for p, _, b in reversed(steps[-runs:]))
    return f"Previous: {prev} | {tail}"


def seeded(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM meta WHERE k='seeded'").fetchone() is not None


def should_alert(db: sqlite3.Connection, item: dict) -> bool:
    """Alert once per product, again when DROP_AGAIN_PCT cheaper, or when the deal ended (seen DROP_AGAIN_PCT
    above alerted_price after alert_ts) and returned at or below alerted_price."""
    if not is_deal(item):
        return False
    row = db.execute("SELECT alerted_price, alert_ts FROM items WHERE id=?", (item["id"],)).fetchone()
    if not row or row[0] is None:
        return True
    cut = 1 - DROP_AGAIN_PCT / 100
    if item["price"] <= row[0] * cut:
        return True
    if item["price"] > row[0] + 0.005:
        return False
    return db.execute("SELECT 1 FROM runs WHERE id=? AND last_ts>? AND price>=? LIMIT 1",
                      (item["id"], row[1] or 0, row[0] * (1 + DROP_AGAIN_PCT / 100))).fetchone() is not None


def record(db: sqlite3.Connection, item: dict, now: float) -> None:
    db.execute("""INSERT INTO items (id, pid, name, brand, qty, cat, sub, price, mrp, pct, in_stock, url, first_seen, last_seen)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(id) DO UPDATE SET pid=excluded.pid, name=excluded.name, brand=excluded.brand,
                  qty=excluded.qty, cat=excluded.cat, sub=excluded.sub, price=excluded.price, mrp=excluded.mrp,
                  pct=excluded.pct, in_stock=excluded.in_stock, url=excluded.url, last_seen=excluded.last_seen""",
               (item["id"], item.get("pid", ""), item["name"], item.get("brand", ""), item.get("qty", ""),
                item.get("cat", ""), item.get("sub", ""), item["price"], item["mrp"], item["discount"],
                int(not item.get("outOfStock", False)), item.get("url", ""), now, now))


def mark_alerted(db: sqlite3.Connection, item: dict, now: float) -> None:
    db.execute("UPDATE items SET alerted_price=?, alert_ts=? WHERE id=?", (item["price"], now, item["id"]))


def message(item: dict, history: str = "") -> str:
    brand = item.get("brand") or item["name"].split()[0]
    name = item["name"] + (f" [ {item['qty']} ]" if item.get("qty") else "")
    where = f"{item.get('cat')} / {item.get('sub')}" if item.get("sub") else (item.get("cat") or "?")
    lines = [
        f"{brand}|PRICE- {_rs(item['price'])}|MRP- {_rs(item['mrp'])}",
        "",
        f"{item['discount']}% Off: {name}",
        "",
    ]
    if history:
        lines += [history, ""]
    lines += [f"Blinkit ({where})"]
    if item.get("url"):
        lines += ["", item["url"]]
    return "\n".join(lines)


def send_telegram(text: str) -> bool:
    import telegram_keys
    tok, chat, _ = telegram_keys.telegram_target(telegram_keys.env_file())
    if MODE != "send" or not (tok and chat):
        slog.info("bl_telegram_off", mode=MODE, configured=bool(tok and chat), text=text[:300])
        return MODE != "send"
    for attempt in range(2):
        try:
            r = httpx.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                           json={"chat_id": chat, "text": text, "disable_web_page_preview": False}, timeout=15)
            if r.status_code == 200:
                return True
            slog.warn("bl_telegram_error", status=r.status_code, reply=r.text[:200])
            if r.status_code != 429 and r.status_code < 500:
                return False
        except Exception as e:
            slog.warn("bl_telegram_error", error=type(e).__name__)
        if attempt == 0:
            time.sleep(5)
    return False


def run_once(db: sqlite3.Connection, client: BlinkitClient | None = None, send=send_telegram,
             only: list[str] | None = None) -> dict:
    """One local Blinkit pass across all categories (or `only`). Dry run (MODE != 'send') never marks or seeds."""
    t0 = time.time()
    stats = {"items": 0, "in_stock": 0, "deals": 0, "sent": 0, "silent": 0, "errors": 0,
             "categories": 0, "blocked": False}
    if client is None:
        lat, lon = location()
        if not (lat and lon):
            slog.error("bl_no_location", why="set BLINKIT_LAT/BLINKIT_LON (or IM_LAT/IM_LNG)")
            stats["errors"] += 1
            return stats
        cls = BlinkitBrowserClient if USE_BROWSER else BlinkitClient
        client = cls(lat, lon, cookie=load_cookie(), gap_s=GAP_S)
    cats = [c.strip() for c in only if c.strip()] if only else list(CATEGORIES)
    is_seeded = seeded(db)
    silent = not is_seeded and MODE == "send"
    if silent:
        slog.info("bl_silent_pass", why="first live pass records current deals without sending")
    elif MODE != "send":
        slog.info("bl_dry_run", why="alerts are listed as bl_deal; nothing is sent, marked, or seeded")

    prune_history(db, t0)
    seen: set[str] = set()

    def process_items(cat: str, cat_items: list[dict]) -> int:
        cat_deals = 0
        for it in cat_items:
            if it["id"] in seen:
                continue
            seen.add(it["id"])
            now = time.time()
            stats["items"] += 1
            stats["in_stock"] += not it["outOfStock"]
            alert = should_alert(db, it)
            history = history_line(db, it["id"], now, it["price"]) if (alert and not silent) else ""
            record(db, it, now)
            record_price(db, it["id"], it["price"], now)
            if alert and silent:
                stats["silent"] += 1
                mark_alerted(db, it, now)
            elif alert:
                cat_deals += 1
                stats["deals"] += 1
                slog.info("bl_deal", pct=it["discount"], need=needed_pct(it), price=it["price"], mrp=it["mrp"],
                          cat=cat, brand=it["brand"], title=it["name"][:80], url=it["url"])
                if send(message(it, history)):
                    if MODE == "send":
                        mark_alerted(db, it, now)
                    stats["sent"] += 1
                else:
                    stats["errors"] += 1
        return cat_deals

    def scan_paged(cat: str, fetch_page) -> tuple[int, int, int]:
        """Page sorted by discount_desc until empty, no new items, or best discount < bar - STOP_MARGIN."""
        cat_items: list[dict] = []
        page_seen: set[str] = set()
        line = CAT_PCT.get(cat.strip().lower(), DEFAULT_PCT)
        pages_read = 0
        for page in range(PAGES):
            got = fetch_page(page)
            if not got:
                break
            pages_read += 1
            fresh = [it for it in got if it["id"] not in page_seen]
            if not fresh:
                break
            for it in fresh:
                page_seen.add(it["id"])
            cat_items += fresh
            if max(it["discount"] for it in fresh) < line - STOP_MARGIN:
                break
        deals = process_items(cat, cat_items)
        db.commit()
        return len(cat_items), pages_read, deals

    try:
        # 1. Discover the full live /categories tree (28 categories, ~305 subcategories) when supported
        live_tree = []
        if hasattr(client, "discover_categories") and not (only and all(x.strip() in CAT_PCT and "-" not in x for x in only)):
            try:
                live_tree = client.discover_categories()
            except Exception as e:
                slog.warn("bl_discover_failed", error=type(e).__name__)
        if live_tree:
            if only:
                want = {x.strip().lower() for x in only if x.strip()}
                live_tree = [t for t in live_tree if t["cat"].lower() in want or t["sub"].lower() in want]
            for i, col in enumerate(live_tree, 1):
                stats["categories"] += 1
                n_items, n_pages, cat_deals = scan_paged(
                    col["cat"],
                    lambda p, c=col: client.fetch_collection(c["uuid"], c["group_id"], c["cat"], sub=c["sub"], page=p))
                slog.info("bl_subcategory", n=f"{i}/{len(live_tree)}", cat=col["cat"], sub=col["sub"],
                          items=n_items, pages=n_pages, deals=cat_deals)
        else:
            # Fallback: keyword search (used by unit tests, httpx mode, or if /categories fails)
            for cat in cats:
                stats["categories"] += 1
                n_items, n_pages, cat_deals = scan_paged(cat, lambda p, q=cat: client.search_category(q, page=p))
                slog.info("bl_category", cat=cat, items=n_items, pages=n_pages, deals=cat_deals)
    except Blocked as e:
        stats["blocked"] = True
        slog.error("bl_blocked", why=str(e))
    db.commit()
    ok = not stats["blocked"] and stats["items"] and not stats["errors"]
    if not is_seeded and ok and not only and MODE == "send":
        db.execute("INSERT OR REPLACE INTO meta VALUES ('seeded', ?)", (str(int(t0)),))
        db.commit()
        slog.info("bl_seeded", items=stats["items"], deals=stats["silent"])
    stats["requests"] = client.requests
    stats["throttled"] = client.throttled
    slog.info("bl_run_done", **stats, elapsed_s=round(time.time() - t0))
    return stats
