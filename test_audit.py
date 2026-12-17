"""Offline tests for the daily category check (audit.py). Run: python -m unittest -v"""
import json
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("LOG_DIR", tempfile.mkdtemp())
os.environ["IM_STORE_ID"] = "1"

import audit  # noqa: E402
import rules  # noqa: E402

CONF = audit.settings()


def all_ok():
    """Every category in our settings, with exactly the subcategories we list."""
    return {k: ("ok", [s for s, _, _ in e["subs"].values()]) for k, e in CONF.items()}


def live_list():
    return [(e["name"], e["tt"]) for e in CONF.values()]


class Compare(unittest.TestCase):
    def test_nothing_changed(self):
        f = audit.compare(live_list(), all_ok(), CONF)
        self.assertEqual({k: v for k, v in f.items() if v}, {})

    def test_new_category(self):
        pages = all_ok()
        pages["gardenstore"] = ("ok", ["Seeds", "Pots"])
        f = audit.compare(live_list() + [("Garden Store", "IM Meatsy")], pages, CONF)
        self.assertEqual(f["new_categories"], [f"Garden Store (2 subcategories) -> {rules.CATCH_ALL} at 70%"])

    def test_builtin_category_keeps_its_name(self):
        pages = all_ok()
        pages["testcorner"] = ("ok", ["Mouth Fresheners"])
        with mock.patch.object(audit.instamart, "CATEGORIES", audit.instamart.CATEGORIES + [("Test Corner", "taxonomy 10")]):
            f = audit.compare(live_list(), pages, CONF)  # in the built-in list only, not in Instamart's live list
        self.assertTrue(f["new_categories"][0].startswith("Test Corner (1 subcategories)"))

    def test_new_subcategory_goes_to_owner(self):
        pages = all_ok()
        status, subs = pages[rules.norm("Fashion")]
        pages[rules.norm("Fashion")] = (status, subs + ["Rain Wear"])
        f = audit.compare(live_list(), pages, CONF)
        owner = rules.DATA["owners"]["Fashion"]
        self.assertEqual(f["new_subcategories"],
                         [f"Fashion / Rain Wear -> {owner} at {rules.DATA['workers'][owner]['default']:g}%"])

    def test_gone_subcategory(self):
        pages = all_ok()
        status, subs = pages[rules.norm("Fashion")]
        pages[rules.norm("Fashion")] = (status, subs[1:])
        f = audit.compare(live_list(), pages, CONF)
        self.assertEqual(len(f["gone_subcategories"]), 1)
        self.assertTrue(f["gone_subcategories"][0].startswith(f"Fashion / {subs[0]} ("))

    def test_gone_category_needs_both_signs(self):
        pages = all_ok()
        pages[rules.norm("Masalas")] = ("empty", [])
        still_listed = audit.compare(live_list(), pages, CONF)
        self.assertEqual(still_listed["gone_categories"], [])  # Instamart still lists it: a bad reply, not gone
        dropped = audit.compare([c for c in live_list() if c[0] != "Masalas"], pages, CONF)
        self.assertEqual(len(dropped["gone_categories"]), 1)

    def test_throttled_is_never_gone(self):
        pages = all_ok()
        pages[rules.norm("Masalas")] = ("unread", [])
        f = audit.compare([c for c in live_list() if c[0] != "Masalas"], pages, CONF)
        self.assertEqual((f["gone_categories"], f["gone_subcategories"], f["unread"]), ([], [], ["Masalas"]))

    def test_live_list_unreadable(self):
        f = audit.compare(None, all_ok(), CONF)
        self.assertEqual({k: v for k, v in f.items() if v}, {})


class Report(unittest.TestCase):
    def test_first_check_sends_everything(self):
        text = audit.report({"new_categories": ["A"], "gone_subcategories": ["B / C (x, 70%)"]}, None, (40, 300), True)
        self.assertIn("First check", text)
        self.assertIn("• A", text)
        self.assertIn("• B › C", text)

    def test_only_new_findings_later(self):
        prev = {"new_categories": ["A"]}
        self.assertEqual(audit.report({"new_categories": ["A"]}, prev, (40, 300), True), "")
        text = audit.report({"new_categories": ["A", "Z"]}, prev, (40, 300), True)
        self.assertIn("• Z", text)
        self.assertNotIn("• A", text)

    def test_says_when_something_is_not_scanned(self):
        ok = audit.report({"new_subcategories": ["X / Y -> treats at 70%"]}, None, (40, 300), True)
        self.assertIn("• X › Y  (treats, 70%)", ok)
        self.assertIn("Everything Instamart shows is being scanned", ok)
        bad = audit.report({"gone_categories": ["Masalas (main worker grocery)"]}, None, (40, 300), True)
        self.assertIn("NOT being scanned", bad)

    def test_unreadable_list_is_said(self):
        text = audit.report({"new_subcategories": ["X / Y -> w at 70%"]}, None, (40, 300), False)
        self.assertIn("could not be read", text)


class FailedAllDay(unittest.TestCase):
    def write(self, base, run, worker, failed):
        os.makedirs(os.path.join(base, run, "art"), exist_ok=True)
        with open(os.path.join(base, run, "art", f"{worker}.jsonl"), "w", encoding="utf-8") as fh:
            for c in failed:
                fh.write(json.dumps({"worker": worker, "event": "im_category_failed", "category": c}) + "\n")
            fh.write(json.dumps({"worker": worker, "event": "run_done"}) + "\n")

    def test_only_every_run(self):
        t = tempfile.mkdtemp()
        for r in ("1", "2", "3"):
            self.write(t, r, "grocery", ["Masalas"] + (["Oils and Ghee"] if r != "2" else []))
        self.assertEqual(audit.failed_all_day(t), ["Masalas (grocery, all 3 runs)"])

    def test_needs_three_runs(self):
        t = tempfile.mkdtemp()
        for r in ("1", "2"):
            self.write(t, r, "grocery", ["Masalas"])
        self.assertEqual(audit.failed_all_day(t), [])


class ReadCategory(unittest.TestCase):
    class C:
        def __init__(self, replies):
            self.replies = list(replies)

        def sleep(self, s):
            pass

        def call(self, method, url, body=None):
            return self.replies.pop(0)

    def page(self, *names):
        return {"cards": [{"deepLink": f"/api/v1/instamart/category_listing_filter?filterName={n}&filterId={i}"}
                          for i, n in enumerate(names)]}

    def test_statuses(self):
        self.assertEqual(audit.read_category(self.C([self.page("A", "B")]), "X", "t", "1"), ("ok", ["A", "B"]))
        self.assertEqual(audit.read_category(self.C([None, self.page("A")]), "X", "t", "1"), ("ok", ["A"]))
        self.assertEqual(audit.read_category(self.C([None, None]), "X", "t", "1"), ("unread", []))
        self.assertEqual(audit.read_category(self.C([{"statusCode": 1}, None]), "X", "t", "1"), ("empty", []))


if __name__ == "__main__":
    unittest.main()
