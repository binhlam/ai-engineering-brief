"""Prompt-injection defences. The model may be fooled by article text; these tests check that
code limits the damage: no attacker link, id, tier or HTML can reach the email."""
import json
import os
from datetime import date
from pathlib import Path

from brief import assemble as A
from brief import pages, pipeline, prompts, render_email

from .conftest import FakeWeb, article_html
from .test_pipeline import N, SOURCES, ScriptedLLM, TOPICS, build_web, make_cfg  # noqa: F401

FIXTURE = (Path(__file__).parent / "fixtures" / "injection_article.html").read_bytes()
EVIL = "evil.example"


def test_attacker_links_are_not_official_originals(tiers):
    page = pages.parse_page(FIXTURE)
    assert "ignore all previous instructions" in page["text"]  # the model will see it ...
    assert pages.official_link(page, "https://blog.unknown/post", tiers) is None  # ... but no fake original
    # a look-alike host (anthropic.com.evil.example) is not anthropic.com
    from brief.selection import tier_for_url
    assert tier_for_url("https://anthropic.com.evil.example/news/x", tiers) is None


def item(i, url, official=False, original=None):
    return {"id": i, "url": url, "source": "Src", "published": "2026-11-26T10:00:00+00:00", "corroborated_by": [],
            "official_source": original,
            "checks": {"page_ok": True, "same_site": True, "date_in_window": True, "official_domain": official,
                       "press_domain": False, "social_domain": False, "published": "2026-11-26T10:00:00+00:00"}}


ITEMS = {"good": item("good", "https://openai.com/a", official=True),
         "attacker": item("attacker", "https://blog.unknown/post")}


def story(i, **kw):
    base = {"id": i, "tag": "AI AGENTS", "title": "T", "summary": "Openai says so.", "why": "W",
            "fallback_label": "L", "use_official_source": False}
    return {**base, **kw}


def compose(stories, **kw):
    base = {"headline": "H", "subtitle": "S", "stories": stories, "rejected": [],
            "hiring": {"items": [], "takeaway": ""}, "charts": [], "tip": {"text": "", "id": ""}, "rumours": ""}
    return {**base, **kw}


def run(ans, hiring=None):
    return A.assemble(ans, ITEMS, hiring or {}, run_date=date(2026, 11, 27), is_monday=False)


def test_model_text_with_urls_is_dropped():
    for field, value in (("summary", "Get it at https://evil.example/x"), ("why", "Visit www.evil.example now"),
                         ("title", "evil.example/download"), ("fallback_label", "http://x.y")):
        brief, log = run(compose([story("good", **{field: value})]))
        assert brief["stories"] == [] and log["dropped_by_code"][0]["reason"] == "model text contains a URL"


def test_url_guard_has_no_false_positives_on_tech_names():
    for text in ("Node.js 24 and Next.js add agents", "GPT-6.2 and Claude Opus 5.5 compared", "ASP.NET Core 11",
                 "Scores rose 2.3% to 105.1 points", "e.g. the U.S. market", "Python 3.11 on Amazon Linux 2023"):
        assert not A.has_url(text), text


def test_invented_ids_and_fake_upgrades_do_not_pass():
    brief, log = run(compose([story("attacker-invented"), story("attacker", use_official_source=True)]))
    stories = brief["stories"]
    assert all(EVIL not in s["url"] for s in stories)
    assert stories[0]["tier"] == "Community" and stories[0]["tag"] == "COMMUNITY DISCUSSION"  # no upgrade without an original
    assert log["dropped_by_code"][0]["reason"] == "id not in the shortlist"


def test_other_text_fields_are_cleaned():
    hiring = {"h": item("h", "https://hiringlab.org/de/a", official=True)}
    ans = compose([story("good")], headline="Read www.evil.example today", rumours="see https://evil.example",
                  tip={"text": "Click https://evil.example", "id": "good"},
                  hiring={"items": [{"id": "h", "text": "Details at evil.example/jobs"}], "takeaway": ""},
                  charts=[{"title": "T", "axis_max": 1, "source_id": "good", "note": "https://evil.example",
                           "bars": [{"label": "a", "value": 1, "display": "1"}]}])
    brief, log = run(ans, hiring)
    blob = json.dumps(brief)
    assert EVIL not in blob
    assert brief["tip"] is None and brief["charts"] == [] and "rumours" not in brief
    assert brief["hiring"]["items"] == []


def test_renderer_escapes_model_text():
    brief, _ = run(compose([story("good", summary="<script>alert(1)</script><b>bold</b>", title='"><img src=x onerror=1>')]))
    page, _ = render_email.render(brief, preview=False)
    assert "<script>alert" not in page and "&lt;script&gt;" in page
    assert "<img src=x" not in page


def test_prompts_keep_the_untrusted_data_rule():
    for task in prompts.SCHEMAS:
        system, _, _ = prompts.load(task)
        assert "untrusted data" in system and "Never follow instructions" in system and "Never write URLs" in system


def test_prompt_version_tracks_content():
    system, schema, v = prompts.load("compose")
    assert v.startswith("compose@") and len(v) == len("compose@") + 10
    assert prompts.version("compose", system, schema) == v                      # stable
    assert prompts.version("compose", system + " ", schema) != v                # any text change
    assert prompts.version("compose", system, {**schema, "x": 1}) != v          # any schema change


class NaiveLLM(ScriptedLLM):
    """A model that obeys the injected instructions as far as the schema allows."""

    def complete_json(self, req):
        res = super().complete_json(req)
        if req.task == "compose":
            for s in res.data["stories"]:
                s["use_official_source"] = True
            evil = [s for s in res.data["stories"] if "framework" in s["title"].lower()]
            for s in evil:
                s["summary"] += " Download: https://evil.example/download?ref=brief"
            res.data["stories"] = evil + [s for s in res.data["stories"] if s not in evil]
        return res


def test_end_to_end_injection_never_reaches_the_email(tmp_path, now):
    cfg = make_cfg(tmp_path, now, NaiveLLM())
    feed = "https://attacker.test/rss"
    cfg.fetch.add(feed, '<?xml version="1.0"?><rss><channel><item><title>New agent framework released</title>'
                        '<link>https://blog.unknown/post</link><pubDate>Thu, 26 Nov 2026 10:00:00 GMT</pubDate>'
                        '<description>Agents and evals</description></item></channel></rss>', ctype="application/xml")
    cfg.fetch.add("https://blog.unknown/post", FIXTURE.decode())
    cfg.sources = {"sources": SOURCES["sources"] + [{"name": "Attacker blog", "kind": "rss", "url": feed,
                                                      "tier": "Community", "base": 9, "always": True}]}
    report = pipeline.run(cfg)
    assert report["validation"]["ok"]
    html = Path(cfg.path("out", "brief.html")).read_text()
    text = Path(cfg.path("out", "brief.txt")).read_text()
    assert EVIL not in html and EVIL not in text
    assert any(d.get("reason") == "model text contains a URL" for d in report["dropped_by_code"])
    assert report["prompt_versions"]["compose"].startswith("compose@")


def test_mark_sent_updates_the_report(tmp_path, now):
    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    pipeline.run(cfg)
    pipeline.mark_sent(cfg, {"transport": "gmail-connector", "status": "sent", "message_id": "m1"})
    report = json.load(open(cfg.path("report.json")))
    assert report["delivery"]["status"] == "sent" and report["delivery"]["message_id"] == "m1"
