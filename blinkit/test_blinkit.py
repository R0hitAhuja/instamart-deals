"""Offline unit tests for blinkit/blinkit.py. Run: python -m unittest -v blinkit/test_blinkit.py"""
import os
import tempfile
import unittest
from unittest import mock

import httpx

import blinkit as bl


def _prod(pid, name, price, mrp, brand="Plain", qty="200 g", sold_out=False):
    return {
        "data": {
            "product_id": pid,
            "name": {"text": name},
            "brand_name": {"text": brand},
            "normal_price": {"text": f"₹{price}"},
            "mrp": {"text": f"₹{mrp}"},
            "unit": {"text": qty},
            "is_sold_out": sold_out,
        }
    }


class FakeClient:
    def __init__(self, by_cat, raise_on=None):
        self.by_cat = by_cat
        self.raise_on = raise_on
        self.requests = 0
        self.throttled = 0

    def search_category(self, query, page=0, limit=15):
        self.requests += 1
        if self.raise_on and query == self.raise_on:
            raise bl.Blocked("http 403")
        return list(self.by_cat.get(query, [])) if page == 0 else []


class Parsing(unittest.TestCase):
    def test_extracts_nested_items_and_rejects_bad_prices(self):
        payload = {"response": {"snippets": [
            _prod("101", "Amul Paneer", 39, 130, brand="Amul"),
            _prod("102", "Free Glitch", 0, 100),
            _prod("103", "Negative Glitch", -5, 100),
            _prod("104", "Clamped MRP", 120, 100),
            _prod("101", "Amul Paneer", 39, 130, brand="Amul"),  # duplicate
        ]}}
        got = bl.parse_items(payload, cat="dairy")
        self.assertEqual([x["id"] for x in got], ["101", "104"])
        self.assertEqual(got[0]["discount"], 70)
        self.assertEqual(got[1]["mrp"], 120.0)
        self.assertEqual(got[1]["discount"], 0)
        self.assertIn("/prid/101", got[0]["url"])

    def test_sold_out_by_inventory(self):
        p = {"data": {"name": "Tea", "normal_price": "50", "mrp": "100",
                      "atc_action": {"add_to_cart": {"cart_item": {"product_id": 9, "inventory": 0}}}}}
        got = bl.parse_items(p, cat="tea")
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["outOfStock"])

    def test_sold_out_by_product_state(self):
        for st in ("coming_soon", "out_of_stock", "unavailable"):
            p = {"data": {"product_id": 12, "name": "Perfume", "normal_price": "199", "mrp": "799",
                          "is_sold_out": False, "inventory": 5, "product_state": st}}
            self.assertTrue(bl.parse_items(p, cat="perfume")[0]["outOfStock"], st)
        ok = {"data": {"product_id": 13, "name": "Perfume", "normal_price": "199", "mrp": "799",
                       "is_sold_out": False, "inventory": 5, "product_state": "available"}}
        self.assertFalse(bl.parse_items(ok, cat="perfume")[0]["outOfStock"])


