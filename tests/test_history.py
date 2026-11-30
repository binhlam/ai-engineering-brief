"""Cross-day repeats: what earlier briefs sent, the story window since the last send, sent URLs
dropped before the model sees them, and a top story that is never yesterday's."""
import json
import os
from datetime import date, datetime, timedelta, timezone

from brief import assemble as A
from brief import history, pipeline, selection, store

from .test_assemble import answer, item, story
from .test_aws_adapters import FakeS3
from .test_cloud_run import SentMailer
from .test_pipeline import ScriptedLLM, make_cfg
from .test_selection import cand

UTC = timezone.utc


def sent_brief(day, sent_at, stories):
    return {"day": day, "sent_at": sent_at, "stories": stories}


def entry(title, url, top=False, headline=""):
    return {"id": "x", "title": title, "headline": headline or title, "tag": "CLAUDE", "top": top,
            "urls": [selection.canonical_url(url)]}


# ---------------- entries and window ----------------

def test_entries_keep_every_url_of_a_story_and_mark_the_top():
    vlog = {"accepted": [{"id": "a", "title": "Written A", "tag": "CLAUDE", "original": "https://www.anthropic.com/news/a"},
                         {"id": "b", "title": "Written B", "tag": "GOOGLE", "original": None}]}
    deep = {"a": {"url": "https://www.infoq.com/a/?utm_source=x", "title": "Feed A",
                  "corroborated_by": [{"url": "https://theverge.com/a", "tier": "Press", "source": "V"}],
                  "official_source": {"url": "https://www.anthropic.com/news/a"}},
            "b": {"url": "https://blog.google/b", "title": "Feed B", "corroborated_by": []}}
    a, b = history.entries_from_run(vlog, deep)
    assert a["top"] and not b["top"]
    assert a["title"] == "Feed A" and a["headline"] == "Written A" and a["tag"] == "CLAUDE"
    assert a["urls"] == ["https://anthropic.com/news/a", "https://infoq.com/a", "https://theverge.com/a"]


def test_window_starts_at_the_last_send_within_one_to_three_days():
    now = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
    def hist(*sent):
        return {"briefs": [sent_brief("d", s.isoformat(), []) for s in sent], "errors": []}
    assert history.window_hours(now, hist()) == 72                                   # nothing known
    assert history.window_hours(now, hist(now - timedelta(hours=23))) == 29          # usual day + overlap
    assert history.window_hours(now, hist(now - timedelta(hours=10))) == 24          # never under a day
    assert history.window_hours(now, hist(now - timedelta(days=5))) == 72            # missed days, capped
    assert history.window_hours(now, hist(now - timedelta(days=3), now - timedelta(hours=47))) == 53


# ---------------- dropping sent URLs ----------------

def test_build_drops_sent_urls_and_coverage_of_a_sent_story(tiers, topics, now):
    sent = {selection.canonical_url("https://www.anthropic.com/news/ship")}
    same = cand("Claude Ship agents review pull requests", url="https://www.anthropic.com/news/ship/?utm_source=rss",
                always=True)
    rewrite = cand("Neues Werkzeug prüft Code automatisch", url="https://www.heise.de/ship", tier="Press", always=True)
    rewrite.corroborated_by = [{"source": "Anthropic", "url": "https://anthropic.com/news/ship", "tier": "Official"}]
    fresh = cand("Claude Code adds hooks for agents", url="https://www.anthropic.com/news/hooks", always=True)
    out = selection.build([same, rewrite, fresh], now=now, tiers=tiers, scorer=selection.Scorer(topics), sent_urls=sent)
    assert [c.url for c in out["stories"]] == ["https://www.anthropic.com/news/hooks"]
    assert {c.url for c in out["already_sent"]} == {same.url, rewrite.url}


