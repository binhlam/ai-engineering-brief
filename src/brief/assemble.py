"""Merge the model's answer with the facts code collected and checked, and enforce the source
rules in code. The model chooses and writes; URLs, sources, dates and tiers always come from
code, so the model cannot invent a link or upgrade a source."""
from __future__ import annotations

import html
import re
import urllib.parse
from datetime import date as Date

from .feeds import parse_date

TEAL = "#0f766e"
MIN_STORIES, MAX_STORIES = 9, 12


def fmt_date(iso_value: str | None) -> str:
    d = parse_date(iso_value)
    return f"{d:%b} {d.day}, {d:%Y}" if d else ""


def uses_original(item: dict, story: dict) -> bool:
    return bool(story.get("use_official_source") and item.get("official_source"))


def effective_tier(item: dict, story: dict | None = None) -> str:
    if story is not None and uses_original(item, story):
        return "Official"
    ch = item["checks"]
    if ch.get("official_domain"):
        return "Official"
    if ch.get("press_domain"):
        return "Press"
    return "Community"


def corroborated(item: dict) -> bool:
    """A Press claim needs an Official source or a second, independent Press source."""
    others = item.get("corroborated_by") or []
    return any(o.get("tier") == "Official" for o in others) or any(o.get("tier") == "Press" for o in others)


LINK = re.compile(r"https?://|www\.|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+/\S", re.I)   # links, domain + path
# bare lowercase domains; case-sensitive so names like ASP.NET or Node.js do not trip it
BARE_DOMAIN = re.compile(r"\b[a-z0-9-]+\.(?:com|net|org|io|ai|dev|app|co|xyz|ru|info|link|site|online|top|example)\b")


def has_url(*texts: str) -> bool:
    """Model-written text must not carry links: every link in the email comes from code.
    A URL in the text is the typical result of a prompt injection in an article."""
    return any(LINK.search(t or "") or BARE_DOMAIN.search(t or "") for t in texts)


def strip_urls(text: str) -> str:
    return re.sub(r"\s{2,}", " ", BARE_DOMAIN.sub("", LINK.sub("", text))).strip()


def story_problem(item: dict | None, story: dict) -> str | None:
    if item is None:
        return "id not in the shortlist"
    if has_url(story.get("title"), story.get("summary"), story.get("why"), story.get("fallback_label")):
        return "model text contains a URL"
    ch = item["checks"]
    if not ch.get("page_ok"):
        return "page did not load or had too little text"
    if not ch.get("date_in_window"):
        return "publication date missing or outside the window"
    tier = effective_tier(item, story)
    if ch.get("social_domain"):
        return "social-media post alone is not a verified source"
    if tier == "Press" and not corroborated(item):
        return "press report without an official source or a second independent press source"
    return None


