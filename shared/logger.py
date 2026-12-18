"""Structured logging for every worker (26 Nov 2026, user: "do we have standardized structured logging? If not can we
make it" -> "Yes build it and also name the workers properly").

Every event is one line on stdout (and logs/<worker>.log), always in the same shape:

    2026-11-26 21:31:18  WARN   tech       blocked        site=amazon.ie page=3 kind=akamai

    date time  LEVEL  worker  event  then key=value details (values with spaces are quoted)

and the same event as one JSON object per line in logs/<worker>.jsonl, which programs (the /status bot, the Logs page,
block counts) read instead of guessing from text. Levels: INFO (normal progress), WARN (a block, a retry, a failed
band: the worker carries on), ERROR (something broke: an exception, a crash).

    import logger as slog
    slog.info("scan_done", pages=565, blocks=1, alerts=7)
    slog.warn("blocked", site="amazon.ie", kind="akamai", page=3)
    slog.error("crash", error="ValueError: ...")

The worker name comes from WORKER (set by the workflow), else the script's name.
"""
import json
import re
import os
import sys
import threading
import time
import traceback
from pathlib import Path

LOG_DIR = Path(os.getenv("LOG_DIR", Path(__file__).resolve().parent.parent / "logs"))
WORKER = os.getenv("WORKER") or Path(sys.argv[0]).stem or "worker"
LEVELS = ("INFO", "WARN", "ERROR")
_lock = threading.Lock()
_TESTING = "pytest" in sys.modules  # tests: text lines only, no .jsonl files in the real logs/ folder
_log_file = None  # opened on first write; writes the .log text file directly (no stdout redirect needed on Windows)


def _fmt(v) -> str:
    if isinstance(v, float):
        v = f"{v:.2f}".rstrip("0").rstrip(".")
    s = str(v)
    return '"' + s.replace('"', "'") + '"' if (" " in s or not s) else s


def line(ts: float, level: str, worker: str, event: str, fields: dict) -> str:
    """The text form of one event (also used by tests and readers)."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    kv = " ".join(f"{k}={_fmt(v)}" for k, v in fields.items() if v is not None)
    return f"{stamp}  {level:<5}  {worker:<11}  {event:<14} {kv}".rstrip()


def event(level: str, name: str, **fields) -> dict:
    """Log one event: a text line on stdout and a JSON line in logs/<worker>.jsonl. Never raises."""
    level = level.upper() if level.upper() in LEVELS else "INFO"
    ts = time.time()
    rec = {"ts": round(ts, 3), "level": level, "worker": WORKER, "event": name,
           **{k: v for k, v in fields.items() if v is not None}}
    with _lock:
        text = line(ts, level, WORKER, name, fields)
        try:
            print(text, flush=True)
        except Exception:
            pass
        if _TESTING:
            return rec
        try:
            LOG_DIR.mkdir(exist_ok=True)
            global _log_file
            if _log_file is None:
                _log_file = open(LOG_DIR / f"{WORKER}.log", "a", encoding="utf-8")
            _log_file.write(text + "\n")
            _log_file.flush()
        except Exception:
            pass
        try:
            with open(LOG_DIR / f"{WORKER}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass
    return rec


def info(name: str, **fields) -> dict:
    return event("INFO", name, **fields)


def warn(name: str, **fields) -> dict:
    return event("WARN", name, **fields)


def error(name: str, **fields) -> dict:
    return event("ERROR", name, **fields)


_TROUBLE = re.compile(r"fail|blocked|error|not set|could not|refused|timed out", re.I)


def note(text: str, **fields) -> dict:
    """A free-text message that has no event of its own yet (the workers' many small messages): event "note", level
    WARN when it reads like trouble ("failed", "blocked", "error" ...; "0 failed" doesn't count), else INFO."""
    text = " ".join(text.split())  # one line
    level = "WARN" if _TROUBLE.search(re.sub(r"\b0 (failed|blocked)", "", text)) else "INFO"
    return event(level, "note", text=text, **fields)


def read(worker: str, since: float = 0.0, tail_bytes: int = 5_000_000) -> list[dict]:
    """Events of one worker newer than `since` (epoch seconds), oldest first, from the end of its .jsonl file."""
    path = LOG_DIR / f"{worker}.jsonl"
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - tail_bytes))
            raw = f.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return []
    out = []
    for ln in raw:
        try:
            rec = json.loads(ln)
        except ValueError:
            continue  # a partial first line after the seek, or a torn write
        if rec.get("ts", 0) > since:
            out.append(rec)
    return out


def _excepthook(kind, value, tb):
    """An uncaught exception ends the worker: log it as one ERROR event before the normal traceback."""
    error("crash", error=f"{kind.__name__}: {value}",
          where=" <- ".join(f"{Path(fr.filename).name}:{fr.lineno}" for fr in traceback.extract_tb(tb)[-3:][::-1]))
    sys.__excepthook__(kind, value, tb)


sys.excepthook = _excepthook

# Camoufox warns on every browser launch that canvas reads are randomised (it claims macOS on Linux): expected and
# harmless, and it filled the logs with 4-line warnings. Hidden from the logs (26 Nov 2026).
import warnings  # noqa: E402
warnings.filterwarnings("ignore", message=r".*readback return random data.*")