class Rules(unittest.TestCase):
    def test_category_brand_and_keyword_bars(self):
        self.assertTrue(bl.is_deal({"id": "1", "name": "Amul Paneer", "brand": "Amul", "cat": "dairy",
                                    "price": 45, "mrp": 100, "discount": 55, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "2", "name": "SFT Seeds", "brand": "SFT", "cat": "snacks",
                                     "price": 15, "mrp": 100, "discount": 85, "outOfStock": False}))
        self.assertTrue(bl.is_deal({"id": "3", "name": "SFT Seeds", "brand": "SFT", "cat": "snacks",
                                    "price": 10, "mrp": 100, "discount": 90, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "4", "name": "Brass Diya", "brand": "X", "cat": "home",
                                     "price": 25, "mrp": 500, "discount": 95, "outOfStock": False}))
        self.assertTrue(bl.is_deal({"id": "5", "name": "Mini Matchbox", "brand": "X", "cat": "home",
                                    "price": 5, "mrp": 10, "discount": 50, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "6", "name": "Green Fairy String Lights", "brand": "X", "cat": "home",
                                     "price": 10, "mrp": 200, "discount": 95, "outOfStock": False}))
        self.assertTrue(bl.is_deal({"id": "7", "name": "Green Fairy String Lights", "brand": "X", "cat": "home",
                                    "price": 8, "mrp": 200, "discount": 96, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "8", "name": "Aatmana Jhumkas", "brand": "Aatmana", "cat": "home",
                                     "price": 279, "mrp": 3349, "discount": 92, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "9", "name": "Voylla Nose Ring", "brand": "Voylla", "cat": "home",
                                     "price": 149, "mrp": 1999, "discount": 93, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "10", "name": "Kuber Industries Saree Cover", "brand": "Kuber Industries",
                                     "cat": "home", "price": 399, "mrp": 2500, "discount": 84, "outOfStock": False}))
        self.assertFalse(bl.is_deal({"id": "11", "name": "HomeEssentials Microfiber Cloth", "brand": "HomeEssentials",
                                     "cat": "cleaning", "price": 499, "mrp": 3099, "discount": 84, "outOfStock": False}))

    def test_brand_guards(self):
        self.assertIsNone(bl.brand_threshold({"name": "Green Capsicum", "brand": "Capsicum", "cat": "vegetables"}))
        self.assertIsNone(bl.brand_threshold({"name": "Ant Killer Chalk", "brand": "Ant", "cat": "cleaning"}))
        self.assertIsNone(bl.brand_threshold({"name": "Philips Dry Iron", "brand": "Philips", "cat": "appliances"}))
        self.assertIsNone(bl.brand_threshold({"name": "Boatload Chips", "brand": "Boatload", "cat": "snacks"}))


class RunsAndAlerts(unittest.TestCase):
    def setUp(self):
        self.db = bl.db_open(os.path.join(tempfile.mkdtemp(), "bl.db"))
        self.sent = []
        self.orig_mode = bl.MODE

    def tearDown(self):
        bl.MODE = self.orig_mode
        self.db.close()

    def test_dry_run_never_marks_or_seeds(self):
        bl.MODE = "log"
        it = bl.parse_items(_prod("P1", "Amul Paneer", 39, 130, "Amul"), "dairy")
        st = bl.run_once(self.db, client=FakeClient({"dairy": it}), send=lambda t: self.sent.append(t) or True,
                         only=["dairy"])
        self.assertEqual(st["deals"], 1)
        self.assertIsNone(self.db.execute("SELECT alerted_price FROM items WHERE id='P1'").fetchone()[0])
        self.assertFalse(bl.seeded(self.db))

    def test_silent_pass_marks_only_in_stock_deals(self):
        bl.MODE = "send"
        items = bl.parse_items({"snippets": [
            _prod("DEAL", "Amul Paneer", 39, 130, "Amul"),
            _prod("OOS", "Amul Cheese", 39, 130, "Amul", sold_out=True),
            _prod("NON", "Plain Milk", 39, 40, "Amul"),
        ]}, "dairy")
        with mock.patch.object(bl, "CATEGORIES", ["dairy"]):
            bl.run_once(self.db, client=FakeClient({"dairy": items}), send=lambda t: self.sent.append(t) or True)
        self.assertEqual(self.sent, [])
        self.assertTrue(bl.seeded(self.db))
        self.assertEqual(self.db.execute("SELECT alerted_price FROM items WHERE id='DEAL'").fetchone()[0], 39.0)
        self.assertIsNone(self.db.execute("SELECT alerted_price FROM items WHERE id='OOS'").fetchone()[0])
        self.assertIsNone(self.db.execute("SELECT alerted_price FROM items WHERE id='NON'").fetchone()[0])

    def test_comeback_after_rise_alerts_once(self):
        bl.MODE = "send"
        self.db.execute("INSERT INTO meta VALUES ('seeded', '1')")
        low = bl.parse_items(_prod("P1", "Amul Paneer", 39, 130, "Amul"), "dairy")
        high = bl.parse_items(_prod("P1", "Amul Paneer", 109, 130, "Amul"), "dairy")
        bl.run_once(self.db, client=FakeClient({"dairy": low}), send=lambda t: self.sent.append(t) or True, only=["dairy"])
        self.assertEqual(len(self.sent), 1)
        bl.run_once(self.db, client=FakeClient({"dairy": low}), send=lambda t: self.sent.append(t) or True, only=["dairy"])
        self.assertEqual(len(self.sent), 1)
        bl.run_once(self.db, client=FakeClient({"dairy": high}), send=lambda t: self.sent.append(t) or True, only=["dairy"])
        bl.run_once(self.db, client=FakeClient({"dairy": low}), send=lambda t: self.sent.append(t) or True, only=["dairy"])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Previous:", self.sent[1])
        bl.run_once(self.db, client=FakeClient({"dairy": low}), send=lambda t: self.sent.append(t) or True, only=["dairy"])
        self.assertEqual(len(self.sent), 2)

    def test_blocked_stops_and_never_seeds(self):
        bl.MODE = "send"
        st = bl.run_once(self.db, client=FakeClient({}, raise_on="dairy"), send=lambda t: True, only=["dairy"])
        self.assertTrue(st["blocked"])
        self.assertFalse(bl.seeded(self.db))


