#!/usr/bin/env python3
"""Find and verify the preview image (thumbnail) of one or more article URLs.

Usage:  python3 -I thumbnail.py [--download <dir>] <article_url> [<article_url> ...]
Output: one JSON line per URL, in the order given:
  {"url": ..., "image": <https url or null>, "source": "og:image|twitter:image|...",
   "status": "ok|unverified|fallback", "reason": ...,
   "file": <local 640x336 JPEG>, "sha256": <hex>, "bytes": <size>}   # file/sha256 only with --download

--download saves each usable image as <dir>/thumb-NN.jpg (NN = position of the URL),
center-cropped to 640x336 JPEG with Pillow. The Gmail connector removes every
<img> that points to an external URL, so the email must attach these files inline
and reference them as cid:attN (see SKILL.md step 7).

status "ok"         image found and it answered 200 with an image/* type (not SVG)
status "unverified" image found in the page meta tags but the check could not reach it;
                    still usable (the email's teal cell keeps a failure readable)
status "fallback"   no usable image; use the teal fallback tile with the topic name
"""
import json
import re
import sys
import urllib.parse
import urllib.request
from html.parser import HTMLParser

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130 Safari/537.36")
GENERIC = re.compile(r"(logo|default|placeholder|news-feed|favicon|avatar|icon|blank|spacer)", re.I)
ORDER = ["og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src", "image_src"]


class Meta(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = {}
        self.body_imgs = []
        self.in_body = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").strip().lower()
            if key in ORDER and a.get("content") and key not in self.found:
                self.found[key] = a["content"].strip()
        elif tag == "link" and a.get("rel", "").lower() == "image_src" and a.get("href"):
            self.found.setdefault("image_src", a["href"].strip())
        elif tag == "body":
            self.in_body = True
        elif tag == "img" and self.in_body and len(self.body_imgs) < 30:
            src = a.get("src") or a.get("data-src") or ""
            try:
                w = int(re.sub(r"\D", "", a.get("width", "")) or 0)
            except ValueError:
                w = 0
            if src and not src.startswith("data:") and not src.lower().endswith(".svg"):
                self.body_imgs.append((src, w))


def fetch(url, method="GET", limit=600_000):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read(limit) if method == "GET" else b""


def check_image(url):
    for method in ("HEAD", "GET"):
        try:
            status, ctype, _ = fetch(url, method, limit=2048)
            ctype = ctype.lower()
            if status == 200 and ctype.startswith("image/") and "svg" not in ctype:
                return "ok", ctype
            if method == "GET":
                return "bad", f"{status} {ctype}"
        except Exception as e:  # noqa: BLE001 - report any network error
            err = str(e)
            if method == "GET":
                return "unreachable", err[:120]
    return "unreachable", "no response"


def find(article):
    out = {"url": article, "image": None, "source": None, "status": "fallback", "reason": ""}
    try:
        _, _, raw = fetch(article)
    except Exception as e:  # noqa: BLE001
        out["reason"] = f"article fetch failed: {str(e)[:120]}; try WebFetch for og:image"
        return out
    p = Meta()
    p.feed(raw.decode("utf-8", "replace"))
    candidates = [(k, p.found[k]) for k in ORDER if k in p.found]
    candidates += [("body img", s) for s, w in p.body_imgs if w == 0 or w >= 400][:3]
    tried = []
    for source, src in candidates:
        img = urllib.parse.urljoin(article, src.replace("&amp;", "&"))
        if img.startswith("http://"):
            img = "https://" + img[len("http://"):]
        if not img.startswith("https://") or img in tried:
            continue
        tried.append(img)
        if GENERIC.search(urllib.parse.urlparse(img).path.rsplit("/", 1)[-1]):  # file name only
            out["reason"] += f"skipped generic {img}; "
            continue
        verdict, info = check_image(img)
        if verdict == "ok":
            out.update(image=img, source=source, status="ok", reason=info)
            return out
        if verdict == "unreachable" and source != "body img":
            out.update(image=img, source=source, status="unverified", reason=info)
            return out
        out["reason"] += f"rejected {img} ({info}); "
    if not candidates:
        out["reason"] = "no og:image/twitter:image/body image found"
    return out


W, H = 640, 336  # every thumbnail is cropped to this size so cards line up


def crop_to_thumb(raw: bytes, dest: str) -> tuple[int, int] | None:
    """Center-crop image bytes to a WxH JPEG with Pillow. Returns the source size, or None
    when the image is small or oddly shaped (almost always a logo, icon or banner strip)."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        if w < 400 or h < 200 or w / h > 4 or h / w > 2:
            return None
        s = max(W / w, H / h)
        nw, nh = max(W, round(w * s)), max(H, round(h * s))
        im = im.convert("RGB").resize((nw, nh), Image.LANCZOS)
        left, top = (nw - W) // 2, (nh - H) // 2
        im.crop((left, top, left + W, top + H)).save(dest, "JPEG", quality=72, optimize=True)
        return w, h


def download(result, out_dir, index):
    """Download the image, center-crop it to WxH JPEG, add file + sha256."""
    import hashlib
    import os

    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, f"thumb-{index:02d}.jpg")
    try:
        _, _, raw = fetch(result["image"], limit=15_000_000)
        if crop_to_thumb(raw, dest) is None:
            result.update(status="fallback", reason="image looks like a logo/icon, not a preview")
            return result
        data = open(dest, "rb").read()
        result.update(file=dest, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))
    except Exception as e:  # noqa: BLE001
        result.update(status="fallback", reason=f"download/convert failed: {str(e)[:120]}")
    return result


if __name__ == "__main__":
    args = sys.argv[1:]
    out_dir = None
    if args[:1] == ["--download"]:
        out_dir, args = args[1], args[2:]
    if not args:
        sys.exit(__doc__)
    for i, u in enumerate(args):
        r = find(u)
        if out_dir and r["image"] and r["status"] in ("ok", "unverified"):
            r = download(r, out_dir, i)
        print(json.dumps(r, ensure_ascii=False), flush=True)
