"""Daily category check (17 Dec 2026, user: "add a new workflow which checks if we are missing any categories or any
categories which is not being scanned or any new categories added. Run it once every 24 hrs"; "send to deal radar").

Compares what Instamart shows today with thresholds.json and tells Deal Radar what changed since the last check:
  - new categories (no worker lists them: the catch-all worker scans them at the default minimum)
  - new subcategories (no worker lists them: the category's main worker scans them at its own minimum)
  - categories/subcategories in thresholds.json that Instamart no longer shows (renamed or removed: nobody scans them)
  - categories that failed in every scan run of the last 24 hours (from the scan logs, if given)
It only reports: thresholds.json is never changed. The first check sends the whole picture; later ones only what is new.

Usage: python instamart/audit.py STATE.json [SCAN_LOGS_DIR]
"""
import glob
import json
import os
import re
import sys
from collections import defaultdict

import instamart
import rules

ORIGIN = instamart.ORIGIN


def settings() -> dict:
    """{norm(cat): {"name", "tt", "owner", "subs": {norm(sub): (name, worker, min%)}}} from thresholds.json."""
    d, out = rules.DATA, {}
    for w, wd in d["workers"].items():
        for cat, subs in wd["categories"].items():
            e = out.setdefault(rules.norm(cat), {"name": cat, "tt": d["taxonomy"][cat], "owner": d["owners"].get(cat),
                                                 "subs": {}})
            for s, t in subs.items():
                e["subs"][rules.norm(s)] = (s, w, float(t))
    return out


def owner_min(cat_entry: dict | None) -> tuple[str, float]:
    """Who scans an unlisted subcategory of this category, and at what minimum."""
    if cat_entry and cat_entry.get("owner"):
        w = cat_entry["owner"]
        return w, float(rules.DATA["workers"][w]["default"])
    return rules.CATCH_ALL, rules.DEFAULT


def read_category(client, cat: str, tt: str, sid: str) -> tuple[str, list[str]]:
    """('ok', [subcategory names]) | ('empty', []) when Instamart answered without subcategories twice |
    ('unread', []) when it gave no answer twice (throttled): unknown, never reported as gone."""
    seen_reply = False
    for attempt in range(2):
        data = client.call("GET", f"{ORIGIN}/api/instamart/category-listing/v2?categoryName={instamart.up.quote(cat)}"
                                  f"&taxonomyType={instamart.up.quote(tt)}&offset=0&storeId={sid}&primaryStoreId={sid}"
                                  f"&secondaryStoreId=")
        subs = instamart.subcategories(data) if data else []
        if subs:
            return "ok", [name for _, name in subs]
        seen_reply = seen_reply or bool(data)
        client.sleep(8)
    return ("empty" if seen_reply else "unread"), []


def compare(live_cats: list[tuple[str, str]] | None, pages: dict[str, tuple[str, list[str]]], conf: dict) -> dict:
    """The findings, as sorted lists of plain strings (so two checks can be compared).
    live_cats: Instamart's category list (None if it could not be read); pages: {norm(cat): (status, subs)}."""
    live = {rules.norm(n): n for n, _ in live_cats} if live_cats is not None else None
    builtin = {rules.norm(n): n for n, _ in instamart.CATEGORIES}  # Paan Corner is not in the live list
    f = {"new_categories": [], "new_subcategories": [], "gone_categories": [], "gone_subcategories": [], "unread": []}
    for key, (status, subs) in pages.items():
        e = conf.get(key)
        name = e["name"] if e else (live or {}).get(key) or builtin.get(key, key)
        if status == "unread":
            f["unread"].append(name)
            continue
        if e is None:
            if status == "ok":
                f["new_categories"].append(f"{name} ({len(subs)} subcategories) -> {rules.CATCH_ALL} at {rules.DEFAULT:g}%")
            continue
        if status == "empty":
            if live is None or key not in live:
                f["gone_categories"].append(f"{name} (main worker {e['owner']})")
            continue
        live_subs = {rules.norm(s): s.strip() for s in subs}
        w, m = owner_min(e)
        for k, s in live_subs.items():
            if k not in e["subs"]:
                f["new_subcategories"].append(f"{name} / {s} -> {w} at {m:g}%")
        for k, (s, sw, st) in e["subs"].items():
            if k not in live_subs:
                f["gone_subcategories"].append(f"{name} / {s} ({sw}, {st:g}%)")
    return {k: sorted(set(v)) for k, v in f.items()}


def failed_all_day(log_dir: str) -> list[str]:
    """Categories that failed in every scan run whose logs are in log_dir (one folder per run), when there are 3+ runs."""
    runs = defaultdict(set)   # worker -> runs it took part in
    fails = defaultdict(set)  # (worker, category) -> runs it failed in
    for f in glob.glob(os.path.join(log_dir, "**", "*.jsonl"), recursive=True):
        run = os.path.relpath(f, log_dir).split(os.sep)[0]
        try:
            lines = open(f, encoding="utf-8").read().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("event") == "run_done":
                runs[e.get("worker")].add(run)
            elif e.get("event") == "im_category_failed":
                fails[(e.get("worker"), e.get("category"))].add(run)
    return sorted(f"{c} ({w}, all {len(r)} runs)" for (w, c), r in fails.items()
                  if len(runs[w]) >= 3 and r >= runs[w])


