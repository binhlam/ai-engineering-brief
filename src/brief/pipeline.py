"""The daily run. Every stage writes its result into the run folder and is skipped when that
file already exists, so a run that stopped can continue where it left off.

runs/<date>/
  candidates.json   collect: history -> feeds -> date window (since the last sent brief) -> scoring
                    -> duplicates -> already sent dropped -> shortlist
  triage.json       model: which shortlisted items to read in full
  deep.json         code: page text + mechanical checks for those items
  compose.json      model: verified selection + written content
  brief.json        code: answer merged with checked facts (render input)
  verification.json what was accepted, dropped by code, rejected by the model
  thumbs/ out/ preview/   thumbnails, email render, browser preview
  validation.json   the gate before delivery
  report.json       run summary (with the Langfuse trace id and link when observability is on)

With a run store (S3, see store.py) the "sent today" marker is also kept there. A run with a
subject prefix (BRIEF_SUBJECT_PREFIX) is a test run: it neither honours nor writes any marker.
A sent brief also records its stories in runs/history/ (and S3 history/), see history.py; test
runs read that history but never write it.
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from . import feeds, history, net, observe, pages, render_email, selection, thumbnail, validate_email
from .assemble import assemble
from .llm import LLM, LLMRequest
from .mail import Email, Mailer
from .models import Candidate
from . import prompts

BERLIN = ZoneInfo("Europe/Berlin")
PKG = Path(__file__).parent
STORY_DAYS = 3
SUBJECT = "Daily AI Engineering News Brief - {date}"


def load_json(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class DeliveryBlocked(Exception):
    pass


class NoInput(Exception):
    """Nothing was collected, or no page could be read: an outage, not a quiet day."""


@dataclass
class Config:
    run_dir: str
    to: str
    now: datetime
    llm: LLM
    mailer: Mailer
    dry_run: bool = False
    fetch: Callable = net.fetch
    find_thumbnail: Callable = thumbnail.find
    download_thumbnail: Callable = thumbnail.download
    sources: dict = field(default_factory=lambda: load_json(PKG / "config/sources.json"))
    topics: dict = field(default_factory=lambda: load_json(PKG / "config/topics.json"))
    tiers: dict = field(default_factory=lambda: load_json(PKG / "config/tiers.json"))
    shortlist_size: int = 80
    subject_prefix: str = ""      # prepended to the email subject; non-empty marks a test run
    store: object | None = None   # store.S3RunStore when BRIEF_S3_BUCKET is set
    observer: observe.Observer = field(default_factory=observe.Observer)   # Langfuse; off by default

    @property
    def test_run(self) -> bool:
        """A run with a subject prefix is a test: it ignores and does not write the sent marker."""
        return bool(self.subject_prefix.strip())

    @property
    def run_date(self) -> Date:
        return self.now.astimezone(BERLIN).date()

    @property
    def is_monday(self) -> bool:
        return self.run_date.weekday() == 0

    def path(self, *parts: str) -> str:
        return os.path.join(self.run_dir, *parts)


# ---------------- stages ----------------

def collect(cfg: Config) -> dict:
    def one(src, attempts=2):
        err = None
        for _ in range(attempts):  # one retry: feeds fail transiently (rate limits, error pages)
            try:
                r = cfg.fetch(src["url"], timeout=20, accept="application/rss+xml, application/atom+xml, application/xml, application/json, */*")
                if r.status != 200:
                    err = f"HTTP {r.status}"
                    continue
                return src, feeds.parse(r.body, src), None
            except Exception as e:  # noqa: BLE001 - one broken feed must not stop the run
                err = f"{type(e).__name__}: {str(e)[:100]}"
        return src, [], err

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(one, cfg.sources["sources"]))
    items, report = [], []
    for src, found, err in results:
        items += found
        report.append({"source": src["name"], "items": len(found), "error": err})
    hist = history.load(cfg.run_dir, cfg.run_date, store=cfg.store)
    hours = history.window_hours(cfg.now, hist)
    picked = selection.build(items, now=cfg.now, tiers=cfg.tiers, scorer=selection.Scorer(cfg.topics),
                             story_days=hours / 24, hiring_days=30 if cfg.is_monday else 7,
                             limit=cfg.shortlist_size, sent_urls=history.sent_urls(hist))
    last = history.last_sent_at(hist)
    return {"collected": len(items), "sources": report,
            "window": {"story_hours": round(hours, 1), "last_sent_at": last.isoformat() if last else None,
                       "history_days": [b["day"] for b in hist["briefs"]], "history_errors": hist["errors"]},
            "already_sent": [{"title": c.title, "url": c.url} for c in picked["already_sent"]],
            "recently_covered": history.recently_covered(hist),
            "stories": [c.to_dict() for c in picked["stories"]],
            "hiring": [c.to_dict() for c in picked["hiring"]]}


def story_days(cands: dict) -> float:
    """The story window this run collected with (older run folders: the fixed default)."""
    hours = (cands.get("window") or {}).get("story_hours")
    return hours / 24 if hours else STORY_DAYS


def _brief_line(c: dict) -> dict:
    return {"id": c["id"], "title": c["title"], "source": c["source"], "tier": c["tier"],
            "published": (c["published"] or "")[:10], "topics": c["topics"], "score": c["score"],
            "also_covered_by": [o["source"] for o in c["corroborated_by"]],
            "hn_points": c["points"] or None, "feed_text": c["summary"][:300]}


def _ask(cfg: Config, req: LLMRequest, trace: observe.RunTrace):
    """One model step, observed as a generation."""
    with trace.model_call(req) as call:
        res = cfg.llm.complete_json(req)
        call.record(res)
    return res


def triage(cfg: Config, cands: dict, trace: observe.RunTrace | None = None) -> tuple[dict, dict]:
    user = json.dumps({"date": cfg.run_date.isoformat(), "is_monday": cfg.is_monday,
                       "recently_covered": cands.get("recently_covered", []),
                       "story_candidates": [_brief_line(c) for c in cands["stories"]],
                       "hiring_candidates": [_brief_line(c) for c in cands["hiring"]]},
                      ensure_ascii=False, indent=1)
    system, schema, version = prompts.load("triage")
    req = LLMRequest("triage", system, user, schema, version)
    res = _ask(cfg, req, trace or observe.RunTrace())
    return res.data, res.usage


def _read_one(cfg: Config, c: dict, days: int) -> dict:
    try:
        r = cfg.fetch(c["url"], timeout=25, accept="text/html,application/xhtml+xml")
        page = pages.parse_page(r.body) if r.status == 200 else {"title": "", "published": None, "text": "", "words": 0}
        final, status = r.url, r.status
    except Exception as e:  # noqa: BLE001
        page, final, status = {"title": "", "published": None, "text": "", "words": 0, "error": str(e)[:120]}, c["url"], 0
    checks = pages.checks(c, final, status, page, now=cfg.now, days=days, tiers=cfg.tiers)
    item = dict(c)
    item["url"] = final.replace("http://", "https://", 1) if checks["same_site"] else c["url"]
    if c.get("title_from_slug") and page.get("title"):
        item["title"] = page["title"]   # sitemap items only have a slug as title
    item["checks"], item["text"] = checks, page.get("text", "")
    item["official_source"] = None
    if checks["page_ok"] and not checks["official_domain"]:
        item["official_source"] = _read_original(cfg, page, item["url"])
    return item


def _read_original(cfg: Config, page: dict, article_url: str) -> dict | None:
    """Press and community items: fetch the official page the article links to, if any."""
    href = pages.official_link(page, article_url, cfg.tiers)
    if not href:
        return None
    try:
        r = cfg.fetch(href, timeout=20, accept="text/html,application/xhtml+xml")
    except Exception:  # noqa: BLE001
        return None
    if r.status != 200:
        return None
    original = pages.parse_page(r.body)
    if original.get("words", 0) < 60 or selection.tier_for_url(r.url, cfg.tiers) != "Official":
        return None
    return {"url": r.url.replace("http://", "https://", 1), "title": original["title"],
            "published": original["published"], "text": " ".join(original["text"].split()[:400])}


def deep_read(cfg: Config, cands: dict, choice: dict) -> dict:
    stories = {c["id"]: c for c in cands["stories"]}
    hiring = {c["id"]: c for c in cands["hiring"]}
    want_s = [stories[x["id"]] for x in choice["selected"] if x["id"] in stories]
    want_h = [hiring[x["id"]] for x in choice["hiring"] if x["id"] in hiring]
    with ThreadPoolExecutor(max_workers=8) as pool:
        s_items = list(pool.map(lambda c: _read_one(cfg, c, c.get("window_days") or story_days(cands)), want_s))
        h_items = list(pool.map(lambda c: _read_one(cfg, c, 30 if cfg.is_monday else 7), want_h))
    return {"items": {i["id"]: i for i in s_items}, "hiring": {i["id"]: i for i in h_items},
            "unknown_ids": [x["id"] for x in choice["selected"] + choice["hiring"]
                            if x["id"] not in stories and x["id"] not in hiring]}


def _compose_line(i: dict) -> dict:
    ch = i["checks"]
    return {"id": i["id"], "source": i["source"], "feed_tier": i["tier"], "url": i["url"],
            "title": i["title"], "published": ch.get("published"),
            "checks": {k: v for k, v in ch.items() if k != "published"},
            "corroborated_by": i["corroborated_by"], "hn_points": i["points"] or None,
            "article_text": i["text"], "official_source": i.get("official_source")}


def compose(cfg: Config, deep: dict, trace: observe.RunTrace | None = None,
            covered: list[dict] | None = None) -> tuple[dict, dict]:
    usable = [i for i in deep["items"].values() if i["checks"]["page_ok"]]
    user = json.dumps({"date": cfg.run_date.isoformat(), "is_monday": cfg.is_monday,
                       "recently_covered": covered or [],
                       "items": [_compose_line(i) for i in usable],
                       "hiring_items": [_compose_line(i) for i in deep["hiring"].values() if i["checks"]["page_ok"]]},
                      ensure_ascii=False, indent=1)
    system, schema, version = prompts.load("compose")
    req = LLMRequest("compose", system, user, schema, version)
    res = _ask(cfg, req, trace or observe.RunTrace())
    return res.data, res.usage


def add_thumbnails(cfg: Config, brief: dict) -> list[dict]:
    log = []
    for i, s in enumerate(brief["stories"]):
        r = cfg.find_thumbnail(s["url"])
        if r.get("image") and r.get("status") in ("ok", "unverified"):
            r = cfg.download_thumbnail(r, cfg.path("thumbs"), i)
        if r.get("file"):
            s["image_file"], s["image_url"] = r["file"], r["image"]
        log.append({"story": i, "status": "image" if r.get("file") else "fallback", "reason": r.get("reason", "")})
    return log


def render(cfg: Config, brief: dict) -> None:
    for sub, preview in (("out", False), ("preview", True)):
        out = cfg.path(sub)
        os.makedirs(out, exist_ok=True)
        page, atts = render_email.render(brief, preview)
        Path(out, "brief.html").write_text(page, encoding="utf-8")
        Path(out, "brief.txt").write_text(render_email.plain(brief), encoding="utf-8")
        if not preview:
            save_json(os.path.join(out, "attachments.json"), atts)


def sent_marker(cfg: Config) -> str:
    return os.path.join(os.path.dirname(cfg.run_dir.rstrip("/")), "sent", cfg.run_date.isoformat())


def record_history(cfg: Config, sent_at: str) -> dict:
    """Remember which stories went out, so later briefs skip them. Like the marker, a failure is
    recorded and never raised: the email is already sent."""
    out: dict = {}
    try:
        rec = history.record(cfg.run_date.isoformat(), sent_at, load_json(cfg.path("verification.json")),
                             load_json(cfg.path("deep.json"))["items"])
        out["stories"] = len(rec["stories"])
        out["local"] = history.save_local(cfg.run_dir, rec)
        if cfg.store is not None:
            out["s3"] = cfg.store.put_history(rec)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    return out


def mark_sent(cfg: Config, info: dict) -> dict:
    """Write the marker that blocks a second delivery today: the local file and, with a run
    store, the S3 object. The mail is already out when this runs, so a store error is recorded
    in the result (`marker_error`) and not raised."""
    info = {**info, "at": datetime.now(BERLIN).isoformat()}
    os.makedirs(os.path.dirname(sent_marker(cfg)), exist_ok=True)
    save_json(sent_marker(cfg), info)
    if cfg.store is not None:
        try:
            info["marker"] = cfg.store.mark_sent(cfg.run_date.isoformat(), info)
        except Exception as e:  # noqa: BLE001 - never turn a sent email into a failed run
            info["marker_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    info["history"] = record_history(cfg, info["at"])
    report_path = cfg.path("report.json")
    if os.path.exists(report_path):  # keep the run report in step with what actually happened
        report = load_json(report_path)
        report["delivery"] = info
        save_json(report_path, report)
    return info


def deliver(cfg: Config, brief: dict) -> dict:
    if not cfg.test_run:
        if os.path.exists(sent_marker(cfg)):
            raise DeliveryBlocked(f"already sent today ({sent_marker(cfg)})")
        if cfg.store is not None:
            # On Fargate the local disk is empty every run, so the S3 marker is the source of
            # truth. An S3 error here is raised: sending without the answer could send twice.
            day = cfg.run_date.isoformat()
            if cfg.store.sent(day) is not None:
                raise DeliveryBlocked(f"already sent today ({cfg.store.uri(cfg.store.marker_key(day))})")
    email = Email(to=cfg.to, subject=cfg.subject_prefix + SUBJECT.format(date=brief["date"]),
                  html=Path(cfg.path("out", "brief.html")).read_text(encoding="utf-8"),
                  text=Path(cfg.path("out", "brief.txt")).read_text(encoding="utf-8"),
                  attachments=load_json(cfg.path("out", "attachments.json")))
    result = cfg.mailer.deliver(email)
    if result.get("status") == "sent":
        if cfg.test_run:
            return {**result, "marker": "not written (test run: BRIEF_SUBJECT_PREFIX is set)"}
        return mark_sent(cfg, result)
    return result


# ---------------- driver ----------------

# Files each stage writes. Resetting a stage removes its files and those of all later stages.
STAGES = {
    "collect": ["candidates.json"],
    "triage": ["triage.json"],
    "deep": ["deep.json"],
    "compose": ["compose.json"],
    "assemble": ["brief.json", "verification.json", "validation.json", "thumbs", "out", "preview"],
}


def reset(cfg: Config, stage: str) -> list[str]:
    import shutil
    names = list(STAGES)
    removed = []
    for name in names[names.index(stage):]:
        for rel in STAGES[name]:
            p = cfg.path(rel)
            if os.path.isdir(p):
                shutil.rmtree(p)
                removed.append(rel)
            elif os.path.exists(p):
                os.remove(p)
                removed.append(rel)
    return removed

def _stage(cfg: Config, name: str, fn: Callable[[], dict], timings: dict) -> dict:
    path = cfg.path(name)
    if os.path.exists(path):
        return load_json(path)
    t = time.monotonic()
    data = fn()
    timings[name] = round(time.monotonic() - t, 1)
    save_json(path, data)
    return data


def _reasons(dropped: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for d in dropped:
        counts[d.get("reason", "?")] = counts.get(d.get("reason", "?"), 0) + 1
    return counts


def run(cfg: Config) -> dict:
    """Run every stage that has not run yet and return the report."""
    os.makedirs(cfg.run_dir, exist_ok=True)
    report = load_json(cfg.path("report.json")) if os.path.exists(cfg.path("report.json")) else {
        "date": cfg.run_date.isoformat(), "timings": {}, "llm_usage": {}}
    report["prompt_versions"] = {t: prompts.load(t)[2] for t in prompts.SCHEMAS}
    report.pop("failed", None)
    report.pop("trace", None)         # of an earlier process of this run folder
    t = report["timings"]
    progress = {"stage": "collect"}   # named in report["failed"] when the run stops with an error
    trace = cfg.observer.start_run(
        run_date=cfg.run_date.isoformat(),
        tags=["ai-brief", "aws" if cfg.store is not None else "local"] + (["test"] if cfg.test_run else []),
        metadata={**{f"prompt_{k}": v for k, v in report["prompt_versions"].items()}, "dry_run": cfg.dry_run},
        redact=(cfg.to,))
    if trace.id:
        report["trace"] = {"id": trace.id}
    outcome: dict = {"error": None}

    def code_stage(span, name, fn, numbers):
        with trace.span(span) as sp:
            cached = os.path.exists(cfg.path(name))
            data = _stage(cfg, name, fn, t)
            sp.update(output=numbers(data), metadata={"cached": cached})
            return data

    def llm_stage(name, fn):
        def wrapped():
            data, usage = fn()
            report["llm_usage"][name] = usage
            return data
        return _stage(cfg, name + ".json", wrapped, t)

    try:
        cands = code_stage("collect", "candidates.json", lambda: collect(cfg), lambda d: {
            "collected": d["collected"], "shortlisted": len(d["stories"]), "hiring_candidates": len(d["hiring"]),
            "sources": len(d["sources"]), "sources_failed": sum(1 for s in d["sources"] if s["error"])})
        progress["stage"] = "triage"
        choice = llm_stage("triage", lambda: triage(cfg, cands, trace))
        progress["stage"] = "deep"
        deep = code_stage("deep-read", "deep.json", lambda: deep_read(cfg, cands, choice), lambda d: {
            "pages_read": len(d["items"]) + len(d["hiring"]),
            "pages_ok": sum(1 for i in list(d["items"].values()) + list(d["hiring"].values()) if i["checks"]["page_ok"]),
            "official_originals": sum(1 for i in d["items"].values() if i.get("official_source")),
            "unknown_ids": len(d["unknown_ids"])})
        progress["stage"] = "compose"
        covered = cands.get("recently_covered", [])
        answer = llm_stage("compose", lambda: compose(cfg, deep, trace, covered))

        progress["stage"] = "assemble"
        with trace.span("assemble") as sp:
            cached = os.path.exists(cfg.path("brief.json"))
            if not cached:
                brief, vlog = assemble(answer, deep["items"], deep["hiring"], run_date=cfg.run_date,
                                       is_monday=cfg.is_monday, covered=covered)
                vlog["thumbnails"] = add_thumbnails(cfg, brief)
                save_json(cfg.path("verification.json"), vlog)
                save_json(cfg.path("brief.json"), brief)
            brief = load_json(cfg.path("brief.json"))
            vlog = load_json(cfg.path("verification.json"))
            sp.update(metadata={"cached": cached}, output={
                "stories_accepted": len(vlog["accepted"]), "dropped_by_code": len(vlog["dropped_by_code"]),
                "dropped_reasons": _reasons(vlog["dropped_by_code"]), "rejected_by_model": len(vlog["rejected_by_model"]),
                "thumbnails": sum(1 for x in vlog["thumbnails"] if x["status"] == "image")})
        if not brief["stories"]:
            pages_ok = sum(1 for i in deep["items"].values() if i["checks"]["page_ok"])
            if not cands["collected"] or not pages_ok:
                # Without input the run cannot say that the day was quiet: the sources or the
                # network failed. That stays a failed run (exit code 1 and a failure notice).
                raise NoInput(f"no input to judge: {cands['collected']} items collected, "
                              f"{pages_ok} pages read, {sum(1 for s in cands['sources'] if s['error'])} "
                              f"of {len(cands['sources'])} sources failed")
            # A day on which input arrived and no story passed the checks is a normal result, not a
            # failure: nothing is rendered or sent, and the Slack notice says there is no brief today.
            report.update({
                "collected": cands["collected"], "shortlisted": len(cands["stories"]),
                "hiring_candidates": len(cands["hiring"]),
                "sources_failed": [s for s in cands["sources"] if s["error"]],
                "read_in_full": len(deep["items"]) + len(deep["hiring"]),
                "accepted": 0, "dropped_by_code": vlog["dropped_by_code"],
                "rejected_by_model": len(vlog["rejected_by_model"]), "thumbnails": 0,
                "delivery": {"status": "no-stories", "reason": "no story passed the checks"},
            })
            # A resumed run folder may hold the result of an earlier attempt of the day.
            report.pop("validation", None)
            report.pop("preview", None)
            return report
        with trace.span("render-validate") as sp:
            render(cfg, brief)
            errors, warnings, stats = validate_email.main(cfg.path("brief.json"), cfg.path("out"))
            save_json(cfg.path("validation.json"), {"ok": not errors, "errors": errors, "warnings": warnings, "stats": stats})
            sp.update(output={"validation_ok": not errors, "errors": [str(e)[:200] for e in errors[:10]],
                              "warnings": len(warnings)},
                      **({"level": "WARNING", "status_message": "validation failed"} if errors else {}))
        report.update({
            "collected": cands["collected"], "shortlisted": len(cands["stories"]),
            "hiring_candidates": len(cands["hiring"]),
            "sources_failed": [s for s in cands["sources"] if s["error"]],
            "read_in_full": len(deep["items"]) + len(deep["hiring"]),
            "accepted": len(vlog["accepted"]), "dropped_by_code": vlog["dropped_by_code"],
            "rejected_by_model": len(vlog["rejected_by_model"]),
            "thumbnails": sum(1 for x in vlog["thumbnails"] if x["status"] == "image"),
            "validation": {"ok": not errors, "errors": errors, "warnings": warnings, "stats": stats},
            "preview": cfg.path("preview", "brief.html"),
        })
        if errors:
            report["delivery"] = {"status": "blocked", "reason": "validation failed"}
        elif cfg.dry_run:
            report["delivery"] = {"status": "dry-run"}
        else:
            progress["stage"] = "deliver"
            with trace.span("deliver") as sp:
                try:
                    report["delivery"] = deliver(cfg, brief)
                except DeliveryBlocked as e:
                    report["delivery"] = {"status": "skipped", "reason": str(e)}
                sp.update(output={k: report["delivery"][k] for k in ("status", "transport") if k in report["delivery"]})
        return report
    except BaseException as e:  # noqa: BLE001 - also the run time limit, which is a BaseException
        report["failed"] = {"stage": progress["stage"], "error": f"{type(e).__name__}: {str(e)[:300]}"}
        outcome["error"] = e
        raise
    finally:
        try:
            ref = trace.finish(report, error=outcome["error"])
            if ref:
                report["trace"] = ref
        finally:
            save_json(cfg.path("report.json"), report)