def host_name(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower().removeprefix("www.")


def link(url: str, label: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}" style="color:{TEAL}">{html.escape(label)}</a>'


def pick_top(answer: dict, accepted: list[dict], items: dict[str, dict], covered: list[dict]) -> tuple[int, dict]:
    """Index (in `accepted`) of the top story and a log entry. The model ranks the most
    significant new stories in `top_ranking`; code takes the first one that passed the checks and
    does not look like a story an earlier brief already covered. Without a usable ranking the
    model's first story stays on top, unless it looks covered."""
    from .history import looks_covered  # local import: history imports selection

    ranking = [r["id"] for r in answer.get("top_ranking") or []]
    order = {a["id"]: n for n, a in enumerate(accepted)}
    candidates = [i for i in ranking if i in order] + [a["id"] for a in accepted]
    skipped = []
    for sid in candidates:
        if sid in skipped:
            continue
        item = items.get(sid) or {}
        title = accepted[order[sid]]["title"]
        if covered and (looks_covered(item.get("title", ""), covered) or looks_covered(title, covered)):
            skipped.append(sid)
            continue
        return order[sid], {"id": sid, "title": title, "from_ranking": sid in ranking,
                            "skipped_as_covered": skipped}
    return 0, {"id": accepted[0]["id"] if accepted else None, "skipped_as_covered": skipped,
               "warning": "every story looks covered; the first one stays on top"}


def assemble(answer: dict, items: dict[str, dict], hiring_items: dict[str, dict], *,
             run_date: Date, is_monday: bool, covered: list[dict] | None = None) -> tuple[dict, dict]:
    log = {"accepted": [], "dropped_by_code": [], "rejected_by_model": answer.get("rejected", [])}
    stories, used = [], set()
    for s in answer["stories"]:
        item = items.get(s["id"])
        problem = story_problem(item, s)
        if problem is None and s["id"] in used:
            problem = "duplicate id"
        if problem:
            log["dropped_by_code"].append({"id": s["id"], "title": s.get("title"), "reason": problem})
            continue
        if len(stories) == MAX_STORIES:
            log["dropped_by_code"].append({"id": s["id"], "title": s.get("title"), "reason": "more than 12 stories"})
            continue
        used.add(s["id"])
        tier = effective_tier(item, s)
        original = item["official_source"] if uses_original(item, s) else None
        stories.append({
            "tag": "COMMUNITY DISCUSSION" if tier == "Community" else s["tag"],
            "title": s["title"].strip(),
            "summary": s["summary"].strip(),
            "why": s["why"].strip(),
            "tier": tier,
            "source_name": host_name(original["url"]) if original else item["source"],
            "date": fmt_date(item["checks"].get("published")),
            "url": original["url"] if original else item["url"],
            "image_file": None,
            "image_url": None,
            "fallback_label": (s.get("fallback_label") or item["source"]).strip()[:40],
        })
        log["accepted"].append({"id": s["id"], "title": s["title"], "tag": stories[-1]["tag"], "tier": tier,
                                "source": item["source"], "original": original["url"] if original else None})

    if stories:   # the top story is a new story: move the chosen one to the front
        top, log["top_story"] = pick_top(answer, log["accepted"], items, covered or [])
        if top:
            stories.insert(0, stories.pop(top))
            log["accepted"].insert(0, log["accepted"].pop(top))

    brief = {
        "date": run_date.isoformat(),
        "display_date": f"{run_date:%A}, {run_date:%b} {run_date.day}, {run_date:%Y}",
        "headline": answer["headline"].strip(),
        "subtitle": answer["subtitle"].strip(),
        "stories": stories,
        "hiring": build_hiring(answer.get("hiring") or {}, hiring_items, is_monday, log),
        "charts": build_charts(answer.get("charts") or [], {**items, **hiring_items}, log),
        "tip": build_tip(answer.get("tip") or {}, items, stories),
        "sources": [{"label": f'{s["source_name"]} — {s["title"]}', "url": s["url"]} for s in stories],
    }
    for key in ("headline", "subtitle"):
        if has_url(brief[key]):
            brief[key] = strip_urls(brief[key])
            log["dropped_by_code"].append({"field": key, "reason": "model text contained a URL; removed"})
    if (answer.get("rumours") or "").strip() and not has_url(answer["rumours"]):
        brief["rumours"] = answer["rumours"].strip()
    if len(stories) < MIN_STORIES:
        log["warning"] = f"only {len(stories)} stories passed the checks (target {MIN_STORIES}-{MAX_STORIES})"
    return brief, log


def build_hiring(h: dict, hiring_items: dict[str, dict], is_monday: bool, log: dict) -> dict:
    rows = []
    for entry in h.get("items", []):
        item = hiring_items.get(entry["id"])
        if has_url(entry.get("text")):
            log["dropped_by_code"].append({"id": entry["id"], "reason": "model text contains a URL"})
            continue
        if not item or not item["checks"].get("page_ok"):
            log["dropped_by_code"].append({"id": entry["id"], "reason": "hiring item not in the checked list"})
            continue
        when = fmt_date(item["checks"].get("published")) or fmt_date(item.get("published"))
        rows.append(f'{html.escape(entry["text"].strip())} — {link(item["url"], item["source"])}, {when}')
    if rows:
        note = "Monday full review" if is_monday else "Not a Monday edition; shown because new data appeared in the last 7 days"
        return {"note": note, "items": rows, "takeaway": h.get("takeaway", "").strip()}
    if is_monday:
        return {"note": "Monday full review: no new data-backed hiring report in this week's sources.", "items": []}
    return {"note": "No new Germany hiring data today — see Monday's edition.", "items": []}


def build_charts(charts: list[dict], items: dict[str, dict], log: dict) -> list[dict]:
    out = []
    for c in charts[:2]:
        item = items.get(c.get("source_id"))
        bars = [b for b in c.get("bars", []) if isinstance(b.get("value"), (int, float))]
        if not item or not bars or has_url(c.get("title"), c.get("note"), *[b.get("label") for b in bars]):
            log["dropped_by_code"].append({"chart": c.get("title"), "reason": "unknown source or no numeric bars"})
            continue
        when = fmt_date(item["checks"].get("published"))
        note = (c.get("note") or "").strip()
        out.append({
            "title": c["title"].strip(),
            "axis_max": c.get("axis_max") or max(b["value"] for b in bars),
            "bars": [{"label": b["label"], "value": b["value"], "display": b.get("display") or str(b["value"])} for b in bars],
            "source_html": f"Source: {link(item['url'], item['source'])}, {when}." + (f" {html.escape(note)}" if note else ""),
        })
    return out


def build_tip(tip: dict, items: dict[str, dict], stories: list[dict]) -> dict | None:
    item = items.get(tip.get("id", ""))
    url = item["url"] if item and item["checks"].get("page_ok") else None
    if url is None:
        url = next((s["url"] for s in stories if s["tag"] == "TIPS & BEST PRACTICES"), None)
    if not url or not tip.get("text") or has_url(tip.get("text")):
        return None
    return {"text": tip["text"].strip(), "url": url}