# 17 Dec 2026 (user: "the msg should look more understandable and with some icons/emojis")
TITLES = {
    "new_categories": "🆕 New categories\n✅ Already scanned automatically, at the default minimum:",
    "new_subcategories": "🆕 New subcategories\n✅ Already scanned automatically, by the category's worker at its minimum:",
    "gone_categories": "🚫 Categories that disappeared\n❗ These are NOT scanned (renamed or removed by Instamart):",
    "gone_subcategories": "🗑️ Old subcategory names Instamart no longer shows\nℹ️ Nothing lost: their products appear under the new names:",
    "failed_all_day": "❌ Failed in every scan in the last 24 hours\n❗ These were NOT scanned today:",
}


def _pretty(x: str) -> str:
    """'Cat / Sub -> worker at 70%' -> 'Cat › Sub  (worker, 70%)'; other findings just get the › arrow."""
    x = x.replace(" / ", " › ")
    return re.sub(r" -> (\w+) at ([\d.]+%)$", r"  (\1, \2)", x)


def report(findings: dict, prev: dict | None, checked: tuple[int, int], live_read: bool) -> str:
    """The Telegram text: everything on the first check, then only findings that were not there last time.
    '' when nothing is new."""
    lines = []
    for k, title in TITLES.items():
        items = findings.get(k, [])
        if prev is not None:
            items = [x for x in items if x not in set(prev.get(k, []))]
        if items:
            lines += ["", title] + [f"  • {_pretty(x)}" for x in items[:25]] + (
                [f"  • … and {len(items) - 25} more"] if len(items) > 25 else [])
    if not lines:
        return ""
    head = ["🧭 Instamart daily category check",
            "📋 First check: everything found" if prev is None else "📋 What changed since yesterday"]
    missed = findings.get("gone_categories") or findings.get("failed_all_day")
    foot = ["", f"🔎 Checked {checked[0]} categories and {checked[1]} subcategories.",
            "⚠️ Some categories are NOT being scanned: see ❗ above." if missed else
            "👍 Everything Instamart shows is being scanned."]
    if not live_read:
        foot.append("⚠️ Instamart's category list could not be read today: new categories may be missing.")
    if findings.get("unread"):
        foot.append(f"⏳ Could not read (busy): {', '.join(findings['unread'][:10])}")
    return "\n".join(head + lines + foot)


def main() -> None:
    state_path = sys.argv[1]
    log_dir = sys.argv[2] if len(sys.argv) > 2 else ""
    sid = instamart.store_id()
    conf = settings()
    client = instamart.BrowserClient(gap_s=instamart.GAP_S) if instamart.USE_BROWSER else instamart.Client(gap_s=instamart.GAP_S)
    try:
        live = None
        for _ in range(3):
            got = instamart.footer_categories(client.call("GET", f"{ORIGIN}/api/instamart/im-footer") or {})
            if len(got) >= 10:
                live = got
                break
            client.sleep(10)
        # every category: today's live list, our settings, and the built-in list
        todo: dict[str, tuple[str, str]] = {}
        for n, tt in (live or []):
            todo.setdefault(rules.norm(n), (n, tt))
        for key, e in conf.items():
            todo[key] = (e["name"], e["tt"])  # our spelling (the live list drops commas)
        for n, tt in instamart.CATEGORIES:
            todo.setdefault(rules.norm(n), (n, tt))
        pages = {}
        for key, (n, tt) in todo.items():
            pages[key] = read_category(client, n, tt, sid)
            instamart.slog.info("audit_category", category=n, status=pages[key][0], subcategories=len(pages[key][1]))
    finally:
        client.close()
    findings = compare(live, pages, conf)
    findings["failed_all_day"] = failed_all_day(log_dir) if log_dir and os.path.isdir(log_dir) else []
    try:
        prev = json.loads(open(state_path, encoding="utf-8").read())
    except (OSError, ValueError):
        prev = None
    checked = (sum(1 for s, _ in pages.values() if s == "ok"), sum(len(subs) for _, subs in pages.values()))
    text = report(findings, prev, checked, live is not None)
    instamart.slog.info("audit_done", live_categories=len(live or []), **{k: len(v) for k, v in findings.items()},
                        message=bool(text))
    print(json.dumps(findings, indent=1))
    if text:
        print(text)
        if not instamart.send_telegram(text):
            instamart.slog.warn("audit_send_failed")
            sys.exit(1)  # state not saved, so the next check sends it again
    save = {k: v for k, v in findings.items() if k != "unread"}
    if prev:  # a category that could not be read today keeps last time's findings, so they are not sent again
        for k in save:
            keep = [x for x in prev.get(k, []) if any(x.startswith(u + " ") for u in findings["unread"])]
            save[k] = sorted(set(save[k]) | set(keep))
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(save, fh, indent=1)


if __name__ == "__main__":
    main()
