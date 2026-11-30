"""Turn the raw feed items into a short, ranked candidate list. Pure functions."""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta

from .feeds import parse_date
from .models import Candidate

TIER_RANK = {"Official": 0, "Press": 1, "Community": 2}
STOP = {"the", "and", "for", "with", "from", "into", "how", "new", "now", "its", "are", "you", "your",
        "what", "why", "this", "that", "der", "die", "das", "und", "mit", "für", "von", "ein", "eine"}
TRACKING = re.compile(r"^(utm_|ref$|ref_|source$|fbclid|gclid|mc_)")


# ---------- URLs and tiers ----------

def canonical_url(url: str) -> str:
    p = urllib.parse.urlsplit(url.strip())
    host = p.netloc.lower().removeprefix("www.")
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(p.query)
                                    if not TRACKING.match(k)])
    path = p.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(("https", host, path, query, ""))


def tier_for_url(url: str, tiers: dict) -> str | None:
    """Official / Press / Social / None, by domain (subdomains count) or domain/path prefix."""
    p = urllib.parse.urlsplit(url)
    host = p.netloc.lower().removeprefix("www.")
    target = host + p.path
    best, best_len = None, 0
    for tier in ("Official", "Press", "Social"):
        for entry in tiers.get(tier, []):
            if "/" in entry:
                hit = target == entry or target.startswith(entry.rstrip("/") + "/")
            else:
                hit = host == entry or host.endswith("." + entry)
            if hit and len(entry) > best_len:  # most specific entry wins (linkedin.com/blog/engineering vs linkedin.com)
                best, best_len = tier, len(entry)
    return best


def retier(c: Candidate, tiers: dict) -> Candidate:
    """Items linked from a community aggregator take the tier of the page they link to."""
    if c.discussion_url:
        t = tier_for_url(c.url, tiers)
        c.tier = t if t in ("Official", "Press") else "Community"
    return c


# ---------- date window ----------

def in_window(c: Candidate, now: datetime, days: int) -> bool:
    d = parse_date(c.published)
    return d is not None and now - timedelta(days=days) <= d <= now + timedelta(hours=12)


# ---------- keyword scoring ----------

def _kw_regex(kw: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + re.escape(kw) + r"(?!\w)", re.I)


