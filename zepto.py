"""Zepto category scanner for GitHub Actions.

Scans all Zepto categories via the search API, using Playwright headless Chromium to handle
AWS WAF and session cookies. Alerts deals above a minimum discount % to the same Telegram
channel as the Instamart scanner.

Approach: Playwright opens zepto.com with the user's geolocation, waits for session cookies
(XSRF-TOKEN, store_id), then runs fetch calls from inside the browser (the signed search API
needs cookies the browser holds). Products are stored in a SQLite DB for dedup: a deal is
sent once, and again only when the price drops further.

Never logs coordinates, cookies or tokens: the repo's logs are public.
"""
import json
import os
import random
import sqlite3
import time
from pathlib import Path

import logger as slog

BASE = Path(__file__).resolve().parent
MODE = os.getenv("ZP_MODE", os.getenv("IM_MODE", "log"))
GAP_S = float(os.getenv("ZP_GAP_S", "1"))
ALERT_PCT = float(os.getenv("ZP_ALERT_PCT", "50"))
MAX_PRICE = float(os.getenv("ZP_MAX_PRICE", "100"))
FLASH_PRICE = float(os.getenv("ZP_FLASH_PRICE", "5"))
DB_PATH = str(BASE / "data" / "zepto.db")

CATEGORIES = [
    "Grocery", "Dairy", "Masala", "Sauces", "Packaged Goods",
    "Cleaning", "Household", "Oral Care", "Skincare", "Haircare",
    "Body Care", "Fruits", "Vegetables", "Snacks", "Beverages",
    "Baby Care", "Pet Care", "Stationery",
]

