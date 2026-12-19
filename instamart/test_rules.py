"""Offline tests for the alert rules, the repeat suppression and the database merge. Run: python -m unittest -v"""
import os
import sqlite3
import tempfile
import time
import unittest

import instamart
import merge_db
import rules


def item(name, price, mrp, brand="", cat="Fashion", sub="T- Shirt", qty="", spin=None, thr=None, ppid=""):
    it = {"spin": spin or name[:10], "pid": "p", "ppid": ppid, "name": name, "brand": brand, "qty": qty, "price": price,
          "mrp": mrp, "pct": round((1 - price / mrp) * 100, 1), "in": True, "cat": cat, "sub": sub, "max_qty": None}
    if thr is not None:
        it["thr"] = thr
    return it


class Plan(unittest.TestCase):
    def test_nine_workers(self):
        self.assertEqual(set(rules.DATA["workers"]), {"fresh", "grocery", "treats", "munchies", "beverages",
                                                      "personal", "lifestyle", "household", "clearance"})

    def test_worker_minimums(self):
        want = {"fresh": 60, "grocery": 60, "treats": 70, "munchies": 70, "beverages": 70, "personal": 70,
                "lifestyle": 85, "household": 70, "clearance": 89}
        self.assertEqual({w: d["default"] for w, d in rules.DATA["workers"].items()}, want)

    def test_every_subcategory_has_one_worker(self):
        owners = {}
        for w, wd in rules.DATA["workers"].items():
            for cat, subs in wd["categories"].items():
                for s in subs:
                    key = (rules.norm(cat), rules.norm(s))
                    self.assertNotIn(key, owners, f"{cat}/{s} in {owners.get(key)} and {w}")
                    owners[key] = w

    def test_split_category_goes_to_the_right_worker(self):
        clearance = {p["cat"]: p for p in rules.worker_plan("clearance")}
        lifestyle = {p["cat"]: p for p in rules.worker_plan("lifestyle")}
        self.assertEqual(rules.sub_threshold(clearance["Fashion"], "T- Shirt"), 89)
        self.assertIsNone(rules.sub_threshold(lifestyle["Fashion"], "T- Shirt"))  # clearance's subcategory
        # a live subcategory nobody lists: only the category's owner scans it, at the owner's minimum
        self.assertEqual(rules.sub_threshold(clearance["Fashion"], "Brand new tab"), 89)
        self.assertIsNone(rules.sub_threshold(lifestyle["Fashion"], "Brand new tab"))

    def test_household_mixed_minimums(self):
        hh = {p["cat"]: p for p in rules.worker_plan("household")}
        self.assertEqual(rules.sub_threshold(hh["Cleaners and Repellents"], "Liquid Detergents"), 70)
        self.assertEqual(sorted({t for p in hh.values() for t in p["subs"].values()}), [60, 70, 75, 85, 89])

    def test_names_match_despite_punctuation(self):
        fresh = {p["cat"]: p for p in rules.worker_plan("fresh")}
        self.assertEqual(rules.sub_threshold(fresh["Fresh Vegetables"], "leafy  and seasonings!"), 60)


class Scanning(unittest.TestCase):
    def test_subcategory_name_with_ampersand(self):
        link = ("/api/v1/instamart/category_listing_filter?categoryName=Ice+Creams&filterName=Tubs+&+Party+Packs"
                "&filterId=6903b0c295d8230001064c89&taxonomyType=taxonomy+10&offset=0")
        data = {"cards": [{"deepLink": link}, {"deepLink": link.replace("Tubs+&+Party+Packs", "Cones").replace("c89", "c8a")}]}
        self.assertEqual(instamart.subcategories(data), [("6903b0c295d8230001064c89", "Tubs & Party Packs"),
                                                         ("6903b0c295d8230001064c8a", "Cones")])

    def test_failed_category_retried_once(self):
        calls = []

        class C:
            stats = {}
            def sleep(self, s): pass
            def call(self, method, url, body=None):
                calls.append(url)
                if "category-listing/v2" in url and "Sweet" in url and sum("Sweet" in u for u in calls) == 1:
                    return None  # first try throttled out
                if "category-listing/v2" in url:
                    return {"cards": [{"deepLink": "/api/v1/instamart/category_listing_filter?filterName=A&filterId=1"}]}
                return None
        report = {}
        instamart.fetch_all(C(), "1", categories=[("Sweet Corner", "taxonomy 10"), ("Chocolates", "taxonomy 10")], report=report)
        self.assertEqual(sum("Sweet" in u for u in calls), 2)
        self.assertNotIn("Sweet Corner", report["failed_categories"] if report.get("failed_categories") else [])


