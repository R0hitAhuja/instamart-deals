"""Offline tests for amazon/amazon.py: a fake store, a temp database, no network. Run: python amazon/test_amazon.py
(19 Dec 2026 audit: bars, early alerts, repeat alerts, dry run, unlisted products, cookies)."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import amazon as a

FAIL = []
def check(name, got, want):
    ok = got == want
    print(("ok  " if ok else "FAIL"), name, "" if ok else f"-> got {got!r}, want {want!r}")
    if not ok:
        FAIL.append(name)

def P(asin, title, price, mrp, stock=True):
    return {"asin": asin, "title": title, "buyingPrice": {"amount": price}, "listPrice": {"amount": mrp},
            "availability": {"type": "IN_STOCK" if stock else "OUT_OF_STOCK"}}

class FakeStore:
    """Categories: id -> (top-level title, title, is leaf, products). One tree, as Amazon returns it."""
    def __init__(self, cats, order):
        self.cats, self.order = cats, order
        self.requests = self.throttled = 0
        self.renewed, self.home_nodes, self.brand_id, self.gap = set(), set(), "X", 0
    def find_store(self): return "X"
    def storefront_nodes(self): return set()
    def read_category(self, node):
        time.sleep(0.01 * self.order.index(node))  # read in `order`
        root, title, leaf, prods = self.cats[node]
        self.requests += 1
        tree = [{"nodeId": n, "title": c[0], "children": [{"nodeId": k, "title": v[1], "children": []}
                 for k, v in self.cats.items() if v[0] == c[0] and v[2]]}
                for n, c in self.cats.items() if not c[2]]
        return prods, tree, False

def fresh_db():
    return a.db_open(os.path.join(tempfile.mkdtemp(), "t.db"))

def run(db, store, mode="send"):
    a.MODE = mode
    a.SEED_NODES = list(store.cats)
    sent = []
    def send(text):
        sent.append((time.time(), text))
        return True
    st = a.run_once(db, store=store, send=send)
    return st, sent

def item(name, pct, places, price=100.0, stock=True, brand=None):
    return dict(id="T", name=name, brand=brand or a.brand_of(name), price=price, mrp=round(price / (1 - pct / 100), 2),
                discount=pct, outOfStock=not stock, places=places)

# ---- 1. bars -------------------------------------------------------------------------------------------------------
print("\n== bars")
B = lambda name, pct, places, **k: a.is_deal(item(name, pct, places, **k))
check("Dairy at 50 alerts", B("Amul Cheese Slices", 50, {("Dairy, Bread & Eggs", "Cheese")}), True)
check("Dairy at 49 does not", B("Amul Cheese Slices", 49, {("Dairy, Bread & Eggs", "Cheese")}), False)
check("Home Lifestyle 89 does not", B("Unity Door Bumper", 89, {("Home Lifestyle", "Home Needs")}), False)
check("Home Lifestyle 90 alerts", B("Unity Door Bumper", 90, {("Home Lifestyle", "Home Needs")}), True)
check("Fashion 85 does not", B("Athco Shoes", 85, {("Fashion Store", "Shoes")}), False)
check("Baby Care 70 alerts", B("Pampers Pants", 70, {("Baby Care", "Diapers")}), True)
check("lowest bar wins (90 vs Kitchen 85)", B("CRAE Kitchen Scale", 86, {("Electronics Store", "x"), ("Kitchen Utilities", "y")}), True)
check("...84 does not", B("CRAE Kitchen Scale", 84, {("Electronics Store", "x"), ("Kitchen Utilities", "y")}), False)
check("Kitchen Utilities 84 does not", B("Cello Chopper", 84, {("Kitchen Utilities", "x")}), False)
check("Vehicle Accessories 89 does not", B("Grand Pitstop Holder", 89, {("Vehicle Accessories", "x")}), False)
check("Petcare & accessories 85 alerts", B("Foodie Puppies Wipes", 85, {("Petcare & accessories", "x")}), True)
check("Pet Supplies stays 70", B("Plain Dog Food", 70, {("Pet Supplies", "Dog Food")}), True)
check("collection only (Deal Zone) needs 85", B("Thing", 84, {("Deal Zone", "Top Deals")}), False)
check("collection only (Deal Zone) 85 alerts", B("Thing", 85, {("Deal Zone", "Top Deals")}), True)
check("collection only, unknown collection -> 85", B("Safari Backpack", 75, {("Travel Essentials", "Bag Packs")}), False)
check("collection only Snacks -> 60", B("Tasty Bhujia", 60, {("Snacks", "Snacks")}), True)
check("collection only Health Care -> 60", B("Plain Plasters", 60, {("Travel Essentials", "Health Care")}), True)
check("collection only: lowest of its collections", B("Tasty Bhujia", 60, {("Snacks", "x"), ("Party Hub", "y")}), True)
check("a real category beats collection-only bars", B("Tasty Bhujia", 60, {("Snacks", "x"), ("Indian Snacks", "y")}), True)
check("no places -> default 70", B("Thing", 69, set()), False)
check("collection sub override 90", B("Boat Cable", 80, {("Travel Essentials", "Adapter & Cables")}), False)
check("Amazon Basics capped at 70", B("Amazon Basics Notebook", 74, {("Stationery & Books", "Notebooks")}), True)
check("Amazon Basics 69 no", B("Amazon Basics Notebook", 69, {("Stationery & Books", "Notebooks")}), False)
check("SFT needs 90 (Amazon-only brand bar)", B("SFT Sunflower Seeds 1 Kg", 85, {("Indian Snacks", "Seeds")}), False)
check("SFT 90 alerts", B("SFT Sunflower Seeds 1 Kg", 90, {("Indian Snacks", "Seeds")}), True)
check("SFT bar does not catch other words", B("Softouch Wipes", 60, {("Tissues & Napkins", "x")}), True)
check("Instamart brand bars still load", len(a.BRAND_PCT) > 100, True)
check("inflated brand needs 85", B("boAt Airdopes 141", 80, {("Pet Supplies", "x")}), False)
check("imitation word needs 85", B("Imitation Necklace Set", 80, {("Pet Supplies", "x")}), False)
check("pooja word needs 96", B("Desidiya String Lights", 95, {("Pet Supplies", "x")}), False)
check("trinket over 15 never", B("Brass Pooja Thali", 99, {("Pet Supplies", "x")}, price=50), False)
check("price <= 5 always", B("Parle-G Mini", 10, {("Biscuits & Bakery", "x")}, price=5), True)
check("out of stock never", B("Amul Cheese Slices", 90, {("Dairy, Bread & Eggs", "x")}, stock=False), False)
check("unknown new category -> 70", B("New Thing", 70, {("Brand New Category", "x")}), True)

# ---- 2. a whole run: early alerts, no double send, dry run, unlisted ---------------------------------------------
print("\n== runs")
cats = {
    "1": ("Electronics Store", "Electronics Store", False, [P("S1", "CRAE Kitchen Scale", 13, 100)]),   # 87% off
    "2": ("Deal Zone", "Deal Zone", False, [P("S1", "CRAE Kitchen Scale", 13, 100), P("D1", "Odd Gadget", 13, 100)]),
    "3": ("Kitchen Utilities", "Kitchen Utilities", False, [P("S1", "CRAE Kitchen Scale", 13, 100),
                                                              P("K1", "Cello Chopper", 13, 100)]),
    "4": ("Dairy, Bread & Eggs", "Dairy, Bread & Eggs", False, [P("M1", "Amul Cheese Slices", 50, 100),
                                                                 P("M2", "Amul Butter", 90, 100)]),
}
store = FakeStore(cats, ["1", "2", "3", "4"])
db = fresh_db()
db.execute("INSERT INTO meta VALUES ('seeded','1')"); db.execute("INSERT INTO meta VALUES ('dry_run_marks_cleared','0')")
st, sent = run(db, store)
names = [t.splitlines()[2] for _, t in sent]
check("sends scale, chopper, cheese, and the collection-only gadget (85)", sorted(n.split(": ", 1)[1] for n in names),
      ["Amul Cheese Slices", "CRAE Kitchen Scale", "Cello Chopper", "Odd Gadget"])
check("each sent once", len(names), len(set(names)))
check("butter (10% off) not sent", any("Butter" in n for n in names), False)
st2, sent2 = run(db, store)
check("second run sends nothing (already alerted)", len(sent2), 0)
cats["4"][3][0]["buyingPrice"]["amount"] = 47   # cheese 3 rupees lower: 6% under 50, re-alerts
st3, sent3 = run(db, store)
check("re-alert after 5%+ drop", [t.splitlines()[2] for _, t in sent3], ["53% Off: Amul Cheese Slices"])
check("history line on re-alert", any("Previous: 50" in t for _, t in sent3), True)

print("\n== dry run")
db2 = fresh_db()
st, sent = run(db2, FakeStore(cats, ["1", "2", "3", "4"]), mode="log")
check("dry run lists deals", st["deals"] > 0, True)
check("dry run marks nothing as sent", db2.execute("select count(alerted_price) from items").fetchone()[0], 0)
check("dry run does not seed", a.seeded(db2), False)
st, sent = run(db2, FakeStore(cats, ["1", "2", "3", "4"]), mode="send")
check("first live pass after a dry run is silent", len(sent), 0)
check("...and seeds", a.seeded(db2), True)

print("\n== dry-run marks migration")
db3 = fresh_db()
db3.execute("INSERT INTO meta VALUES ('seeded','1')")
db3.execute("INSERT INTO items (id,name,brand,price,mrp,pct,in_stock,alerted_price,alert_ts) VALUES "
            "('S1','CRAE Kitchen Scale','CRAE',23,100,77,1,23,1797604000)")
st, sent = run(db3, FakeStore(cats, ["1", "2", "3", "4"]))
check("held-back dry-run deal is sent once re-armed", any("CRAE" in t for _, t in sent), True)
st, sent = run(db3, FakeStore(cats, ["1", "2", "3", "4"]))
check("migration runs once", any("CRAE" in t for _, t in sent), False)

print("\n== unlisted products")
del cats["4"][3][1]   # butter disappears from the store
run(db, FakeStore(cats, ["1", "2", "3", "4"]))
check("unlisted product no longer in stock", db.execute("select in_stock from items where id='M2'").fetchone()[0], 0)

print("\n== early alert order")
# the scale is first seen in Electronics (90): must wait until Kitchen Utilities (85) is read, never alert earlier.
# One worker, so categories finish in order (with 4 in flight the next one can finish first: a timing race, not a bug).
cats2 = {k: (v[0], v[1], v[2], [dict(p) for p in v[3]]) for k, v in cats.items()}
db4 = fresh_db(); db4.execute("INSERT INTO meta VALUES ('seeded','1')"); db4.execute("INSERT INTO meta VALUES ('dry_run_marks_cleared','0')")
logged = []
orig, orig_crawl = a.slog.info, a.crawl
a.slog.info = lambda ev, **k: (logged.append((ev, k)), orig(ev, **k))[1]
a.crawl = lambda *x, **k: orig_crawl(*x, **{**k, "workers": 1})
run(db4, FakeStore(cats2, ["1", "2", "3", "4"]))
a.slog.info, a.crawl = orig, orig_crawl
order = [k.get("node") if e == "az_category" else ("DEAL " + k["title"]) for e, k in logged if e in ("az_category", "az_deal")]
i_scale, i_kitchen = order.index("DEAL CRAE Kitchen Scale"), order.index("3")
check("scale alerted after Kitchen Utilities is read, before the next category", i_kitchen < i_scale < order.index("4"), True)
check("cheese alerted during the crawl, before the end", order.index("DEAL Amul Cheese Slices") < len(order), True)

print("\n== near misses")
NI = lambda name, pct, places, **k: item(name, pct, places, **k)
check("rule: category", a.bar_source(NI("Cello Chopper", 75, {("Kitchen Utilities", "x"), ("Electronics Store", "y")})),
      (85.0, "category", "Kitchen Utilities"))
check("rule: collection only", a.bar_source(NI("Safari Bag", 75, {("Travel Essentials", "Bag Packs")}))[:2], (85.0, "collection"))
check("rule: brand (SFT)", a.bar_source(NI("SFT Makhana", 75, {("Chips & Munchies", "x")}))[:2], (90.0, "brand"))
check("rule: imitation word", a.bar_source(NI("Imitation Necklace", 75, {("Pet Supplies", "x")}))[:2], (85.0, "imitation_word"))
check("rule: trusted brand", a.bar_source(NI("Amazon Basics Tripod", 65, {("Electronics Store", "x")}))[:2], (70.0, "trusted_brand"))
check("rule: subcategory override", a.bar_source(NI("Boat Cable", 80, {("Travel Essentials", "Adapter & Cables")})),
      (90.0, "category", "Travel Essentials > Adapter & Cables"))
check("near miss: 75 vs 85", a.is_near_miss(NI("Cello Chopper", 75, {("Kitchen Utilities", "x")})), True)
check("near miss: 70 vs 85 (edge)", a.is_near_miss(NI("Cello Chopper", 70, {("Kitchen Utilities", "x")})), True)
check("not near: 69 vs 85", a.is_near_miss(NI("Cello Chopper", 69, {("Kitchen Utilities", "x")})), False)
check("a deal is not a near miss", a.is_near_miss(NI("Cello Chopper", 86, {("Kitchen Utilities", "x")})), False)
check("out of stock is not", a.is_near_miss(NI("Cello Chopper", 80, {("Kitchen Utilities", "x")}, stock=False)), False)
check("trinket over its price cap is not", a.is_near_miss(NI("Brass Pooja Thali", 80, {("Pet Supplies", "x")}, price=50)), False)
ncats = {"1": ("Kitchen Utilities", "Kitchen Utilities", False, [P("N1", "Cello Chopper", 25, 100),    # 75%: near
                                                                 P("N2", "Plain Ladle", 60, 100)]),     # 40%: not
         "2": ("Dairy, Bread & Eggs", "Dairy, Bread & Eggs", False, [P("N3", "Amul Cheese", 60, 100)])}  # 40% vs 50: near
db5 = fresh_db(); db5.execute("INSERT INTO meta VALUES ('seeded','1')"); db5.execute("INSERT INTO meta VALUES ('dry_run_marks_cleared','0')")
logged = []
a.slog.info = lambda ev, **k: (logged.append((ev, k)), orig(ev, **k))[1]
run(db5, FakeStore(ncats, ["1", "2"]))
summ = [k for e, k in logged if e == "az_near_miss_summary"]
check("summary line logged", len(summ), 1)
check("two new near misses", summ[0]["new"] if summ else None, 2)
check("stored with rule and bar category", sorted(tuple(r) for r in db5.execute(
    "select id, pct, need, rule, bar_cat, seen from near_miss")),
    [("N1", 75.0, 85.0, "category", "Kitchen Utilities", 1), ("N3", 40.0, 50.0, "category", "Dairy, Bread & Eggs", 1)])
logged.clear(); run(db5, FakeStore(ncats, ["1", "2"]))
summ = [k for e, k in logged if e == "az_near_miss_summary"]
check("same price next scan: not new, seen bumped", (summ[0]["new"], db5.execute(
    "select seen from near_miss where id='N1'").fetchone()[0]), (0, 2))
ncats["1"][3][0]["buyingPrice"]["amount"] = 22   # 78% off: a new price is a new near miss
logged.clear(); run(db5, FakeStore(ncats, ["1", "2"]))
a.slog.info = orig
check("new price recorded again", db5.execute("select count(*) from near_miss where id='N1'").fetchone()[0], 2)
check("near misses never alert", db5.execute("select count(alerted_price) from items").fetchone()[0], 0)

print("\n== cookies")
s = a.AmazonNow(cookie='session-id=1; x-acbin="ab@c"; at-acbin=Atza|x=y')
check("cookie parsing keeps quotes and '=' in values", s.jar, {"session-id": "1", "x-acbin": '"ab@c"', "at-acbin": "Atza|x=y"})

print("\nFAILED:", FAIL or "none")
sys.exit(1 if FAIL else 0)