JS_SCANNER = r"""
async (args) => {
  const { query, maxPages } = args;

  function getCookie(name) {
    try {
      const prefix = name + "=";
      const ca = document.cookie.split(';');
      for (let i = 0; i < ca.length; i++) {
        let c = ca[i].trim();
        if (c.indexOf(prefix) === 0) return decodeURIComponent(c.substring(prefix.length));
      }
      return '';
    } catch (e) { return ''; }
  }

  function generateUUID() {
    return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
      const r = Math.random() * 16 | 0;
      return (c === 'x' ? r : (r & 0x3 | 0x8)).toString(16);
    });
  }

  async function sha256Hex(str) {
    const buffer = new TextEncoder().encode(str);
    const hashBuffer = await crypto.subtle.digest('SHA-256', buffer);
    return Array.from(new Uint8Array(hashBuffer)).map(b => b.toString(16).padStart(2, '0')).join('');
  }

  const storeId = getCookie('store_id') || 'c48dd700-4314-4cc1-bffa-e1344e0298dc';
  const xsrfToken = getCookie('XSRF-TOKEN') || '';
  const csrfSecret = getCookie('csrfSecret') || '';
  const sessionId = getCookie('session_id') || generateUUID();
  const deviceId = getCookie('unique_browser_id') || generateUUID();
  const urlPath = '/user-search-service/api/v3/search';

  const COMPATIBLE_COMPONENTS = ',NEW_BILL_INFO,RE_PROMISE_ETA_ORDER_SCREEN_ENABLED,SUPERSTORE_V1,MANUALLY_APPLIED_DELIVERY_FEE_RECEIVABLE,MARKETPLACE_REPLACEMENT,ZEPTO_PASS:5,CART_REDESIGN_ENABLED,SHIPMENT_WIDGETIZATION_ENABLED,TABBED_CAROUSEL_V2,24X7_ENABLED_V1,PROMO_CASH:0,HOMEPAGE_V2,SUPER_SAVER:1,NO_PLATFORM_CHECK_ENABLED_V2,HP_V4_FEED,GIFT_CARD,SCLP_ADD_MONEY,GIFTING_ENABLED,OFSE,WIDGET_BASED_ETA,PC_REVAMP_1,NEW_ETA_BANNER,NO_COST_EMI_V1,ITEMISATION_ENABLED,SWAP_AND_SAVE_ON_CART,WIDGET_RESTRUCTURE,PRICING_CAMPAIGN_ID,BACHAT_FOR_ALL,TABBED_CAROUSEL_V3,MULTITAB_V2,VERTICAL_FEED_PRODUCT_GRID,CART_LMS:2,SAMPLING_UPSELL_CAMPAIGN,DISCOUNTED_ADDONS_ENABLED,UPSELL_COUPON_SS:0,SIZE_EXCHANGE_ENABLED,ENABLE_FLOATING_CART_BUTTON,SAMPLING_V3,HYBRID_CAMPAIGN,';

  const products = [];
  const seenIds = new Set();

  function slugify(text) {
    return (text || '').toString().toLowerCase().trim()
      .replace(/[\s\W-]+/g, '-').replace(/^-+|-+$/g, '') || 'product';
  }

  function addProduct(p, pageNum) {
    if (!p) return;
    const prod = p.product || (p.productResponse && p.productResponse.product) || p;
    const variant = p.productVariant || (p.productResponse && p.productResponse.productVariant) || p;
    const mrp = (p.mrp || (variant && variant.mrp) || 0) / 100;
    const price = (p.discountedSellingPrice || p.sellingPrice || (variant && variant.discountedSellingPrice) || (variant && variant.sellingPrice) || mrp || 0) / 100;
    if (price <= 0 || mrp <= 0) return;
    const id = (variant && variant.id) || (prod && prod.id) || p.id;
    if (!id || seenIds.has(id)) return;
    seenIds.add(id);
    const name = (prod && prod.name) || (p && p.name) || '';
    if (!name || !name.trim()) return;
    const isOOS = Boolean(
      p.outOfStock || (variant && variant.outOfStock) || p.isOutOfStock ||
      (variant && variant.inventory && variant.inventory.quantity <= 0) ||
      (variant && variant.quantity === 0) || p.availableQuantity === 0
    );
    const discount = mrp > price ? Math.round(((mrp - price) / mrp) * 100) : 0;
    const slug = (prod && prod.slug) || slugify(name);
    const pvid = (variant && variant.id) || '';
    const url = pvid ? ('https://www.zepto.com/pn/' + slug + '/pvid/' + pvid) : ('https://www.zepto.com/pn/' + slug);
    const qty = (variant && variant.packSize) || (variant && variant.quantityDescription) || '';
    const brand = (prod && prod.brand) || (variant && variant.brand) || '';
    products.push({
      id: id, name: name.trim(), brand: brand, qty: qty,
      mrp: mrp, price: price, discount: discount,
      outOfStock: isOOS, url: url, page: pageNum
    });
  }

  for (let page = 0; page < maxPages; page++) {
    const requestId = generateUUID();
    const filterId = generateUUID();
    const requestBody = {
      query: query, pageNumber: page, intentId: generateUUID(),
      mode: 'SHOW_ALL_RESULTS', userSessionId: sessionId, filterId: filterId,
      requestMeta: { filterMode: 1 }
    };
    const bodyStr = JSON.stringify(requestBody);
    const signParams = {
      body: bodyStr, deviceId: deviceId, method: 'post',
      requestId: requestId, secret: xsrfToken, url: urlPath
    };
    const paramStr = Object.keys(signParams).sort().reduce((acc, k, idx) => acc + (idx === 0 ? '' : '|') + signParams[k], '');
    const signature = await sha256Hex(paramStr);
    const timezone = await sha256Hex(signature);

    const headers = {
      'accept': 'application/json, text/plain, */*',
      'content-type': 'application/json',
      'app_sub_platform': 'WEB', 'app_version': '18.1.1', 'appversion': '18.1.1',
      'auth_from_cookie': 'true', 'auth_revamp_flow': 'v2',
      'compatible_components': COMPATIBLE_COMPONENTS,
      'marketplace_type': 'SUPER_SAVER', 'platform': 'WEB',
      'source': 'DIRECT', 'tenant': 'ZEPTO',
      'device_id': deviceId, 'deviceid': deviceId,
      'session_id': sessionId, 'sessionid': sessionId,
      'store_id': storeId, 'storeid': storeId, 'store_ids': storeId,
      'request-signature': signature, 'x-timezone': timezone,
      'request_id': requestId, 'requestid': requestId,
      'x-without-bearer': 'true'
    };
    if (xsrfToken) headers['x-xsrf-token'] = xsrfToken;
    if (csrfSecret) headers['x-csrf-secret'] = csrfSecret;

    let json;
    try {
      const res = await fetch('https://bff-gateway.zepto.com' + urlPath, {
        method: 'POST', headers: headers, credentials: 'include', body: bodyStr
      });
      if (!res.ok) break;
      json = await res.json();
    } catch (e) { break; }
    if (!json) break;

    let rawCount = 0;
    const layout = Array.isArray(json.layout) ? json.layout :
                   (json.pageLayout && Array.isArray(json.pageLayout.widgets) ? json.pageLayout.widgets :
                   (json.widgets || []));
    for (const w of layout) {
      if (!w) continue;
      const wName = w.widgetName || '';
      const wId = w.widgetId || '';
      if (wName.includes('CROSS_SELL') || wId.includes('CROSS_SELL')) continue;
      if (wId === 'TITLE_WIDGET' || wId === 'TOP_FILTERS_WIDGET') continue;
      const resolver = (w.data && w.data.resolver) || {};
      const rData = resolver.data || {};
      const items = rData.items || (w.data && w.data.items) || [];
      for (const item of items) {
        if (!item) continue;
        if (item.productResponse) { rawCount++; addProduct(item.productResponse, page + 1); }
        else if (Array.isArray(item.items)) {
          for (const sub of item.items) {
            if (sub && sub.type !== 'MEDIA_ITEM' && sub.data) { rawCount++; addProduct(sub.data, page + 1); }
          }
        } else if (item.product || item.productVariant || item.sellingPrice) {
          rawCount++; addProduct(item.data || item, page + 1);
        }
      }
    }
    const directItems = (json.data && Array.isArray(json.data.items)) ? json.data.items :
                        (Array.isArray(json.items) ? json.items : []);
    for (const dItem of directItems) { rawCount++; addProduct(dItem.productResponse || dItem, page + 1); }
    if (json.hasReachedEnd || rawCount === 0) break;
    await new Promise(r => setTimeout(r, 650 + Math.random() * 350));
  }
  return { products: products, storeId: storeId || 'unknown' };
}
"""