def test_fractional_window_drops_items_older_than_the_last_send(tiers, topics, now):
    old = cand("Claude agents memory", url="https://anthropic.com/news/old", always=True,
               published=(now - timedelta(hours=30)).isoformat())
    new = cand("Claude agents hooks", url="https://anthropic.com/news/new", always=True,
               published=(now - timedelta(hours=5)).isoformat())
    out = selection.build([old, new], now=now, tiers=tiers, scorer=selection.Scorer(topics), story_days=26 / 24)
    assert [c.url for c in out["stories"]] == [new.url]


# ---------------- top story ----------------

COVERED = [{"date": "2026-11-28", "title": "Claude Ship: agents that review, fix and approve pull requests",
            "headline": "Claude Ship reviews and approves pull requests", "was_top_story": True}]


def top_items():
    its = {k: item(k, f"https://openai.com/{k}", official=True) for k in ("ship", "gpt", "lake")}
    its["ship"]["title"] = "Anthropic launches Claude Ship to review, fix and approve pull requests"
    its["gpt"]["title"], its["lake"]["title"] = "OpenAI releases new GPT model", "Databricks Lakebase replicas"
    return its


def test_top_story_follows_the_model_ranking():
    ans = answer([story("ship"), story("gpt"), story("lake")],
                 top_ranking=[{"id": "lake", "reason": "r"}, {"id": "gpt", "reason": "r"}])
    brief, log = A.assemble(ans, top_items(), {}, run_date=date(2026, 11, 30), is_monday=True, covered=[])
    assert [s["title"] for s in brief["stories"]] == ["Title lake", "Title ship", "Title gpt"]
    assert log["accepted"][0]["id"] == "lake" and log["top_story"]["from_ranking"]
    assert brief["sources"][0]["label"].endswith("Title lake")


def test_a_covered_story_never_leads_even_when_the_model_ranks_it_first():
    ans = answer([story("ship"), story("gpt"), story("lake")],
                 top_ranking=[{"id": "ship", "reason": "r"}, {"id": "gpt", "reason": "r"}])
    brief, log = A.assemble(ans, top_items(), {}, run_date=date(2026, 11, 30), is_monday=True, covered=COVERED)
    assert brief["stories"][0]["title"] == "Title gpt"
    assert log["top_story"]["skipped_as_covered"] == ["ship"]
    assert len(brief["stories"]) == 3   # the follow-up stays in the body


def test_without_a_ranking_the_first_new_story_leads():
    ans = answer([story("ship"), story("gpt")])
    brief, _ = A.assemble(ans, top_items(), {}, run_date=date(2026, 11, 30), is_monday=True, covered=COVERED)
    assert brief["stories"][0]["title"] == "Title gpt"
    brief, _ = A.assemble(ans, top_items(), {}, run_date=date(2026, 11, 30), is_monday=True)
    assert brief["stories"][0]["title"] == "Title ship"   # no history: unchanged


# ---------------- store and pipeline ----------------

def test_s3_history_is_read_by_key_or_rebuilt_from_the_sent_run():
    s3 = FakeS3()
    st = store.S3RunStore("bucket", client=s3)
    assert st.history("2026-11-28") is None   # nothing sent that day
    st.put_history(sent_brief("2026-11-29", "t", [entry("A", "https://a.test/1")]))
    assert st.history("2026-11-29")["stories"][0]["title"] == "A"
    # a day sent before history files existed: the newest uploaded run whose report says sent
    st.mark_sent("2026-11-28", {"status": "sent", "at": "2026-11-28T07:05:00+01:00"})
    for stamp, status in (("20261128T060000Z", "sent"), ("20261128T090000Z", "skipped")):
        p = f"runs/2026-11-28/{stamp}/"
        s3.put_object("bucket", p + "report.json", json.dumps({"delivery": {"status": status}}).encode())
        s3.put_object("bucket", p + "verification.json", json.dumps(
            {"accepted": [{"id": "a", "title": f"W {stamp}", "original": None}]}).encode())
        s3.put_object("bucket", p + "deep.json", json.dumps(
            {"items": {"a": {"url": "https://a.test/old", "title": "Old", "corroborated_by": []}}}).encode())
    rec = st.history("2026-11-28")
    assert rec["sent_at"] == "2026-11-28T07:05:00+01:00"
    assert rec["stories"][0]["headline"] == "W 20261128T060000Z" and rec["stories"][0]["urls"] == ["https://a.test/old"]


