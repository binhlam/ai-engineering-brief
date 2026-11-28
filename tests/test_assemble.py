from datetime import date

from brief import assemble as A


def item(i, url, *, official=False, press=False, social=False, ok=True, window=True, corr=(), original=None, source="Src"):
    return {"id": i, "url": url, "source": source, "published": "2026-11-26T10:00:00+00:00",
            "corroborated_by": list(corr), "official_source": original,
            "checks": {"page_ok": ok, "same_site": True, "date_in_window": window, "official_domain": official,
                       "press_domain": press, "social_domain": social, "published": "2026-11-26T10:00:00+00:00"}}


def story(i, tag="AI AGENTS", off=False):
    return {"id": i, "tag": tag, "title": f" Title {i} ", "summary": "Sum.", "why": "Why.",
            "fallback_label": "Label", "use_official_source": off}


def answer(stories, **kw):
    base = {"headline": "H", "subtitle": "S", "stories": stories, "rejected": [],
            "hiring": {"items": [], "takeaway": ""}, "charts": [], "tip": {"text": "", "id": ""}, "rumours": ""}
    return {**base, **kw}


ORIG = {"url": "https://www.anthropic.com/news/x", "title": "X", "published": None, "text": "t"}
ITEMS = {
    "off": item("off", "https://openai.com/a", official=True, source="OpenAI"),
    "press_alone": item("press_alone", "https://theverge.com/a", press=True, source="Verge"),
    "press_corr": item("press_corr", "https://theverge.com/b", press=True, corr=[{"tier": "Press", "source": "TC", "url": "u"}]),
    "press_orig": item("press_orig", "https://infoq.com/c", press=True, original=ORIG, source="InfoQ"),
    "community": item("community", "https://blog.example/d"),
    "social": item("social", "https://x.com/e", social=True),
    "broken": item("broken", "https://openai.com/f", official=True, ok=False),
    "stale": item("stale", "https://openai.com/g", official=True, window=False),
}


def run(stories, **kw):
    return A.assemble(answer(stories, **kw), ITEMS, {}, run_date=date(2026, 11, 27), is_monday=False)


def test_rules_enforced_in_code():
    brief, log = run([story("off"), story("press_alone"), story("press_corr"), story("community"),
                      story("social"), story("broken"), story("stale"), story("nope"), story("off")])
    kept = [s["url"] for s in brief["stories"]]
    assert kept == ["https://openai.com/a", "https://theverge.com/b", "https://blog.example/d"]
    reasons = {d["id"]: d["reason"] for d in log["dropped_by_code"]}
    assert "press report" in reasons["press_alone"]
    assert "did not load" in reasons["broken"] and "window" in reasons["stale"]
    assert "not in the shortlist" in reasons["nope"]
    assert "social-media" in reasons["social"]
    assert log["warning"].startswith("only 3 stories")


def test_community_items_forced_to_community_tag():
    brief, _ = run([story("community", tag="CLAUDE")])
    assert brief["stories"][0]["tag"] == "COMMUNITY DISCUSSION" and brief["stories"][0]["tier"] == "Community"


def test_confirmed_original_upgrades_to_official_and_links_it():
    brief, log = run([story("press_orig", off=True)])
    s = brief["stories"][0]
    assert (s["tier"], s["url"], s["source_name"]) == ("Official", ORIG["url"], "anthropic.com")
    assert log["accepted"][0]["original"] == ORIG["url"]


def test_unconfirmed_original_is_not_used():
    brief, log = run([story("press_orig", off=False)])
    assert brief["stories"] == [] and "press report" in log["dropped_by_code"][0]["reason"]


def test_fields_come_from_code_not_model():
    brief, _ = run([story("off")])
    s = brief["stories"][0]
    assert s["title"] == "Title off" and s["source_name"] == "OpenAI" and s["date"] == "Nov 26, 2026"
    assert brief["date"] == "2026-11-27" and brief["display_date"] == "Friday, Nov 27, 2026"
    assert brief["sources"] == [{"label": "OpenAI — Title off", "url": "https://openai.com/a"}]
    assert "rumours" not in brief


def test_max_twelve_stories():
    many = {f"o{i}": item(f"o{i}", f"https://openai.com/{i}", official=True) for i in range(14)}
    brief, log = A.assemble(answer([story(k) for k in many]), many, {}, run_date=date(2026, 11, 27), is_monday=False)
    assert len(brief["stories"]) == 12 and "warning" not in log
    assert sum("more than 12" in d["reason"] for d in log["dropped_by_code"]) == 2


def test_hiring_rows_and_empty_notes():
    hiring = {"h1": item("h1", "https://hiringlab.org/de/a", official=True, source="Indeed Hiring Lab DE")}
    ans = answer([], hiring={"items": [{"id": "h1", "text": "Postings <rose> 2%"}, {"id": "zz", "text": "x"}], "takeaway": "T"})
    brief, log = A.assemble(ans, {}, hiring, run_date=date(2026, 11, 27), is_monday=False)
    row = brief["hiring"]["items"][0]
    assert "&lt;rose&gt;" in row and 'href="https://hiringlab.org/de/a"' in row and "2026" in row
    assert brief["hiring"]["note"].startswith("Not a Monday")
    assert any(d["id"] == "zz" for d in log["dropped_by_code"])
    empty, _ = A.assemble(answer([]), {}, {}, run_date=date(2026, 11, 27), is_monday=False)
    assert empty["hiring"] == {"note": "No new Germany hiring data today — see Monday's edition.", "items": []}
    monday, _ = A.assemble(answer([]), {}, {}, run_date=date(2026, 11, 30), is_monday=True)
    assert monday["hiring"]["note"].startswith("Monday full review")


def test_charts_and_tip():
    charts = [{"title": "T", "axis_max": 0, "source_id": "off", "note": "vendor-reported",
               "bars": [{"label": "a", "value": 50, "display": ""}, {"label": "b", "value": "x", "display": "x"}]},
              {"title": "bad", "axis_max": 1, "source_id": "missing", "note": "", "bars": [{"label": "a", "value": 1, "display": "1"}]}]
    brief, log = run([story("off", tag="TIPS & BEST PRACTICES")], charts=charts, tip={"text": "Do X", "id": "unknown"})
    c = brief["charts"]
    assert len(c) == 1 and c[0]["axis_max"] == 50 and c[0]["bars"] == [{"label": "a", "value": 50, "display": "50"}]
    assert 'href="https://openai.com/a"' in c[0]["source_html"] and "vendor-reported" in c[0]["source_html"]
    assert brief["tip"] == {"text": "Do X", "url": "https://openai.com/a"}  # falls back to the tips story
    none, _ = run([story("off")], tip={"text": "", "id": "off"})
    assert none["tip"] is None
