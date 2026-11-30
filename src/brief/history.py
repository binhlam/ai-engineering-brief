"""What earlier briefs already sent, so a story is never mailed twice and the top story changes
every day.

One file per sent brief, written right after the email went out:

  local   runs/history/<YYYY-MM-DD>.json
  S3      s3://<bucket>/history/<YYYY-MM-DD>.json      (the Fargate disk is empty every run)

  {"day": "2026-11-30", "sent_at": "2026-11-30T07:04:51+01:00",
   "stories": [{"id", "title", "headline", "tag", "top", "urls": [canonical URLs]}]}

A day sent before this file existed is rebuilt from that day's run folder (verification.json
and deep.json of the run whose delivery status is "sent").

Code uses the history in two ways: a candidate whose URL (or any URL of its corroborating
coverage) was sent in the last HISTORY_DAYS days is dropped before the model sees it, and the
time window of the stories starts at the last send. Same story under another URL is a judgement
the model makes from `recently_covered`; code only keeps such a story off the top position.
"""
from __future__ import annotations

import json
import os
from datetime import date as Date
from datetime import datetime, timedelta

from .feeds import parse_date
from .selection import canonical_url, similar

HISTORY_DAYS = 7          # how far back a sent URL blocks a candidate (papers keep a 7-day window)
MIN_WINDOW_HOURS = 24     # story window when the last brief was sent less than a day ago
MAX_WINDOW_HOURS = 72     # cap after missed days (and when no earlier send is known)
OVERLAP_HOURS = 6         # the last run collected before it sent; sent URLs are dropped anyway


# ---------------- building entries ----------------

def entries_from_run(vlog: dict, deep_items: dict) -> list[dict]:
    """One entry per story that went out, in email order (the first one is the top story)."""
    out = []
    for n, acc in enumerate(vlog.get("accepted", [])):
        item = deep_items.get(acc["id"]) or {}
        urls = [item.get("url"), acc.get("original")]
        urls += [o.get("url") for o in item.get("corroborated_by", [])]
        urls += [(item.get("official_source") or {}).get("url")]
        out.append({"id": acc["id"], "title": item.get("title") or acc.get("title", ""),
                    "headline": acc.get("title", ""), "tag": acc.get("tag", ""), "top": n == 0,
                    "urls": sorted({canonical_url(u) for u in urls if u})})
    return out


def record(day: str, sent_at: str, vlog: dict, deep_items: dict) -> dict:
    return {"day": day, "sent_at": sent_at, "stories": entries_from_run(vlog, deep_items)}


# ---------------- reading and writing ----------------

def local_dir(run_dir: str) -> str:
    return os.path.join(os.path.dirname(run_dir.rstrip("/")), "history")


def _read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _local_day(runs_root: str, day: str) -> dict | None:
    """The history file of that day, or one rebuilt from the run folder when the brief was sent."""
    rec = _read_json(os.path.join(runs_root, "history", f"{day}.json"))
    if rec is not None:
        return rec
    marker = _read_json(os.path.join(runs_root, "sent", day))
    if marker is None:
        return None
    run = os.path.join(runs_root, day)
    vlog, deep = _read_json(os.path.join(run, "verification.json")), _read_json(os.path.join(run, "deep.json"))
    if not vlog or not deep:
        return {"day": day, "sent_at": marker.get("at"), "stories": []}
    return record(day, marker.get("at"), vlog, deep.get("items", {}))


def save_local(run_dir: str, rec: dict) -> str:
    folder = local_dir(run_dir)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{rec['day']}.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def load(run_dir: str, today: Date, store=None, days: int = HISTORY_DAYS) -> dict:
    """The briefs sent in the `days` days before today. With a run store S3 is the source of
    truth (an empty Fargate disk knows nothing); a store error is reported, not raised, because
    a brief with a possible repeat is better than no brief."""
    runs_root = os.path.dirname(run_dir.rstrip("/"))
    briefs, errors = [], []
    for back in range(1, days + 1):
        day = (today - timedelta(days=back)).isoformat()
        rec = None
        if store is not None:
            try:
                rec = store.history(day)
            except Exception as e:  # noqa: BLE001 - see docstring
                errors.append(f"{day}: {type(e).__name__}: {str(e)[:120]}")
        if rec is None:
            rec = _local_day(runs_root, day)
        if rec is not None:
            briefs.append(rec)
    return {"briefs": briefs, "errors": errors}


# ---------------- using it ----------------

def sent_urls(hist: dict) -> set[str]:
    return {u for b in hist["briefs"] for s in b.get("stories", []) for u in s.get("urls", [])}


def last_sent_at(hist: dict) -> datetime | None:
    times = [parse_date(b.get("sent_at")) for b in hist["briefs"]]
    times = [t for t in times if t is not None]
    return max(times) if times else None


def window_hours(now: datetime, hist: dict) -> float:
    """Stories published since the last brief went out (with a small overlap), never less than a
    day and never more than three."""
    last = last_sent_at(hist)
    if last is None:
        return float(MAX_WINDOW_HOURS)
    since = (now - last).total_seconds() / 3600 + OVERLAP_HOURS
    return float(min(MAX_WINDOW_HOURS, max(MIN_WINDOW_HOURS, since)))


def recently_covered(hist: dict) -> list[dict]:
    """What the model sees: one line per story sent in the last days, newest first."""
    rows = []
    for b in sorted(hist["briefs"], key=lambda b: b["day"], reverse=True):
        for s in b.get("stories", []):
            rows.append({"date": b["day"], "title": s.get("title", ""), "headline": s.get("headline", ""),
                         "was_top_story": bool(s.get("top"))})
    return rows


def looks_covered(title: str, covered: list[dict]) -> bool:
    """A cheap title-overlap test, used only to keep a story off the top position. It is
    deliberately not used to drop stories: two different Claude stories share many words."""
    return any(similar(title, c.get("title", ""), threshold=0.5) or similar(title, c.get("headline", ""), threshold=0.5)
               for c in covered)
