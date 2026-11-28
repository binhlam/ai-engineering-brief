import io
import urllib.error

from PIL import Image

from brief import net, thumbnail


class FakeResp:
    def __init__(self, body=b"ok", status=200, url="https://final.test/a", ctype="text/html"):
        self._body, self.status, self._url = body, status, url
        self.headers = {"Content-Type": ctype}

    def read(self, limit=None):
        return self._body[:limit]

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_returns_final_url_and_body(monkeypatch):
    seen = {}

    def urlopen(req, timeout):
        seen["ua"], seen["method"] = req.get_header("User-agent"), req.get_method()
        return FakeResp(b"hello")

    monkeypatch.setattr(net.urllib.request, "urlopen", urlopen)
    r = net.fetch("https://start.test/a", limit=3)
    assert (r.status, r.url, r.body) == (200, "https://final.test/a", b"hel")
    assert "ai-engineering-brief" in seen["ua"] and seen["method"] == "GET"
    assert net.fetch("https://start.test/a", method="HEAD").body == b""


def test_fetch_http_error_becomes_response(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {"Content-Type": "text/html"}, None)

    monkeypatch.setattr(net.urllib.request, "urlopen", urlopen)
    r = net.fetch("https://blocked.test/")
    assert r.status == 403 and r.body == b""


def png_bytes(size=(1200, 630)):
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def fake_fetch(pages):
    def fetch(url, method="GET", limit=600_000):
        if url not in pages:
            raise OSError("unreachable")
        status, ctype, body = pages[url]
        return status, ctype, body if method == "GET" else b""
    return fetch


def test_find_prefers_og_image_and_skips_generic(monkeypatch):
    html = (b'<html><head><meta property="og:image" content="/static/logo.png">'
            b'<meta name="twitter:image" content="https://cdn.test/hero.jpg"></head><body></body></html>')
    monkeypatch.setattr(thumbnail, "fetch", fake_fetch({
        "https://site.test/post": (200, "text/html", html),
        "https://cdn.test/hero.jpg": (200, "image/jpeg", b""),
    }))
    r = thumbnail.find("https://site.test/post")
    assert r["status"] == "ok" and r["image"] == "https://cdn.test/hero.jpg" and r["source"] == "twitter:image"
    assert "skipped generic" in r["reason"] or r["reason"] == "image/jpeg"


def test_find_fallbacks(monkeypatch):
    monkeypatch.setattr(thumbnail, "fetch", fake_fetch({"https://site.test/plain": (200, "text/html", b"<html><body>no image</body></html>")}))
    assert thumbnail.find("https://site.test/plain")["status"] == "fallback"
    assert thumbnail.find("https://site.test/missing")["status"] == "fallback"  # article unreachable


def test_find_unverified_when_image_unreachable(monkeypatch):
    html = b'<html><head><meta property="og:image" content="https://cdn.test/hero-image.jpg"></head></html>'
    monkeypatch.setattr(thumbnail, "fetch", fake_fetch({"https://site.test/p": (200, "text/html", html)}))
    assert thumbnail.find("https://site.test/p")["status"] == "unverified"


def test_download_crops_and_hashes(monkeypatch, tmp_path):
    monkeypatch.setattr(thumbnail, "fetch", fake_fetch({"https://cdn.test/hero.png": (200, "image/png", png_bytes())}))
    r = thumbnail.download({"image": "https://cdn.test/hero.png", "status": "ok"}, str(tmp_path), 3)
    assert r["file"].endswith("thumb-03.jpg") and len(r["sha256"]) == 64
    assert Image.open(r["file"]).size == (640, 336)
    logo = thumbnail.download({"image": "https://cdn.test/hero.png", "status": "ok"}, str(tmp_path), 4)
    assert logo.get("file")  # same image again: fine
    monkeypatch.setattr(thumbnail, "fetch", fake_fetch({"https://cdn.test/s.png": (200, "image/png", png_bytes((100, 100)))}))
    small = thumbnail.download({"image": "https://cdn.test/s.png", "status": "ok"}, str(tmp_path), 5)
    assert small["status"] == "fallback" and "logo" in small["reason"]
    broken = thumbnail.download({"image": "https://cdn.test/none.png", "status": "ok"}, str(tmp_path), 6)
    assert broken["status"] == "fallback" and "failed" in broken["reason"]
