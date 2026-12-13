"""End to end with a fake web, a fake model and fake thumbnails: feeds -> brief -> email."""
import json
import os

import pytest

from brief import cli, pipeline
from brief.llm import LLMResult

from .conftest import CaptureMailer, FakeWeb, article_html

N = 10
FEED = "https://feed.test/rss"
TOPICS = ["memory", "evals", "hooks", "skills", "sandbox", "pricing", "vision", "latency", "routing", "caching"]


def build_web(now):
    web = FakeWeb()
    items = "".join(
        f"<item><title>Claude agents get {TOPICS[i]} support</title><link>https://www.anthropic.com/news/post-{i}</link>"
        f"<pubDate>Thu, 26 Nov 2026 10:00:00 GMT</pubDate><description>Agents and Claude Code</description></item>"
        for i in range(N))
    web.add(FEED, f'<?xml version="1.0"?><rss><channel>{items}</channel></rss>', ctype="application/xml")
    for i in range(N):
        web.add(f"https://www.anthropic.com/news/post-{i}", article_html(f"Claude agents get {TOPICS[i]} support"))
    web.add("https://broken.test/feed", b"<html>not xml", ctype="text/html")
    return web


SOURCES = {"sources": [
    {"name": "Anthropic", "kind": "rss", "url": FEED, "tier": "Official", "base": 3, "always": True},
    {"name": "Broken", "kind": "rss", "url": "https://broken.test/feed", "tier": "Press"},
]}


class ScriptedLLM:
    """Plays the model: picks every candidate, then writes one story per item."""

    def __init__(self):
        self.calls = []

    def complete_json(self, req):
        self.calls.append(req.task)
        data = json.loads(req.user)
        if req.task == "triage":
            return LLMResult({"selected": [{"id": c["id"], "reason": "r"} for c in data["story_candidates"]], "hiring": []},
                             {"adapter": "fake", "input_tokens": 10})
        stories = [{"id": i["id"], "tag": "CLAUDE", "title": i["title"], "summary": "Anthropic says things.",
                    "why": "It matters.", "fallback_label": "Claude", "use_official_source": False} for i in data["items"]]
        return LLMResult({"headline": "H", "subtitle": "S", "stories": stories, "rejected": [],
                          "top_ranking": [{"id": stories[0]["id"], "reason": "r"}],
                          "hiring": {"items": [], "takeaway": ""}, "charts": [],
                          "tip": {"text": "Do this.", "id": stories[0]["id"]}, "rumours": ""}, {"adapter": "fake"})


def no_thumb(url):
    return {"url": url, "image": None, "status": "fallback", "reason": "none"}


def make_cfg(tmp_path, now, llm, mailer=None, dry_run=False):
    run_dir = str(tmp_path / "runs" / now.date().isoformat())
    return pipeline.Config(run_dir=run_dir, to="me@example.com", now=now, llm=llm,
                           mailer=mailer or CaptureMailer(), dry_run=dry_run,
                           fetch=build_web(now), find_thumbnail=no_thumb, sources=SOURCES, shortlist_size=20)


def test_full_run_builds_validates_and_delivers(tmp_path, now):
    llm = ScriptedLLM()
    cfg = make_cfg(tmp_path, now, llm)
    report = pipeline.run(cfg)
    assert llm.calls == ["triage", "compose"]
    assert report["validation"]["ok"], report["validation"]
    assert report["accepted"] == N and report["validation"]["stats"]["tiers"]["Official"] == N
    assert report["sources_failed"] == [{"source": "Broken", "items": 0, "error": report["sources_failed"][0]["error"]}]
    assert report["delivery"]["status"] == "ready"
    email = cfg.mailer.emails[-1]
    assert email.subject == "Daily AI Engineering News Brief - 2026-11-27" and email.to == "me@example.com"
    for f in ("candidates.json", "deep.json", "brief.json", "verification.json", "validation.json",
              "out/brief.html", "preview/brief.html", "report.json"):
        assert os.path.exists(os.path.join(cfg.run_dir, f)), f


