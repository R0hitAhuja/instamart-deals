"""Alert rules from thresholds.json: which worker scans which subcategory, the minimum % off per subcategory,
per-brand minimums and price caps, and the key that groups variants (sizes, colours) of one product."""
import json
import re
from pathlib import Path

DATA = json.loads((Path(__file__).resolve().parent / "thresholds.json").read_text(encoding="utf-8"))
DEFAULT = float(DATA["default"])
CATCH_ALL = "household"  # also scans any live category no worker lists, at DEFAULT


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def worker_plan(worker: str) -> list[dict]:
    """[{cat, tt, subs: {norm(sub): min_pct}, fallback}] for one worker. fallback is the min % for a live subcategory
    that no worker lists (only the category's owner scans those), else None."""
    wd = DATA["workers"][worker]
    plan = []
    for cat, subs in wd["categories"].items():
        owner = DATA["owners"].get(cat) == worker
        # 17 Dec 2026: the owner's fallback used to catch other workers' listed subcategories too (household scanned
        # lifestyle's Cookware at 70 instead of 85, and both sent the same headphones). Those are now left alone.
        taken = {norm(s) for w, od in DATA["workers"].items() if w != worker
                 for s in od["categories"].get(cat, {})}
        plan.append({"cat": cat, "tt": DATA["taxonomy"][cat], "subs": {norm(s): float(t) for s, t in subs.items()},
                     "fallback": float(wd["default"]) if owner else None, "taken": taken})
    return plan


def known_categories() -> set[str]:
    return {norm(c) for wd in DATA["workers"].values() for c in wd["categories"]}


def sub_threshold(entry: dict, sub: str) -> float | None:
    """Min % off for this live subcategory in this worker's plan entry, or None if another worker scans it."""
    t = entry["subs"].get(norm(sub))
    if t is not None:
        return t
    return None if norm(sub) in entry.get("taken", ()) else entry["fallback"]


# ---------- brand rules ----------

_LIGHTING = re.compile(r"\b(bulb|bulbs|batten|battens|tubelight|tube\s*light|b22|e27|e14|cfl|night\s*lamp|led\s*light|"
                       r"spot\s*light|downlight|string\s*light|fairy\s*light|strip\s*light|rope\s*light)\b|"
                       r"\b\d+\s*w\s+(?:round\s+)?(?:led\s+)?bulb\b", re.I)


def _pattern(key: str) -> re.Pattern:
    p = re.escape(key)
    p = p.replace(r"\@", r"[\s@]+").replace(r"\-", r"[\s\-]+").replace(r"\&", r"(?:&|and)").replace(r"\ ", r"[\s\-_]+")
    return re.compile(rf"(^|[^a-zA-Z0-9]){p}([^a-zA-Z0-9]|$)", re.I)


_BRANDS = sorted(((k, float(v), _pattern(k.lower().strip())) for k, v in DATA["brands"].items() if k.strip()),
                 key=lambda x: -len(x[0]))
_CAPS = [(k, float(v), _pattern(k.lower().strip())) for k, v in DATA["brand_max_prices"].items() if k.strip()]


def _brand_hit(key: str, pat: re.Pattern, brand: str, name: str) -> bool:
    k = key.lower().strip()
    if brand and brand not in ("instamart", "swiggy") and (brand == k or k in brand or brand in k):
        return True
    return bool(pat.search(name) or pat.search(brand))


def brand_threshold(it: dict) -> tuple[str, float] | None:
    """(brand, min % off) when a brand rule applies to this product, else None. Same guards as the source rules:
    Capsicum the vegetable, ant killers, 'noise cancellation', plush toys, and Philips/Bajaj/etc. appliances."""
    brand, name = (it.get("brand") or "").strip().lower(), (it.get("name") or "").strip().lower()
    cat, sub = (it.get("cat") or "").lower(), (it.get("sub") or "").lower()
    for key, thr, pat in _BRANDS:
        k = key.lower().strip()
        if k == "capsicum" and (any(w in cat or w in sub for w in ("vegetable", "produce", "fresh"))
                                or re.search(r"\b(?:green|red|yellow)\s+capsicum\b|\bcapsicum\s*[-–(]?\s*(?:green|red|yellow|shimla)\b|\bshimla\s*mirch\b", name)):
            continue
        if k == "ant":
            if (re.search(r"\b(pest|insect|cockroach|roach|mosquito|bug|termite|lizard|rat|rodent)\b", name)
                    or re.search(r"\bant\s*(?:&|\band\b)?\s*.*?(killer|repellent|spray|chalk|bait|trap|powder)\b", name)
                    or "pest" in cat):
                continue
            if not (brand == "ant" or brand.startswith("ant ") or re.search(r"\bant\b", name)):
                continue
        if k == "noise" and brand != "noise" and re.search(
                r"\b(active\s+noise|noise\s+(?:cancellation|cancelling|reduction|isolation|maker|makers))\b", name):
            continue
        if k == "plush" and brand != "plush" and re.search(
                r"\b(toy|toys|teddy|bear|cushion|cushions|pillow|pillows|blanket|blankets|throw|carpet|rug|slippers|velvet|fleece|plushie|plushies)\b", name):
            continue
        if k in ("philips", "bajaj", "syska", "havells", "wipro") and not _LIGHTING.search(name):
            continue
        if _brand_hit(key, pat, brand, name):
            return key, thr
    return None


def brand_price_cap(it: dict) -> tuple[str, float] | None:
    brand, name = (it.get("brand") or "").strip().lower(), (it.get("name") or "").strip().lower()
    for key, cap, pat in _CAPS:
        if _brand_hit(key, pat, brand, name):
            return key, cap
    return None


# ---------- one key for all variants of a product ----------

_MEASURE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:ml|l|ltr|litres?|g|gm|gms|grams?|kg|kgs|pcs|pieces?|pack|units?)\b", re.I)


def _name_key(name: str) -> str:
    s = (name or "").strip().lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"[-\s,]+(?:uk\s*\d+|\d+\s*uk)\b", " ", s)
    s = re.sub(r"[-\s,]+(?:xs|s|m|l|xl|xxl|xxxl)\b", " ", s)
    s = re.sub(r"\b\d+\s*w\b|\b\d+\s*pieces?\b|\b\d+k\b", " ", s)
    return re.sub(r"[-_,\s]+", " ", s).strip()


def variant_key(it: dict) -> str:
    """Sizes and colours of one product share a key; different pack sizes (200 ml vs 1 l) do not. A size like 'XL' or
    'UK 8' in the quantity field is not a pack size, so it is ignored."""
    m = _MEASURE.search(it.get("qty") or "") or _MEASURE.search(it.get("name") or "")
    pack = re.sub(r"\s+", "", m.group(0).lower()) if m else ""
    base = f"pid:{it['ppid']}" if it.get("ppid") else f"name:{_name_key(it.get('name'))}"
    return f"{base}:{pack}" if pack else base