class ZeptoBrowser:
    """Playwright-backed scanner that keeps the browser open across categories."""

    def __init__(self, gap_s: float = GAP_S, pages: int = 3):
        self.gap = gap_s
        self.pages = pages
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._store_id = None

    def _ensure(self):
        if self._page is not None:
            return
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        lat = float(os.getenv("ZP_LAT") or os.getenv("IM_LAT") or "0")
        lng = float(os.getenv("ZP_LNG") or os.getenv("IM_LNG") or "0")
        profile_dir = str(BASE / "chrome_profile")
        self._ctx = self._pw.chromium.launch_persistent_context(
            profile_dir,
            channel='chrome',
            headless=True,
            args=['--no-sandbox', '--disable-setuid-sandbox', '--disable-blink-features=AutomationControlled',
                  '--disable-dev-shm-usage', '--disable-gpu', '--disable-web-security'],
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
            viewport={'width': 1366, 'height': 768},
            geolocation={'latitude': lat, 'longitude': lng} if lat and lng else None,
            permissions=['geolocation'] if lat and lng else []
        )
        self._browser = None
        if lat and lng:
            slog.info("zp_location_set", set="yes")
        else:
            slog.warn("zp_location_missing", why="ZP_LAT/ZP_LNG (or IM_LAT/IM_LNG) not set: Zepto will use its default city")
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        slog.info("zp_browser_navigating", url="zepto.com")
        try:
            resp = self._page.goto('https://www.zepto.com', wait_until='load', timeout=35000)
            status = resp.status if resp else None
            slog.info("zp_browser_loaded", status=status)
        except Exception as e:
            slog.warn("zp_browser_nav_warning", error=str(e)[:120])
            try:
                resp = self._page.goto('https://www.zepto.com', wait_until='load', timeout=20000)
                slog.info("zp_browser_loaded_fallback", status=resp.status if resp else None)
            except Exception:
                pass

        cookie_ready = False
        for i in range(25):
            self._page.wait_for_timeout(1000)
            try:
                cookies = {c['name'] for c in self._ctx.cookies()}
                if 'XSRF-TOKEN' in cookies or 'csrfSecret' in cookies:
                    cookie_ready = True
                    slog.info("zp_session_ready", after_s=i + 1, source="context")
                    break
                cs = self._page.evaluate("() => document.cookie || ''")
                if 'XSRF-TOKEN' in cs or 'csrfSecret' in cs:
                    cookie_ready = True
                    slog.info("zp_session_ready", after_s=i + 1, source="dom")
                    break
            except Exception:
                continue

        if not cookie_ready:
            slog.warn("zp_session_fallback", why="cookies not detected after 25s")
            self._page.reload(wait_until='networkidle', timeout=20000)
            self._page.wait_for_timeout(5000)
            cookies = {c['name'] for c in self._ctx.cookies()}
            if 'XSRF-TOKEN' in cookies or 'csrfSecret' in cookies:
                slog.info("zp_session_ready", after_s=30, source="reload")

    def scan_category(self, cat: str) -> list[dict]:
        self._ensure()
        time.sleep(self.gap * random.uniform(0.85, 1.15))
        try:
            result = self._page.evaluate(JS_SCANNER, {'query': cat, 'maxPages': self.pages})
        except Exception as e:
            slog.warn("zp_scan_error", category=cat, error=str(e)[:120])
            self._page.wait_for_timeout(2000)
            try:
                result = self._page.evaluate(JS_SCANNER, {'query': cat, 'maxPages': self.pages})
            except Exception as e2:
                slog.warn("zp_scan_failed", category=cat, error=str(e2)[:120])
                return []
        if not result:
            return []
        products = result.get('products', [])
        if not self._store_id and result.get('storeId', 'unknown') != 'unknown':
            self._store_id = result['storeId']
            slog.info("zp_store", id_len=len(self._store_id))
        return products

    def close(self):
        try:
            if self._ctx:
                self._ctx.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._page = self._browser = self._pw = self._ctx = None