def test_stages_are_cached_and_delivery_happens_once(tmp_path, now):
    llm = ScriptedLLM()
    pipeline.run(make_cfg(tmp_path, now, llm))
    pipeline.mark_sent(make_cfg(tmp_path, now, llm), {"status": "sent"})
    again = pipeline.run(make_cfg(tmp_path, now, llm))
    assert llm.calls == ["triage", "compose"]          # no new model calls
    assert again["delivery"]["status"] == "skipped"    # already sent today


def test_dry_run_does_not_deliver(tmp_path, now):
    cfg = make_cfg(tmp_path, now, ScriptedLLM(), dry_run=True)
    assert pipeline.run(cfg)["delivery"] == {"status": "dry-run"}
    assert cfg.mailer.emails == []


class Keeps(ScriptedLLM):
    """Writes only the first `count` stories, as on a day with little news."""

    def __init__(self, count):
        super().__init__()
        self.count = count

    def complete_json(self, req):
        res = super().complete_json(req)
        if req.task == "compose":
            res.data["stories"] = res.data["stories"][:self.count]
        return res


def invalid_email(monkeypatch):
    monkeypatch.setattr(pipeline.validate_email, "main", lambda brief, out: (["design: broken"], [], {}))


def test_validation_failure_blocks_delivery(tmp_path, now, monkeypatch):
    invalid_email(monkeypatch)
    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    report = pipeline.run(cfg)
    assert not report["validation"]["ok"] and report["delivery"]["status"] == "blocked"
    assert cfg.mailer.emails == []


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_a_quiet_day_is_sent_with_the_stories_it_has(tmp_path, now, count):
    cfg = make_cfg(tmp_path, now, Keeps(count))
    report = pipeline.run(cfg)
    assert report["validation"]["ok"], report["validation"]
    assert f"{count} stories (target 9-12)" in report["validation"]["warnings"]
    assert report["accepted"] == count and report["delivery"]["status"] == "ready"
    assert len(cfg.mailer.emails) == 1


def test_a_day_without_stories_sends_nothing_and_is_not_a_failure(tmp_path, now):
    cfg = make_cfg(tmp_path, now, Keeps(0))
    report = pipeline.run(cfg)
    assert report["delivery"] == {"status": "no-stories", "reason": "no story passed the checks"}
    assert report["accepted"] == 0 and "validation" not in report and "failed" not in report
    assert cfg.mailer.emails == [] and not os.path.exists(cfg.path("out", "brief.html"))
    assert pipeline.load_json(cfg.path("report.json"))["delivery"]["status"] == "no-stories"


def test_a_run_without_input_is_a_failure_not_a_quiet_day(tmp_path, now):
    """All sources fail (no network): the run must not report 'no stories today'."""
    class Silent:
        def complete_json(self, req):
            if req.task == "triage":
                return LLMResult({"selected": [], "hiring": []}, {"adapter": "fake"})
            return LLMResult({"headline": "H", "subtitle": "S", "stories": [], "rejected": [], "top_ranking": [],
                              "hiring": {"items": [], "takeaway": ""}, "charts": [],
                              "tip": {"text": "", "id": ""}, "rumours": ""}, {"adapter": "fake"})
    cfg = make_cfg(tmp_path, now, Silent())

    def offline(url, **kw):
        raise OSError("network unreachable")
    cfg.fetch = offline
    with pytest.raises(pipeline.NoInput, match="0 items collected"):
        pipeline.run(cfg)
    failed = pipeline.load_json(cfg.path("report.json"))["failed"]
    assert failed["error"].startswith("NoInput: no input to judge") and cfg.mailer.emails == []


def test_a_failed_run_continues_from_the_finished_stages(tmp_path, now):
    class FailsAtCompose(ScriptedLLM):
        def complete_json(self, req):
            if req.task == "compose":
                raise TimeoutError("read timed out")
            return super().complete_json(req)

    with pytest.raises(TimeoutError):
        pipeline.run(make_cfg(tmp_path, now, FailsAtCompose()))
    retry = ScriptedLLM()
    assert pipeline.run(make_cfg(tmp_path, now, retry))["validation"]["ok"]
    assert retry.calls == ["compose"]   # triage was answered by the first run and is not asked again


