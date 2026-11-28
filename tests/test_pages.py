from datetime import timedelta

from brief import pages

from .conftest import article_html


def test_parse_page_title_date_text_links():
    html = article_html("Big release", links=["https://openai.com/index/big-release", "https://x.com/a"])
    p = pages.parse_page(html.encode())
    assert p["title"] == "Big release"
    assert p["published"].startswith("2026-11-26T10:00")
    assert p["words"] > 200 and "Menu" not in p["text"]  # <nav> is skipped, <article> preferred
    assert p["links"][0] == "https://openai.com/index/big-release"


def test_parse_page_ld_json_date_and_truncation():
    words = " ".join(["w"] * 3000)
    html = ('<html><head><script type="application/ld+json">{"datePublished": "2026-11-25T09:00:00Z"}</script></head>'
            f'<body><p>{words}</p></body></html>')
    p = pages.parse_page(html.encode())
    assert p["published"].startswith("2026-11-25T09")
    assert len(p["text"].split()) == pages.TEXT_WORDS + 1 and p["text"].endswith("…")


def test_blocked_page_detection():
    wall = "We use cookies. Consent required. See the Privacy Center. " * 3
    assert pages.blocked_page(wall)
    assert not pages.blocked_page("A normal article about cookies and cookie banners. " * 20)


def test_checks(now, tiers):
    cand = {"url": "https://www.anthropic.com/news/x", "published": None}
    page = {"words": 300, "text": "text " * 300, "published": (now - timedelta(days=1)).isoformat()}
    ch = pages.checks(cand, "https://anthropic.com/news/x", 200, page, now=now, days=3, tiers=tiers)
    assert ch["page_ok"] and ch["same_site"] and ch["date_in_window"] and ch["official_domain"]
    moved = pages.checks(cand, "https://spam.example/x", 200, page, now=now, days=3, tiers=tiers)
    assert not moved["same_site"] and not moved["official_domain"]
    thin = pages.checks(cand, cand["url"], 200, {**page, "words": 10}, now=now, days=3, tiers=tiers)
    assert not thin["page_ok"]
    stale = pages.checks(cand, cand["url"], 200, {**page, "published": (now - timedelta(days=9)).isoformat()},
                         now=now, days=3, tiers=tiers)
    assert not stale["date_in_window"]
    fallback = pages.checks({**cand, "published": now.isoformat()}, cand["url"], 200, {**page, "published": None},
                            now=now, days=3, tiers=tiers)
    assert fallback["date_in_window"]  # page has no date: the feed date is used
    assert not pages.checks(cand, cand["url"], 404, page, now=now, days=3, tiers=tiers)["page_ok"]


def test_official_link_skips_same_site_short_paths_and_non_official(tiers):
    page = {"links": ["https://www.infoq.com/news/other",       # same site
                      "https://openai.com/pricing",             # short single segment
                      "https://github.com/someone/repo",        # not an official org
                      "https://openai.com/index/new-model-release"]}
    assert pages.official_link(page, "https://www.infoq.com/news/a", tiers) == "https://openai.com/index/new-model-release"
    assert pages.official_link({"links": []}, "https://www.infoq.com/a", tiers) is None


def test_aggregator_items_need_a_date_on_the_page(now, tiers):
    hn = {"url": "https://research.google/blog/old-paper", "published": now.isoformat(),
          "discussion_url": "https://news.ycombinator.com/item?id=1"}
    undated = {"words": 300, "text": "text " * 300, "published": None}
    ch = pages.checks(hn, hn["url"], 200, undated, now=now, days=3, tiers=tiers)
    assert not ch["official_domain"] and not ch["page_dated"]          # old paper resubmitted today
    dated = {**undated, "published": now.isoformat()}
    assert pages.checks(hn, hn["url"], 200, dated, now=now, days=3, tiers=tiers)["official_domain"]
    feed_item = {k: v for k, v in hn.items() if k != "discussion_url"}
    assert pages.checks(feed_item, hn["url"], 200, undated, now=now, days=3, tiers=tiers)["official_domain"]