class ClientAndPrivacy(unittest.TestCase):
    def test_403_raises_blocked(self):
        c = bl.BlinkitClient("12.9", "77.6", gap_s=0, sleep=lambda s: None)
        resp = httpx.Response(403, text="blocked", request=httpx.Request("POST", "https://blinkit.com/v1/layout/search"))
        with mock.patch.object(c._c, "post", return_value=resp):
            with self.assertRaises(bl.Blocked):
                c.search_category("dairy")
        c.close()

    def test_429_retries_then_succeeds(self):
        c = bl.BlinkitClient("12.9", "77.6", gap_s=0, sleep=lambda s: None)
        req = httpx.Request("POST", "https://blinkit.com/v1/layout/search")
        r429 = httpx.Response(429, text="", request=req)
        r200 = httpx.Response(200, json={"response": _prod("1", "Amul Milk", 20, 60, "Amul")}, request=req)
        with mock.patch.object(c._c, "post", side_effect=[r429, r200]):
            got = c.search_category("dairy")
        self.assertEqual(len(got), 1)
        self.assertEqual(c.throttled, 1)
        c.close()

    def test_send_telegram_hides_token(self):
        bl.MODE = "send"
        tok = "111222:FAKE_BL_TOKEN"
        logs = []
        with mock.patch.dict(os.environ, {"IN_TELEGRAM_BOT_TOKEN": tok, "IN_TELEGRAM_CHAT_ID": "99"}), \
             mock.patch.object(bl.httpx, "post", side_effect=httpx.ConnectError("fail")), \
             mock.patch.object(bl.time, "sleep"), \
             mock.patch.object(bl.slog, "warn", side_effect=lambda *a, **k: logs.append(repr((a, k)))):
            self.assertFalse(bl.send_telegram("hi"))
        for line in logs:
            self.assertNotIn(tok, line)
        bl.MODE = "log"

    def test_load_cookie_env_then_file_then_empty(self):
        td = tempfile.mkdtemp()
        cf = os.path.join(td, "cookie.txt")
        with open(cf, "w", encoding="utf-8") as f:
            f.write("a=file; b=2\n")
        with mock.patch.dict(os.environ, {"BLINKIT_COOKIE_FILE": cf}, clear=False):
            os.environ.pop("BLINKIT_COOKIE", None)
            self.assertEqual(bl.load_cookie(), "a=file; b=2")
            with mock.patch.dict(os.environ, {"BLINKIT_COOKIE": "a=env"}):
                self.assertEqual(bl.load_cookie(), "a=env")
        with mock.patch.dict(os.environ, {"BLINKIT_COOKIE_FILE": os.path.join(td, "missing.txt")}, clear=False):
            os.environ.pop("BLINKIT_COOKIE", None)
            self.assertEqual(bl.load_cookie(), "")

    def test_parse_cookie_header_strips_stale_cf(self):
        got = bl.parse_cookie_header("gr_1_deviceId=abc; __cf_bm=stale; cf_clearance=old; _cfuvid=x; city=Aurangabad; gr_1_lat=1; gr_1_lon=2; auth=ok")
        self.assertEqual([c["name"] for c in got], ["gr_1_deviceId", "auth"])

    def test_browser_client_fetch_429_and_403(self):
        import json as _json
        replies = [
            {"ok": True, "status": 429, "text": ""},
            {"ok": True, "status": 200, "text": _json.dumps({"response": _prod("1", "Amul Milk", 20, 60, "Amul")})},
            {"ok": True, "status": 403, "text": "blocked"},
        ]

        class FakePage:
            def evaluate(self, js, args):
                return replies.pop(0)

        bc = bl.BlinkitBrowserClient("12.9", "77.6", gap_s=0, sleep=lambda s: None)
        bc._page = FakePage()
        got = bc.search_category("dairy")
        self.assertEqual((len(got), bc.throttled), (1, 1))
        with self.assertRaises(bl.Blocked):
            bc.search_category("dairy")

    def test_stop_margin_paging_and_collection_endpoint(self):
        pages = {
            0: bl.parse_items(_prod("P1", "Amul Milk", 40, 100, "Amul"), "dairy"),   # 60% >= 55-5 (50): keep going
            1: bl.parse_items(_prod("P2", "Amul Curd", 55, 100, "Amul"), "dairy"),   # 45% < 50: stop here!
            2: bl.parse_items(_prod("P3", "Should Not Fetch", 10, 100, "Amul"), "dairy"),
        }
        seen_urls = []

        class PagedFake:
            requests = 0
            throttled = 0

            def search_category(self, query, page=0, limit=15):
                self.requests += 1
                seen_urls.append(("search", page))
                return pages.get(page, [])

            def fetch_collection(self, uuid, group_id, cat, page=0, limit=15):
                self.requests += 1
                seen_urls.append(("col", group_id, page))
                return pages.get(page, []) if page == 0 else []

        db = bl.db_open(os.path.join(tempfile.mkdtemp(), "pg.db"))
        bl.MODE = "log"
        st = bl.run_once(db, client=PagedFake(), send=lambda t: True, only=["dairy"])
        self.assertEqual([p for k, p in seen_urls if k == "search"], [0, 1])
        self.assertEqual(st["items"], 2)
        # Also verify duplicate page stops immediately
        class DupFake:
            requests = 0
            throttled = 0

            def search_category(self, query, page=0, limit=15):
                self.requests += 1
                return pages[0]

        st2 = bl.run_once(db, client=DupFake(), send=lambda t: True, only=["dairy"])
        self.assertEqual(st2["requests"], 2)  # page 0 + page 1 (all duplicates -> stop)
        # Verify fetch_collection URL contains listing_widgets and sort=discount_desc
        captured = []

        class CapPage:
            def evaluate(self, js, args):
                captured.append(args[0])
                return {"ok": True, "status": 200, "text": '{"response":{}}'}

        bc = bl.BlinkitBrowserClient("12.9", "77.6", gap_s=0, sleep=lambda s: None)
        bc._page = CapPage()
        bc.fetch_collection("UUID1", "16426", "atta", page=0)
        self.assertIn("/v1/layout/listing_widgets", captured[0])
        self.assertIn("sort=discount_desc", captured[0])
        # Verify run_once uses discover_categories() when available
        class TreeFake:
            requests = 0
            throttled = 0

            def discover_categories(self):
                return [{"cat": "dairy-bread-eggs", "sub": "milk", "uuid": "U1", "group_id": "G1", "label": "Milk"}]

            def fetch_collection(self, uuid, group_id, cat, sub="", page=0, limit=15):
                self.requests += 1
                return bl.parse_items(_prod("M1", "Amul Milk", 40, 100, "Amul"), cat=cat, sub=sub) if page == 0 else []

        st3 = bl.run_once(db, client=TreeFake(), send=lambda t: True)
        self.assertEqual(st3["categories"], 1)
        self.assertEqual(db.execute("SELECT cat, sub FROM items WHERE id='M1'").fetchone(), ("dairy-bread-eggs", "milk"))
        db.close()


if __name__ == "__main__":
    unittest.main()
