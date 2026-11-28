"""Parse feed bytes into Candidates. Pure functions: no network, easy to test."""
from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .models import Candidate

SUMMARY_CHARS = 400


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_date(text: str | None) -> datetime | None:
    """RFC 822 (RSS) or ISO 8601 (Atom, sitemaps). Naive dates are taken as UTC."""
    if not text:
        return None
    s = text.strip()
    for parse in (parsedate_to_datetime, lambda x: datetime.fromisoformat(x.replace("Z", "+00:00"))):
        try:
            d = parse(s)
        except (TypeError, ValueError, IndexError):
            continue
        if d is None:
            continue
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s[:10]):
        try:
            return datetime.fromisoformat(s[:10]).replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def iso(d: datetime | None) -> str | None:
    return d.astimezone(timezone.utc).isoformat() if d else None


def strip_html(text: str | None, limit: int = SUMMARY_CHARS) -> str:
    if not text:
        return ""
    t = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", html.unescape(t)).strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + " …"
    return t


def _child_text(el: ET.Element, *names: str) -> str | None:
    for c in el:
        if local(c.tag) in names and (c.text or "").strip():
            return c.text.strip()
    return None


def _atom_link(el: ET.Element) -> str | None:
    best = None
    for c in el:
        if local(c.tag) == "link":
            rel = c.get("rel", "alternate")
            href = c.get("href") or (c.text or "").strip()
            if href and rel == "alternate":
                return href
            best = best or href
    return best


def parse_rss_or_atom(body: bytes, src: dict) -> list[Candidate]:
    root = ET.fromstring(body)
    out = []
    for el in root.iter():
        name = local(el.tag)
        if name not in ("item", "entry"):
            continue
        title = strip_html(_child_text(el, "title"), 300)
        link = _atom_link(el) if name == "entry" else (_child_text(el, "link") or _atom_link(el))
        if not title or not link:
            continue
        date = parse_date(_child_text(el, "pubDate", "published", "updated", "date", "issued"))
        summary = strip_html(_child_text(el, "description", "summary", "content", "encoded"))
        out.append(_make(src, title, link.strip(), date, summary))
    return out


def parse_arxiv(body: bytes, src: dict) -> list[Candidate]:
    items = parse_rss_or_atom(body, src)
    for c in items:  # arXiv abstract pages are canonical over http and https
        c.url = c.url.replace("http://", "https://")
    return items


def parse_sitemap(body: bytes, src: dict) -> list[Candidate]:
    """Sitemaps carry only URL + lastmod. The title comes from the URL slug; the deep-read
    stage replaces it with the page title and checks the real publication date."""
    root = ET.fromstring(body)
    paths = src.get("path_filter") or []
    out = []
    for el in root.iter():
        if local(el.tag) != "url":
            continue
        loc = _child_text(el, "loc")
        if not loc or (paths and not any(p in loc for p in paths)):
            continue
        slug = loc.rstrip("/").rsplit("/", 1)[-1]
        if not slug or slug in ("news", "engineering"):
            continue
        title = slug.replace("-", " ").strip().capitalize()
        c = _make(src, title, loc, parse_date(_child_text(el, "lastmod")), "")
        c.title_from_slug = True
        out.append(c)
    return out


def parse_hn(body: bytes, src: dict) -> list[Candidate]:
    out = []
    for h in json.loads(body).get("hits", []):
        title = (h.get("title") or "").strip()
        if not title:
            continue
        thread = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        url = h.get("url") or thread
        date = parse_date(h.get("created_at"))
        c = _make(src, title, url, date, "")
        c.discussion_url = thread
        c.points = int(h.get("points") or 0)
        c.comments = int(h.get("num_comments") or 0)
        out.append(c)
    return out


def _make(src: dict, title: str, url: str, date: datetime | None, summary: str) -> Candidate:
    return Candidate(title=title, url=url, source=src["name"], tier=src.get("tier", "Community"),
                     published=iso(date), summary=summary, forced_topic=src.get("topic"),
                     always=bool(src.get("always")), base=int(src.get("base", 0)),
                     window_days=src.get("days"))


PARSERS = {"rss": parse_rss_or_atom, "atom": parse_rss_or_atom, "arxiv": parse_arxiv,
           "sitemap": parse_sitemap, "hn": parse_hn}


def parse(body: bytes, src: dict) -> list[Candidate]:
    return PARSERS[src["kind"]](body, src)