def test_a_sent_brief_blocks_its_stories_the_next_day(tmp_path, now, monkeypatch):
    # the fixture feed is dated 26 Nov and the marker takes the wall clock: widen the window so
    # this test checks the URL history, not the date window
    monkeypatch.setattr(history, "MIN_WINDOW_HOURS", 72)
    s3 = FakeS3()
    day1 = make_cfg(tmp_path, now, ScriptedLLM(), mailer=SentMailer())
    day1.store = store.S3RunStore("bucket", client=s3)
    d = pipeline.run(day1)["delivery"]
    assert d["status"] == "sent" and d["history"]["stories"] == 10
    assert d["history"]["s3"] == "s3://bucket/history/2026-11-27.json"

    later = now + timedelta(days=1)
    os.makedirs(tmp_path / "fresh", exist_ok=True)   # an empty disk, like Fargate: only S3 knows
    day2 = make_cfg(tmp_path / "fresh", later, ScriptedLLM())
    day2.store = store.S3RunStore("bucket", client=s3)
    cands = pipeline.collect(day2)
    assert cands["stories"] == [] and len(cands["already_sent"]) == 10
    assert cands["window"]["history_days"] == ["2026-11-27"] and cands["window"]["story_hours"] >= 24
    assert sum(r["was_top_story"] for r in cands["recently_covered"]) == 1


def test_test_runs_read_history_but_never_write_it(tmp_path, now):
    cfg = make_cfg(tmp_path, now, ScriptedLLM(), mailer=SentMailer())
    cfg.subject_prefix = "[TEST] "
    assert "history" not in pipeline.run(cfg)["delivery"]
    assert not os.path.exists(history.local_dir(cfg.run_dir))


def test_a_store_error_while_reading_history_does_not_stop_the_run(tmp_path, now):
    from .test_aws_adapters import S3Error
    cfg = make_cfg(tmp_path, now, ScriptedLLM())
    cfg.store = store.S3RunStore("bucket", client=FakeS3(fail={"history/": S3Error("AccessDenied")}))
    cands = pipeline.collect(cfg)
    assert len(cands["stories"]) == 10 and len(cands["window"]["history_errors"]) == 7


def test_rebuild_takes_the_run_the_marker_names_not_a_later_test_run():
    """30 Nov 2026: the real brief went out at 07:02, an [AWS TEST] run at 11:59 also reports
    "sent". The rebuilt history must hold the 07:02 stories."""
    s3 = FakeS3()
    st = store.S3RunStore("bucket", client=s3)
    runs = (("20261130T060242Z", {"status": "sent", "message_id": "real"}, "Real"),
            ("20261130T115922Z", {"status": "sent", "message_id": "test",
                                  "marker": "not written (test run: BRIEF_SUBJECT_PREFIX is set)"}, "Test"))
    for stamp, delivery, title in runs:
        p = f"runs/2026-11-30/{stamp}/"
        s3.put_object("bucket", p + "report.json", json.dumps({"delivery": delivery}).encode())
        s3.put_object("bucket", p + "verification.json", json.dumps(
            {"accepted": [{"id": "a", "title": title, "original": None}]}).encode())
        s3.put_object("bucket", p + "deep.json", json.dumps(
            {"items": {"a": {"url": f"https://a.test/{title}", "title": title, "corroborated_by": []}}}).encode())
    st.mark_sent("2026-11-30", {"status": "sent", "message_id": "real", "at": "2026-11-30T07:02:42+01:00"})
    assert st.history("2026-11-30")["stories"][0]["headline"] == "Real"
    # a marker without an id still skips the test run
    st.mark_sent("2026-11-30", {"status": "sent", "at": "2026-11-30T07:02:42+01:00"})
    assert st.history("2026-11-30")["stories"][0]["headline"] == "Real"
