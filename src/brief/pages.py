"""Read an article page: title, publication date, main text, and the mechanical checks that
do not need a model (page answers, stays on the same site, date in the window, official domain)."""
from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime, timedelta
from html.parser import HTMLParser

from .feeds import iso, parse_date
from .selection import tier_for_url

TEXT_WORDS = 1000
DATE_KEYS = ("article:published_time", "og:published_time", "datepublished", "date", "dc.date",
             "pubdate", "publish-date", "parsely-pub-date", "sailthru.date")


class _Page(HTMLParser):
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "blockquote", "pre", "td"}
    SKIP = {"script", "style", "nav", "footer", "header", "aside", "form", "noscript", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.ld: list[str] = []
        self.times: list[str] = []
        self.blocks: list[tuple[bool, str]] = []   # (inside <article>/<main>, text)
        self.links: list[tuple[bool, str]] = []    # (inside <article>/<main>, href)
        self._skip = 0
        self._main = 0
        self._buf: list[str] | None = None
        self._in_title = False
        self._in_ld = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "script" and "ld+json" in a.get("type", ""):
            self._in_ld = True
            self.ld.append("")
        elif tag == "time" and a.get("datetime"):
            self.times.append(a["datetime"])
        elif tag == "a" and a.get("href", "").startswith("http") and not self._skip:
            self.links.append((self._main > 0, a["href"]))
        if tag in self.SKIP and not self._in_ld:
            self._skip += 1
        if tag in ("article", "main"):
            self._main += 1
        if tag in self.BLOCK and not self._skip:
            self._buf = []

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._in_ld:
            self._in_ld = False
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in ("article", "main") and self._main:
            self._main -= 1
        if tag in self.BLOCK and self._buf is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if len(text) > 30:
                self.blocks.append((self._main > 0, text))
            self._buf = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._in_ld:
            self.ld[-1] += data
        elif self._buf is not None and not self._skip:
            self._buf.append(data)


def _ld_dates(chunks: list[str]) -> list[str]:
    found = []
    for raw in chunks:
        found += re.findall(r'"datePublished"\s*:\s*"([^"]+)"', raw)
    return found


def parse_page(body: bytes) -> dict:
    p = _Page()
    p.feed(body.decode("utf-8", "replace"))
    title = p.meta.get("og:title") or p.meta.get("twitter:title") or p.title
    dates = [p.meta[k] for k in DATE_KEYS if k in p.meta] + _ld_dates(p.ld) + p.times[:1]
    published = next((d for d in (parse_date(x) for x in dates) if d), None)
    main = [t for inside, t in p.blocks if inside]
    blocks = main if sum(len(t) for t in main) > 400 else [t for _, t in p.blocks]
    words = " ".join(blocks).split()
    text = " ".join(words[:TEXT_WORDS]) + (" …" if len(words) > TEXT_WORDS else "")
    links = [h for inside, h in p.links if inside] or [h for _, h in p.links]
    return {"title": re.sub(r"\s+", " ", title).strip(), "published": iso(published),
            "text": text, "words": len(words), "links": links,
            "description": p.meta.get("og:description") or p.meta.get("description") or ""}


BLOCK_PHRASES = re.compile(r"cookie|consent|einwilligung|zustimmung|privacy center|advertising and tracking|"
                           r"subscribe to continue|continue reading with|already a subscriber|sign in to continue|"
                           r"enable javascript|are you a robot|captcha", re.I)


def blocked_page(text: str) -> bool:
    """Consent walls, paywalls and bot checks: the 'article' is mostly boilerplate about access.
    Three different access phrases near the top mark such a page."""
    head = " ".join(text.split()[:250])
    return len({m.lower() for m in BLOCK_PHRASES.findall(head)}) >= 3


def same_site(a: str, b: str) -> bool:
    ha = urllib.parse.urlsplit(a).netloc.lower().removeprefix("www.")
    hb = urllib.parse.urlsplit(b).netloc.lower().removeprefix("www.")
    return ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha)


def checks(cand: dict, final_url: str, status: int, page: dict, *, now: datetime, days: int,
           tiers: dict) -> dict:
    """Facts a model must not be trusted to judge. Each value is True/False."""
    page_date = parse_date(page.get("published"))
    # Items found through an aggregator (Hacker News) carry the submission date, not the article's:
    # an old article can be submitted today. Without a date on the page itself they cannot count
    # as official news; they stay usable only as community discussion.
    from_aggregator = bool(cand.get("discussion_url"))
    published = page_date or parse_date(cand.get("published"))
    domain_tier = tier_for_url(final_url, tiers)
    if from_aggregator and page_date is None and domain_tier in ("Official", "Press"):
        domain_tier = None
    return {
        "page_ok": status == 200 and page.get("words", 0) >= 60 and not blocked_page(page.get("text", "")),
        "same_site": same_site(cand["url"], final_url),
        "date_in_window": published is not None and now - timedelta(days=days) <= published <= now + timedelta(hours=12),
        "official_domain": domain_tier == "Official",
        "press_domain": domain_tier == "Press",
        "social_domain": domain_tier == "Social",
        "published": iso(published),
        "page_dated": page_date is not None,
    }


def official_link(page: dict, article_url: str, tiers: dict) -> str | None:
    """First link in the article body that points to an article on an official publisher:
    the original a press report is based on. Home pages, short paths and links back to the
    same site are skipped."""
    for href in page.get("links", []):
        p = urllib.parse.urlsplit(href)
        segments = [x for x in p.path.split("/") if x]
        if same_site(href, article_url) or not segments:
            continue
        if len(segments) == 1 and len(segments[0]) < 12:
            continue  # /about, /pricing, /careers ...
        if tier_for_url(href, tiers) == "Official":
            return href.split("#")[0]
    return None