def test_smtp_style_mailer_marks_sent(tmp_path, now):
    class SentMailer:
        def deliver(self, email):
            return {"transport": "fake", "status": "sent"}

    cfg = make_cfg(tmp_path, now, ScriptedLLM(), mailer=SentMailer())
    assert pipeline.run(cfg)["delivery"]["status"] == "sent"
    assert os.path.exists(pipeline.sent_marker(cfg))


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    home = str(tmp_path / "runs")

    monkeypatch.setattr(cli, "make_llm", lambda: None)
    monkeypatch.setattr(cli, "make_mailer", lambda kind: None)   # exit codes only; nothing is sent
    monkeypatch.setattr(pipeline, "run", lambda cfg: {"delivery": {"status": "blocked"}})
    assert cli.main(["--home", home, "--to", "a@b.c", "run", "--mail", "smtp"]) == cli.EXIT_FAILED
    monkeypatch.setattr(pipeline, "run", lambda cfg: {"delivery": {"status": "skipped"}})
    assert cli.main(["--home", home, "--to", "a@b.c", "run", "--mail", "smtp"]) == cli.EXIT_SENT
    monkeypatch.setattr(pipeline, "run", lambda cfg: {"delivery": {"status": "ready"}})
    assert cli.main(["--home", home, "--to", "a@b.c", "run", "--mail", "smtp"]) == cli.EXIT_OK
    assert cli.main(["--home", home, "run", "--mail", "smtp"]) == cli.EXIT_FAILED  # no recipient and not a dry run

    capsys.readouterr()
    assert cli.main(["--home", home, "status"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["sent"] is False


def test_press_item_linked_to_official_original_and_thumbnails(tmp_path, now):
    """A press report whose article links the official announcement: code fetches the
    original, the model confirms it, and the email links the original as Official."""
    web = build_web(now)
    press_feed = "https://press.test/rss"
    web.add(press_feed, '<?xml version="1.0"?><rss><channel><item><title>InfoQ: Databricks ships lakehouse agents</title>'
                        '<link>https://www.infoq.com/news/lakehouse-agents</link><pubDate>Thu, 26 Nov 2026 09:00:00 GMT</pubDate>'
                        '</item></channel></rss>', ctype="application/xml")
    web.add("https://www.infoq.com/news/lakehouse-agents",
            article_html("Databricks ships lakehouse agents", links=["https://www.databricks.com/blog/lakehouse-agents-launch"]))
    web.add("https://www.databricks.com/blog/lakehouse-agents-launch", article_html("Lakehouse agents launch"))
    sources = {"sources": SOURCES["sources"] + [{"name": "InfoQ", "kind": "rss", "url": press_feed, "tier": "Press", "base": 3, "always": True}]}

    class ConfirmOriginal(ScriptedLLM):
        def complete_json(self, req):
            res = super().complete_json(req)
            if req.task == "compose":
                for s in res.data["stories"]:
                    s["use_official_source"] = True
            return res

    def thumb_find(url):
        return {"url": url, "image": "https://cdn.test/i.jpg", "status": "ok", "reason": ""}

    def thumb_download(result, out_dir, index):
        from PIL import Image
        os.makedirs(out_dir, exist_ok=True)
        f = os.path.join(out_dir, f"thumb-{index:02d}.jpg")
        Image.new("RGB", (640, 336)).save(f, "JPEG")
        import hashlib
        return {**result, "file": f, "sha256": hashlib.sha256(open(f, "rb").read()).hexdigest()}

    run_dir = str(tmp_path / "runs" / now.date().isoformat())
    cfg = pipeline.Config(run_dir=run_dir, to="me@example.com", now=now, llm=ConfirmOriginal(),
                          mailer=CaptureMailer(), fetch=web,
                          find_thumbnail=thumb_find, download_thumbnail=thumb_download,
                          sources=sources, shortlist_size=20)
    report = pipeline.run(cfg)
    assert report["validation"]["ok"], report["validation"]
    brief = json.load(open(os.path.join(run_dir, "brief.json")))
    press = [s for s in brief["stories"] if "databricks.com" in s["url"]]
    assert press and press[0]["tier"] == "Official" and press[0]["source_name"] == "databricks.com"
    assert report["thumbnails"] == len(brief["stories"])
    assert len(cfg.mailer.emails[-1].attachments) == len(brief["stories"])


def test_unreachable_article_is_not_usable(tmp_path, now):
    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    cfg.fetch.add("https://www.anthropic.com/news/post-0", OSError("timeout"))
    pipeline.run(cfg)
    deep = json.load(open(os.path.join(cfg.run_dir, "deep.json")))
    broken = [i for i in deep["items"].values() if i["url"].endswith("post-0")][0]
    assert not broken["checks"]["page_ok"] and broken["official_source"] is None


def test_reset_redoes_a_stage_and_later_ones(tmp_path, now):
    llm = ScriptedLLM()
    cfg = make_cfg(tmp_path, now, llm)
    pipeline.run(cfg)
    removed = pipeline.reset(cfg, "compose")
    assert "compose.json" in removed and "brief.json" in removed and "out" in removed
    assert os.path.exists(cfg.path("deep.json")) and os.path.exists(cfg.path("triage.json"))
    assert pipeline.run(cfg)["validation"]["ok"]
    assert llm.calls == ["triage", "compose", "compose"]


def test_cli_reset(tmp_path, capsys):
    home = str(tmp_path / "runs")
    assert cli.main(["--home", home, "reset", "--from", "assemble"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == {"removed": []}


def test_cli_api_failure_exits_11(tmp_path, monkeypatch, capsys):
    from brief.llm import LLMOutputInvalid
    home = str(tmp_path / "runs")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(cli, "make_llm", lambda: None)

    def invalid(cfg):
        raise LLMOutputInvalid("every Claude model failed")
    monkeypatch.setattr(pipeline, "run", invalid)
    assert cli.main(["--home", home, "run", "--dry-run", "--llm", "api"]) == cli.EXIT_API_FAILED
    assert json.loads(capsys.readouterr().out)["status"] == "llm_api_failed"

    def network(cfg):
        raise TimeoutError("read timed out")
    monkeypatch.setattr(pipeline, "run", network)
    assert cli.main(["--home", home, "run", "--dry-run", "--llm", "api"]) == cli.EXIT_API_FAILED

    def bug(cfg):
        raise KeyError("a real bug")
    monkeypatch.setattr(pipeline, "run", bug)
    with pytest.raises(KeyError):  # code bugs are not hidden behind the fallback
        cli.main(["--home", home, "run", "--dry-run", "--llm", "api"])


def test_validator_refuses_an_email_without_stories(tmp_path, now):
    """The pipeline never renders an empty brief; the validator still refuses one."""
    cfg = make_cfg(tmp_path, now, Keeps(1))
    pipeline.run(cfg)
    brief = json.load(open(cfg.path("brief.json")))
    brief["stories"] = []
    json.dump(brief, open(cfg.path("brief.json"), "w"))
    errors, _, _ = pipeline.validate_email.main(cfg.path("brief.json"), cfg.path("out"))
    assert "no stories: nothing to send" in errors


def test_a_day_without_stories_drops_the_result_of_an_earlier_attempt(tmp_path, now):
    cfg = make_cfg(tmp_path, now, Keeps(0))
    earlier = pipeline.run(cfg)
    earlier.update({"validation": {"ok": False}, "preview": "old"})
    json.dump(earlier, open(cfg.path("report.json"), "w"))
    report = pipeline.run(cfg)
    assert report["delivery"]["status"] == "no-stories"
    assert "validation" not in report and "preview" not in report