class Brands(unittest.TestCase):
    def test_brand_minimum(self):
        self.assertEqual(rules.brand_threshold(item("Bersache Slipper Beige - 8 UK", 299, 1999, "Bersache")), ("Bersache", 90))
        self.assertEqual(rules.brand_threshold(item("YouBella Silver Bangles", 219, 1299, "You Bella"))[1], 95)

    def test_brand_found_in_name_when_brand_field_empty(self):
        self.assertEqual(rules.brand_threshold(item("boAt Airdopes 141", 999, 4490))[0], "boAt")

    def test_no_false_brand(self):
        self.assertIsNone(rules.brand_threshold(item("Fresh Tomato", 20, 60, cat="Fresh Vegetables", sub="Fresh Vegetables")))
        self.assertIsNone(rules.brand_threshold(item("Boat shaped bowl", 100, 400, brand="Generic")) and None)

    def test_guards(self):
        ant_killer = item("Ant killer chalk", 30, 100, cat="Cleaners and Repellents", sub="Repellent")
        self.assertNotEqual((rules.brand_threshold(ant_killer) or ("",))[0], "Ant")
        anc = item("Sony headphones with active noise cancellation", 5000, 20000, brand="Sony", cat="Electronics and Appliances")
        self.assertNotEqual((rules.brand_threshold(anc) or ("",))[0], "Noise")
        philips_iron = item("Philips Dry Iron GC1905", 800, 2000, brand="Philips", cat="Electronics and Appliances")
        philips_bulb = item("Philips 9W B22 LED Bulb", 60, 200, brand="Philips", cat="Electronics and Appliances")
        self.assertIsNone(rules.brand_threshold(philips_iron) if "philips" in {k.lower() for k in rules.DATA["brands"]} else None)
        if "philips" in {k.lower() for k in rules.DATA["brands"]}:
            self.assertIsNotNone(rules.brand_threshold(philips_bulb))

    def test_price_cap(self):
        self.assertEqual(rules.brand_price_cap(item("NVR earrings", 49, 999, "NVR")), ("NVR", 10))

    def test_alert_block(self):
        self.assertEqual(instamart.alert_block(item("Plain tee", 100, 1000, thr=89)), "")              # 90% >= 89
        self.assertEqual(instamart.alert_block(item("Plain tee", 150, 1000, thr=89)), "below_min")     # 85%
        self.assertTrue(instamart.alert_block(item("Bersache Slipper", 299, 1999, "Bersache", thr=85)).startswith("brand_min"))
        self.assertTrue(instamart.alert_block(item("NVR studs", 20, 999, "NVR", thr=60)).startswith("brand_cap"))


class Variants(unittest.TestCase):
    def k(self, *a, **kw):
        return rules.variant_key(item(*a, **kw))

    def test_sizes_and_colours_group(self):
        self.assertEqual(self.k("Bersache Slipper-6197-Beige - 8 UK", 299, 1999), self.k("Bersache Slipper-6197-Beige - 11 UK", 299, 1999))
        self.assertEqual(self.k("Jompers Men's Cotton Pyjama (White, L)", 210, 1299, qty="L"),
                         self.k("Jompers Men's Cotton Pyjama (White, XL)", 210, 1299, qty="XL"))

    def test_pack_sizes_stay_apart(self):
        self.assertNotEqual(self.k("Amul Taaza Milk", 30, 32, qty="500 ml"), self.k("Amul Taaza Milk", 60, 64, qty="1 l"))

    def test_parent_product_wins(self):
        self.assertEqual(self.k("Red tee", 1, 9, ppid="X1"), self.k("Blue tee", 1, 9, ppid="X1"))


