from datetime import timezone

from brief import feeds

SRC = {"name": "Feed", "kind": "rss", "tier": "Official", "base": 2, "always": True}

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Claude &amp; agents</title><link>https://example.com/a</link>
<pubDate>Thu, 26 Nov 2026 10:00:00 GMT</pubDate><description>&lt;p&gt;Hello &lt;b&gt;world&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title></title><link>https://example.com/no-title</link></item>
<item><title>No link</title></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Release v1</title><link rel="alternate" href="https://github.com/x/y/releases/v1"/>
<updated>2026-11-26T08:00:00Z</updated><content type="html">Notes</content></entry></feed>"""

SITEMAP = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.anthropic.com/news/claude-new-thing</loc><lastmod>2026-11-26T12:00:00Z</lastmod></url>
<url><loc>https://www.anthropic.com/news</loc><lastmod>2026-11-26T12:00:00Z</lastmod></url>
<url><loc>https://www.anthropic.com/careers/job</loc><lastmod>2026-11-26T12:00:00Z</lastmod></url>
</urlset>"""

HN = b'{"hits": [{"objectID": "42", "title": "Agents everywhere", "url": "https://openai.com/index/x", "points": 350, "num_comments": 80, "created_at": "2026-11-26T09:00:00Z"}, {"objectID": "43", "title": "Ask HN: anything", "url": null, "points": 120, "created_at": "2026-11-26T09:00:00Z"}]}'


def test_parse_date_formats():
    assert feeds.parse_date("Thu, 26 Nov 2026 10:00:00 GMT").hour == 10
    assert feeds.parse_date("2026-11-26T10:00:00Z").tzinfo is not None
    assert feeds.parse_date("2026-11-26T10:00:00").tzinfo == timezone.utc  # naive -> UTC
    assert feeds.parse_date("2026-11-26").day == 26
    assert feeds.parse_date("not a date") is None
    assert feeds.parse_date(None) is None


def test_strip_html_and_limit():
    assert feeds.strip_html("<p>a <b>b</b> &amp; c</p><script>x()</script>") == "a b & c"
    assert feeds.strip_html("word " * 200, limit=20).endswith("…")


def test_rss_items_need_title_and_link():
    items = feeds.parse(RSS, SRC)
    assert len(items) == 1
    c = items[0]
    assert c.title == "Claude & agents" and c.summary == "Hello world"
    assert c.published.startswith("2026-11-26T10:00") and c.tier == "Official"
    assert c.always and c.base == 2


def test_atom_entry():
    c = feeds.parse(ATOM, {**SRC, "kind": "atom"})[0]
    assert c.url == "https://github.com/x/y/releases/v1" and c.published.startswith("2026-11-26T08")


def test_sitemap_filters_paths_and_marks_slug_titles():
    items = feeds.parse(SITEMAP, {**SRC, "kind": "sitemap", "path_filter": ["/news/"]})
    assert [c.url for c in items] == ["https://www.anthropic.com/news/claude-new-thing"]
    assert items[0].title == "Claude new thing" and items[0].title_from_slug


def test_hn_items_keep_thread_and_points():
    items = feeds.parse(HN, {"name": "Hacker News", "kind": "hn", "tier": "Community"})
    assert items[0].url == "https://openai.com/index/x"
    assert items[0].discussion_url == "https://news.ycombinator.com/item?id=42"
    assert (items[0].points, items[0].comments) == (350, 80)
    assert items[1].url == "https://news.ycombinator.com/item?id=43"  # self post links to the thread


def test_arxiv_links_become_https():
    body = ATOM.replace(b"https://github.com/x/y/releases/v1", b"http://arxiv.org/abs/1")
    assert feeds.parse(body, {**SRC, "kind": "arxiv"})[0].url == "https://arxiv.org/abs/1"


def test_source_window_days_carried():
    c = feeds.parse(RSS, {**SRC, "days": 7})[0]
    assert c.window_days == 7


def test_candidate_roundtrip_and_stable_id():
    c = feeds.parse(RSS, SRC)[0]
    d = c.to_dict()
    assert d["id"] == c.id and d["id"].startswith("c")
    assert type(c).from_dict(d) == c