class Scorer:
    def __init__(self, topics_cfg: dict):
        self.min_score = int(topics_cfg.get("min_score", 3))
        self.topics = {name: (int(t["weight"]), [_kw_regex(k) for k in t["keywords"]])
                       for name, t in topics_cfg["topics"].items()}

    def score(self, c: Candidate) -> Candidate:
        topics, total = [], c.base
        for name, (weight, regexes) in self.topics.items():
            in_title = any(r.search(c.title) for r in regexes)
            in_summary = not in_title and any(r.search(c.summary) for r in regexes)
            if in_title or in_summary:
                topics.append(name)
                total += weight * (2 if in_title else 1)
        if c.forced_topic and c.forced_topic not in topics:
            topics.append(c.forced_topic)
        if topics:  # popularity only counts for items that are on topic
            total += min(c.points // 100, 3)
        c.topics, c.score = topics, total
        return c

    def relevant(self, c: Candidate) -> bool:
        return c.always or c.score >= self.min_score


# ---------- duplicates and corroboration ----------

def title_tokens(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9äöüß][a-z0-9äöüß.\-]+", title.lower()) if w not in STOP and len(w) > 2}


def similar(a: str, b: str, threshold: float = 0.5, common: frozenset = frozenset()) -> bool:
    """Jaccard similarity of title words, ignoring words that are common in today's batch
    ('Claude', 'agents', ...): two different Claude stories must not merge on those alone."""
    ta, tb = title_tokens(a), title_tokens(b)
    if len(ta) < 3 or len(tb) < 3:
        return False
    ta, tb = ta - common, tb - common
    if len(ta) < 2 or len(tb) < 2:
        return False
    return len(ta & tb) / len(ta | tb) >= threshold


def common_tokens(titles: list[str]) -> frozenset:
    df: dict[str, int] = {}
    for t in titles:
        for w in title_tokens(t):
            df[w] = df.get(w, 0) + 1
    limit = max(3, len(titles) // 10)
    return frozenset(w for w, n in df.items() if n > limit)


def merge_duplicates(items: list[Candidate]) -> list[Candidate]:
    """Same canonical URL or very similar title = same story. Keep the best-tier, best-scored
    item; the others are recorded in corroborated_by (independent coverage of the claim)."""
    ordered = sorted(items, key=lambda c: (TIER_RANK.get(c.tier, 3), -c.score))
    common = common_tokens([c.title for c in items])
    kept: list[Candidate] = []
    by_url: dict[str, Candidate] = {}
    for c in ordered:
        key = canonical_url(c.url)
        rep = by_url.get(key) or next((k for k in kept if similar(k.title, c.title, common=common)), None)
        if rep is None:
            kept.append(c)
            by_url[key] = c
            continue
        by_url.setdefault(key, rep)
        if canonical_url(rep.url) != key and all(canonical_url(x["url"]) != key for x in rep.corroborated_by):
            rep.corroborated_by.append({"source": c.source, "url": c.url, "tier": c.tier})
        rep.topics = sorted(set(rep.topics) | set(c.topics))
        rep.score = max(rep.score, c.score) + 1
        rep.points, rep.comments = max(rep.points, c.points), max(rep.comments, c.comments)
        rep.discussion_url = rep.discussion_url or c.discussion_url
    return kept


# ---------- the shortlist ----------

DATA_TOPICS = {"data_engineering", "text_to_sql"}


def shortlist(items: list[Candidate], limit: int, data_quota: int = 8, community_cap: int = 12) -> list[Candidate]:
    ranked = sorted(items, key=lambda c: (-c.score, TIER_RANK.get(c.tier, 3), c.title))
    community = [c for c in ranked if c.tier == "Community"][community_cap:]
    ranked = [c for c in ranked if c not in community]  # community threads must not crowd out sources
    top = ranked[:limit]
    # data engineering / text-to-SQL is a daily goal: make room for up to data_quota of them
    missing = [c for c in ranked if DATA_TOPICS & set(c.topics) and c not in top]
    missing = missing[:max(0, data_quota - sum(1 for c in top if DATA_TOPICS & set(c.topics)))]
    if missing:
        top = top[:max(0, limit - len(missing))] + missing
    return sorted(top, key=lambda c: (-c.score, TIER_RANK.get(c.tier, 3), c.title))


def already_sent(c: Candidate, sent: set[str]) -> bool:
    """The item, or any coverage merged into it, was linked in an earlier brief."""
    return canonical_url(c.url) in sent or any(canonical_url(o["url"]) in sent for o in c.corroborated_by)


def build(items: list[Candidate], *, now: datetime, tiers: dict, scorer: Scorer,
          story_days: float = 3, hiring_days: int = 7, limit: int = 80,
          sent_urls: set[str] | frozenset = frozenset()) -> dict:
    """`story_days` may be a fraction (the window starts at the last sent brief); sources with
    their own `window_days` (papers, engineering blogs) keep it. `sent_urls` are the canonical
    URLs earlier briefs linked: those stories are dropped and listed in `already_sent`."""
    stories, hiring = [], []
    for c in items:
        retier(c, tiers)
        scorer.score(c)
        if "hiring" in c.topics:
            if in_window(c, now, hiring_days):
                hiring.append(c)
            if c.forced_topic == "hiring":
                continue
        if in_window(c, now, c.window_days or story_days) and scorer.relevant(c):
            stories.append(c)
    stories, hiring = merge_duplicates(stories), merge_duplicates(hiring)
    dropped = [c for c in stories + hiring if already_sent(c, sent_urls)]
    gone = {id(c) for c in dropped}
    stories = shortlist([c for c in stories if id(c) not in gone], limit)
    hiring = sorted((c for c in hiring if id(c) not in gone), key=lambda c: -c.score)[:15]
    return {"stories": stories, "hiring": hiring, "already_sent": dropped}