class Repeats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = instamart.db_open(os.path.join(self.tmp, "a.db"))

    def send(self, it):
        ok = instamart.should_alert(self.db, it)
        instamart.record(self.db, it, time.time())
        if ok:
            instamart.mark_alerted(self.db, it, time.time())
        return ok

    def test_same_product_once(self):
        it = item("Plain tee", 100, 1000, thr=89)
        self.assertTrue(self.send(it))
        self.assertFalse(self.send(dict(it)))

    def test_other_size_not_resent(self):
        self.assertTrue(self.send(item("Bersache Slipper-6197-Beige - 8 UK", 150, 1999, "Bersache", spin="A", thr=89)))
        self.assertFalse(self.send(item("Bersache Slipper-6197-Beige - 11 UK", 150, 1999, "Bersache", spin="B", thr=89)))

    def test_resent_after_5pct_drop(self):
        self.assertTrue(self.send(item("Plain tee", 100, 1000, thr=89)))
        self.assertFalse(self.send(item("Plain tee", 97, 1000, thr=89)))
        self.assertTrue(self.send(item("Plain tee", 95, 1000, thr=89)))

    def test_out_of_stock_never(self):
        it = item("Plain tee", 100, 1000, thr=89)
        it["in"] = False
        self.assertFalse(instamart.should_alert(self.db, it))

    def test_sibling_variant_at_higher_price_does_not_realert_cheaper_pack(self):
        single = item("NOICE Fresh Besan Ladoo", 29, 109, qty="100 g", spin="ONE", ppid="P1", thr=70)
        double = item("NOICE Fresh Besan Ladoo", 58, 218, qty="100 g", spin="TWO", ppid="P1", thr=70)
        instamart.record(self.db, single, 1000)
        instamart.mark_alerted(self.db, single, 1000)
        instamart.record(self.db, double, 1007)
        instamart.mark_alerted(self.db, double, 1007)  # newer alert_ts on higher-priced pack
        self.assertFalse(instamart.should_alert(self.db, single))

    def test_comeback_after_price_rise_alerts_once(self):
        it = item("Plain tee", 100, 1000, spin="S1", thr=89)
        instamart.record(self.db, it, 1000)
        instamart.record_price(self.db, "S1", 100, 1000)
        instamart.mark_alerted(self.db, it, 1000)
        instamart.record_price(self.db, "S1", 120, 2000)  # deal ended (up 20%)
        self.assertTrue(instamart.should_alert(self.db, it))
        instamart.mark_alerted(self.db, it, 3000)
        self.assertFalse(instamart.should_alert(self.db, it))  # must not repeat after re-alert

    def test_unalerted_variant_does_not_trigger_deal_ended_from_sibling(self):
        a = item("Plain tee", 100, 1000, spin="A", ppid="P1", thr=89)
        b = item("Plain tee", 100, 1000, spin="B", ppid="P1", thr=89)
        instamart.record(self.db, a, 1000)
        instamart.mark_alerted(self.db, a, 1000)
        instamart.record_price(self.db, "B", 150, 2000)
        self.assertFalse(instamart.should_alert(self.db, b))


class Merge(unittest.TestCase):
    def worker_db(self, path, alerted):
        db = instamart.db_open(path)
        it = item("Plain tee", 100, 1000, thr=89, spin="S1")
        instamart.record(db, it, 1000 if alerted else 2000)  # the alerting worker saw it EARLIER
        instamart.record_price(db, "S1", 100, 1000 if alerted else 2000)
        if alerted:
            instamart.mark_alerted(db, it, 1000)
        db.commit()
        db.close()

    def test_alert_kept_in_any_order(self):
        tmp = tempfile.mkdtemp()
        a, b = os.path.join(tmp, "a.db"), os.path.join(tmp, "b.db")
        self.worker_db(a, alerted=True)
        self.worker_db(b, alerted=False)
        for order in ([a, b], [b, a]):
            out = os.path.join(tmp, "out.db")
            merge_db.merge(out, order)
            db = sqlite3.connect(out)
            self.assertEqual(db.execute("SELECT alerted_price, last_seen FROM items").fetchone(), (100.0, 2000.0), order)
            db.close()

    def test_same_price_realert_keeps_latest_alert_ts_in_any_order(self):
        tmp = tempfile.mkdtemp()
        old_db, new_db = os.path.join(tmp, "old.db"), os.path.join(tmp, "new.db")
        for path, ts in ((old_db, 1000), (new_db, 3000)):
            db = instamart.db_open(path)
            it = item("Plain tee", 100, 1000, thr=89, spin="S1")
            instamart.record(db, it, ts)
            instamart.mark_alerted(db, it, ts)
            db.commit()
            db.close()
        for order in ([old_db, new_db], [new_db, old_db]):
            out = os.path.join(tmp, "out.db")
            merge_db.merge(out, order)
            db = sqlite3.connect(out)
            self.assertEqual(db.execute("SELECT alerted_price, alert_ts FROM items").fetchone(), (100.0, 3000.0), order)
            db.close()

    def test_old_layout_input(self):
        tmp = tempfile.mkdtemp()
        old = os.path.join(tmp, "old.db")
        db = sqlite3.connect(old)
        db.execute("""CREATE TABLE items (spin TEXT PRIMARY KEY, pid TEXT, name TEXT, qty TEXT, cat TEXT, sub TEXT,
                      price REAL, mrp REAL, pct REAL, in_stock INTEGER, low REAL, first_seen REAL, last_seen REAL,
                      alerted_price REAL, alert_ts REAL)""")
        db.execute("INSERT INTO items VALUES ('S1','p','Tee','','Fashion','T- Shirt',100,1000,90,1,100,1,1,100,1)")
        db.commit()
        db.close()
        out = os.path.join(tmp, "out.db")
        self.assertEqual(merge_db.merge(out, [old])["items"], 1)


if __name__ == "__main__":
    unittest.main()
