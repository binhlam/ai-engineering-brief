import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from brief import net

PKG = Path(__file__).resolve().parents[1] / "src" / "brief"
NOW = datetime(2026, 11, 27, 7, 0, tzinfo=ZoneInfo("Europe/Berlin"))  # a Friday


@pytest.fixture
def tiers():
    return json.loads((PKG / "config" / "tiers.json").read_text())


@pytest.fixture
def topics():
    return json.loads((PKG / "config" / "topics.json").read_text())


@pytest.fixture
def now():
    return NOW


class FakeWeb:
    """Maps URL -> (status, body, final_url). Unknown URLs answer 404."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.calls = []

    def add(self, url, body, status=200, final=None, ctype="text/html"):
        self.pages[url] = (status, body.encode() if isinstance(body, str) else body, final or url, ctype)

    def __call__(self, url, **kw):
        self.calls.append(url)
        if url not in self.pages:
            return net.Response(404, url, "", b"")
        status, body, final, ctype = self.pages[url]
        if isinstance(body, Exception):
            raise body
        return net.Response(status, final, ctype, body)


class CaptureMailer:
    """Stands in for SMTP/SES in tests: keeps the emails instead of sending them."""

    def __init__(self):
        self.emails = []

    def deliver(self, email):
        self.emails.append(email)
        return {"transport": "capture", "status": "ready"}


@pytest.fixture
def web():
    return FakeWeb()


def article_html(title, published="2026-11-26T10:00:00Z", words=200, links=()):
    body = " ".join(f"word{i}" for i in range(words))
    anchors = "".join(f'<a href="{h}">link</a>' for h in links)
    return (f'<html><head><title>{title}</title><meta property="og:title" content="{title}">'
            f'<meta property="article:published_time" content="{published}"></head>'
            f'<body><nav><p>Menu menu menu menu menu menu menu menu</p></nav><article><h1>{title}</h1>'
            f'<p>{body}</p><p>{anchors} More text here for the article body.</p></article></body></html>')
