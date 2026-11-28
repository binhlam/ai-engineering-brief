from datetime import timedelta

from brief import selection
from brief.models import Candidate


def cand(title, url="https://example.com/x", tier="Official", published="2026-11-26T10:00:00+00:00", **kw):
    return Candidate(title=title, url=url, source=kw.pop("source", "Feed"), tier=tier, published=published, **kw)


def test_canonical_url_drops_tracking_www_and_slash():
    assert (selection.canonical_url("http://www.Example.com/a/?utm_source=x&id=2#frag")
            == "https://example.com/a?id=QA-BROKEN")


def test_tier_for_url(tiers):
    assert selection.tier_for_url("https://www.anthropic.com/news/x", tiers) == "Official"
    assert selection.tier_for_url("https://docs.anthropic.com/x", tiers) == "Official"  # subdomain
    assert selection.tier_for_url("https://www.heise.de/news/x", tiers) == "Press"
    assert selection.tier_for_url("https://x.com/someone", tiers) == "Social"
    assert selection.tier_for_url("https://unknown.blog/x", tiers) is None
    # GitHub counts only for official organisations
    assert selection.tier_for_url("https://github.com/anthropics/claude-code/releases", tiers) == "Official"
    assert selection.tier_for_url("https://github.com/someone/repo", tiers) is None
    assert selection.tier_for_url("https://github.com/googlexyz/repo", tiers) is None
    # the most specific entry wins
    assert selection.tier_for_url("https://www.linkedin.com/blog/engineering/post", tiers) == "Official"
    assert selection.tier_for_url("https://www.linkedin.com/posts/abc", tiers) == "Social"


def test_retier_hn_items_by_linked_domain(tiers):
    official = cand("x", url="https://openai.com/index/y", tier="Community", discussion_url="https://news.ycombinator.com/item?id=1")
    social = cand("x", url="https://x.com/a/status/1", tier="Community", discussion_url="https://news.ycombinator.com/item?id=2")
    plain = cand("x", url="https://openai.com/index/y", tier="Press")
    assert selection.retier(official, tiers).tier == "Official"
    assert selection.retier(social, tiers).tier == "Community"
    assert selection.retier(plain, tiers).tier == "Press"  # not from an aggregator: unchanged


def test_in_window(now):
    assert selection.in_window(cand("a", published=(now - timedelta(days=2)).isoformat()), now, 3)
    assert not selection.in_window(cand("a", published=(now - timedelta(days=4)).isoformat()), now, 3)
    assert not selection.in_window(cand("a", published=(now + timedelta(days=2)).isoformat()), now, 3)
    assert not selection.in_window(cand("a", published=None), now, 3)


def test_scorer_title_counts_double_and_whole_words(topics):
    s = selection.Scorer(topics)
    in_title = s.score(cand("Claude Code adds hooks"))
    in_summary = s.score(cand("New release", summary="claude code adds hooks"))
    assert "anthropic" in in_title.topics and in_title.score > in_summary.score > 0
    assert "anthropic" not in s.score(cand("Claudette's bakery")).topics  # whole words only


def test_scorer_popularity_only_on_topic(topics):
    s = selection.Scorer(topics)
    off_topic = s.score(cand("Gardening tips", points=900))
    on_topic = s.score(cand("Gardening agents", points=900))
    assert off_topic.score == 0 and not s.relevant(off_topic)
    assert on_topic.score >= 3 + 3


def test_scorer_forced_topic_and_always(topics):
    s = selection.Scorer(topics)
    c = s.score(cand("Monatsbericht", forced_topic="hiring"))
    assert "hiring" in c.topics
    assert s.relevant(cand("Anything", always=True))


def test_similar_titles():
    assert selection.similar("OpenAI releases GPT-7 with new agent tools",
                             "GPT-7 released by OpenAI with agent tools")
    assert not selection.similar("OpenAI releases GPT-7", "Databricks launches Lakebase")
    assert not selection.similar("AI", "AI")  # too short to judge
    common = selection.common_tokens([f"Claude agents get {w} support" for w in "abc def ghi jkl mno".split()])
    assert {"claude", "agents", "support"} <= common
    assert not selection.similar("Claude agents get memory support", "Claude agents get evals support", common=common)


def test_merge_keeps_best_tier_and_records_corroboration():
    press = cand("OpenAI releases GPT-7 with new agent tools", url="https://theverge.com/a", tier="Press", source="Verge", score=5)
    official = cand("OpenAI releases GPT-7 with agent tools", url="https://openai.com/index/gpt-7", tier="Official", source="OpenAI", score=4)
    press2 = cand("GPT-7 released: OpenAI adds new agent tools", url="https://techcrunch.com/b", tier="Press", source="TC", score=3)
    dup_url = cand("Totally different title", url="https://openai.com/index/gpt-7/?utm_source=x", tier="Official", source="OpenAI", score=1)
    kept = selection.merge_duplicates([press, official, press2, dup_url])
    assert len(kept) == 1
    rep = kept[0]
    assert rep.source == "OpenAI"
    assert {c["source"] for c in rep.corroborated_by} == {"Verge", "TC"}


def test_shortlist_limit_data_quota_and_community_cap():
    items = [cand(f"t{i}", url=f"https://e.com/{i}", score=100 - i, topics=["agents"]) for i in range(10)]
    data = [cand(f"d{i}", url=f"https://d.com/{i}", score=1, topics=["text_to_sql"]) for i in range(3)]
    community = [cand(f"c{i}", url=f"https://c.com/{i}", tier="Community", score=200, topics=["agents"]) for i in range(5)]
    top = selection.shortlist(items + data + community, limit=8, data_quota=2, community_cap=2)
    titles = {c.title for c in top}
    assert len(top) == 8
    assert sum(t.startswith("d") for t in titles) == 2
    assert sum(t.startswith("c") for t in titles) == 2


def test_build_routes_hiring_and_applies_windows(now, tiers, topics):
    s = selection.Scorer(topics)
    fresh = (now - timedelta(days=1)).isoformat()
    old = (now - timedelta(days=5)).isoformat()
    items = [
        cand("Claude agents ship", url="https://anthropic.com/news/a", published=fresh),
        cand("Claude agents old", url="https://anthropic.com/news/b", published=old),
        cand("Databricks pipelines paper", url="https://databricks.com/blog/c", published=old, window_days=7),
        cand("Arbeitsmarkt November", url="https://hiringlab.org/de/x", published=old, forced_topic="hiring"),
        cand("Off topic gardening", url="https://e.com/g", published=fresh),
    ]
    out = selection.build(items, now=now, tiers=tiers, scorer=s, story_days=3, hiring_days=7)
    assert {c.url for c in out["stories"]} == {"https://anthropic.com/news/a", "https://databricks.com/blog/c"}
    assert [c.url for c in out["hiring"]] == ["https://hiringlab.org/de/x"]