def db_open(path: str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE IF NOT EXISTS items (
        id TEXT PRIMARY KEY, name TEXT, brand TEXT, qty TEXT, cat TEXT,
        price REAL, mrp REAL, pct REAL, in_stock INTEGER,
        url TEXT, first_seen REAL, last_seen REAL,
        alerted_price REAL, alert_ts REAL)""")
    db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
    return db


def seeded(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM meta WHERE k='seeded'").fetchone() is not None


def should_alert(db: sqlite3.Connection, item: dict) -> bool:
    if item.get('outOfStock'):
        return False
    is_flash = item['price'] <= FLASH_PRICE and item['price'] > 0
    if not is_flash:
        if item['discount'] < ALERT_PCT:
            return False
        if item['price'] > MAX_PRICE:
            return False
    row = db.execute("SELECT alerted_price FROM items WHERE id=?", (item['id'],)).fetchone()
    if row and row[0] is not None:
        return item['price'] < row[0] * 0.95
    return True


def record(db: sqlite3.Connection, item: dict, now: float) -> None:
    db.execute("""INSERT INTO items (id, name, brand, qty, cat, price, mrp, pct, in_stock, url, first_seen, last_seen)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                  ON CONFLICT(id) DO UPDATE SET name=excluded.name, brand=excluded.brand, qty=excluded.qty,
                  cat=excluded.cat, price=excluded.price, mrp=excluded.mrp, pct=excluded.pct,
                  in_stock=excluded.in_stock, url=excluded.url, last_seen=excluded.last_seen""",
               (item['id'], item['name'], item.get('brand', ''), item.get('qty', ''),
                item.get('cat', ''), item['price'], item['mrp'], item['discount'],
                int(not item.get('outOfStock', False)), item.get('url', ''), now, now))


def mark_alerted(db: sqlite3.Connection, item: dict, now: float) -> None:
    db.execute("UPDATE items SET alerted_price=?, alert_ts=? WHERE id=?", (item['price'], now, item['id']))


def _rs(x: float) -> str:
    return f"{x:,.0f}" if x == int(x) else f"{x:,.2f}"


def message(item: dict) -> str:
    brand = item.get('brand') or item['name'].split()[0]
    name = item['name'] + (f" [ {item['qty']} ]" if item.get('qty') else "")
    lines = [
        f"{brand}|PRICE- {_rs(item['price'])}|MRP- {_rs(item['mrp'])}",
        "",
        f"{item['discount']}% Off: {name}",
        "",
        f"Zepto ({item.get('cat', '?')})",
    ]
    if item.get('url'):
        lines += ["", item['url']]
    return "\n".join(lines)


def send_telegram(text: str) -> bool:
    import httpx
    import telegram_keys
    tok, chat, _ = telegram_keys.telegram_target(telegram_keys.env_file())
    if MODE != "send" or not (tok and chat):
        slog.info("zp_telegram_off", mode=MODE, configured=bool(tok and chat), text=text[:300])
        return MODE != "send"
    for attempt in range(2):
        try:
            r = httpx.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                           json={"chat_id": chat, "text": text, "disable_web_page_preview": False}, timeout=15)
            if r.status_code == 200:
                return True
            slog.warn("zp_telegram_error", status=r.status_code, reply=r.text[:200])
            if r.status_code != 429 and r.status_code < 500:
                return False
        except Exception as e:
            slog.warn("zp_telegram_error", error=type(e).__name__)
        if attempt == 0:
            time.sleep(5)
    return False


def run_once(db: sqlite3.Connection, browser: ZeptoBrowser | None = None,
             send=send_telegram, categories: list[str] | None = None) -> dict:
    t0 = time.time()
    browser = browser or ZeptoBrowser()
    categories = categories or CATEGORIES
    is_seeded = seeded(db)
    stats = {"items": 0, "deals": 0, "sent": 0, "skipped": 0, "errors": 0}

    if not is_seeded:
        slog.info("zp_silent_pass", why="first whole pass records deals without sending")

    seen_ids = set()
    for idx, cat in enumerate(categories, 1):
        slog.info("zp_category", n=f"{idx}/{len(categories)}", cat=cat)
        products = browser.scan_category(cat)
        cat_deals = 0
        for p in products:
            if p['id'] in seen_ids:
                continue
            seen_ids.add(p['id'])
            p['cat'] = cat
            stats["items"] += 1
            now = time.time()
            record(db, p, now)

            if not is_seeded:
                mark_alerted(db, p, now)
                continue

            if should_alert(db, p):
                cat_deals += 1
                stats["deals"] += 1
                msg = message(p)
                slog.info("zp_deal", pct=p['discount'], price=p['price'], mrp=p['mrp'],
                          title=p['name'][:60])
                ok = send(msg)
                if ok:
                    mark_alerted(db, p, now)
                    stats["sent"] += 1
                else:
                    stats["errors"] += 1
            else:
                stats["skipped"] += 1

        slog.info("zp_category_done", cat=cat, items=len(products), deals=cat_deals)
        db.commit()

    if not is_seeded:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('seeded', ?)", (str(int(t0)),))
        db.commit()
        slog.info("zp_seeded", items=stats["items"])

    elapsed = time.time() - t0
    slog.info("zp_run_done", items=stats["items"], deals=stats["deals"], sent=stats["sent"],
              errors=stats["errors"], elapsed_s=round(elapsed))
    return stats
