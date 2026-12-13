#!/usr/bin/env python3
"""Gate before sending: check that the rendered email matches the approved design and content rules.
The screen-size behaviour itself is tested with Playwright in tests/ui/.

Usage:  python3 -I validate_email.py <brief.json> <out_dir>
        (out_dir = where render_email.py wrote brief.html, brief.txt, attachments.json)
Output: one JSON object {"ok": bool, "errors": [...], "warnings": [...], "stats": {...}}
Exit:   0 when ok, 1 when any error. Do not send the email unless this exits 0.

Errors block sending; warnings go into the run report.
"""
import hashlib
import json
import os
import re
import struct
import sys

TIERS = {"Official", "Press", "Community"}
TEAL = "#0f766e"
GMAIL_CLIP_BYTES = 100_000   # Gmail clips HTML bodies above ~102 KB
THUMB_SIZE = (640, 336)


def jpeg_size(path):
    """Return (width, height) of a baseline or progressive JPEG, or None."""
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return None
        while True:
            b = f.read(1)
            while b and b != b"\xff":
                b = f.read(1)
            while b == b"\xff":
                b = f.read(1)
            if not b:
                return None
            marker = b[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                f.read(3)
                h, w = struct.unpack(">HH", f.read(4))
                return w, h
            seg = f.read(2)
            if len(seg) < 2:
                return None
            f.seek(struct.unpack(">H", seg)[0] - 2, 1)


def main(brief_path, out_dir):
    errors, warnings = [], []
    data = json.load(open(brief_path))
    html_path = os.path.join(out_dir, "brief.html")
    txt_path = os.path.join(out_dir, "brief.txt")
    att_path = os.path.join(out_dir, "attachments.json")
    for p in (html_path, txt_path, att_path):
        if not os.path.exists(p):
            errors.append(f"missing {os.path.basename(p)}: run render_email.py without --preview")
    if errors:
        return errors, warnings, {}
    html = open(html_path, encoding="utf-8").read()
    atts = json.load(open(att_path))
    stories = data.get("stories") or []

    # ---- content ----
    for k in ("date", "display_date", "headline", "subtitle"):
        if not str(data.get(k) or "").strip():
            errors.append(f"brief.json: '{k}' is empty")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(data.get("date", ""))):
        errors.append("brief.json: 'date' must be YYYY-MM-DD")
    # The count never blocks a brief: a quiet day is sent with the stories it has. A run with no
    # story at all does not reach this gate (pipeline.run ends it with the status "no-stories").
    if not stories:
        errors.append("no stories: nothing to send")
    elif not 9 <= len(stories) <= 12:
        warnings.append(f"{len(stories)} stories (target 9-12)")
    seen = set()
    for i, s in enumerate(stories):
        name = f"story {i + 1} ({(s.get('title') or '?')[:40]})"
        for k in ("tag", "title", "summary", "why", "date", "source_name"):
            if not str(s.get(k) or "").strip():
                errors.append(f"{name}: '{k}' is empty")
        if s.get("tier") not in TIERS:
            errors.append(f"{name}: tier must be Official, Press or Community, got {s.get('tier')!r}")
        url = s.get("url") or ""
        if not url.startswith("https://"):
            errors.append(f"{name}: url must be https, got {url[:60]!r}")
        if url in seen:
            errors.append(f"{name}: duplicate url")
        seen.add(url)
        for host in ("x.com/", "twitter.com/", "linkedin.com/", "youtube.com/", "youtu.be/"):
            if host in url and s.get("tier") != "Community":
                errors.append(f"{name}: links to {host.rstrip('/')} but is tiered {s.get('tier')}; social posts alone are not a verified source")
        if s.get("tag") == "COMMUNITY DISCUSSION" and s.get("tier") != "Community":
            errors.append(f"{name}: COMMUNITY DISCUSSION must be tier Community")
        if len(re.findall(r"[.!?](\s|$)", s.get("summary") or "")) > 4:
            warnings.append(f"{name}: summary has more than 4 sentences")
        if "why it matters" in (s.get("summary") or "").lower():
            errors.append(f"{name}: move the 'Why it matters' text from summary into 'why'")
        if not s.get("image_file") and not str(s.get("fallback_label") or "").strip():
            errors.append(f"{name}: no image and no fallback_label (would render an empty tile)")
    h = data.get("hiring")
    if h:
        for j, item in enumerate(h.get("items") or []):
            if "<a href=" not in item:
                errors.append(f"hiring item {j + 1}: needs a source link")
            if not re.search(r"(19|20)\d\d", item):
                errors.append(f"hiring item {j + 1}: needs a date")
    for c in data.get("charts") or []:
        if not str(c.get("source_html") or "").strip():
            errors.append(f"chart '{c.get('title')}': missing source")
        for b in c.get("bars") or []:
            if not isinstance(b.get("value"), (int, float)):
                errors.append(f"chart '{c.get('title')}': bar {b.get('label')!r} value is not a number")
    if not data.get("tip") or not str(data["tip"].get("url", "")).startswith("https://"):
        errors.append("tip of the day missing or without https url")

    # ---- design: template v3 (hybrid columns that wrap without media queries) ----
    checks = {
        "<style> block with the phone media query (enhancement)": "@media only screen and (max-width:640px)" in html,
        "dark header": 'bgcolor="#0b3b38"' in html,
        "top story (image left / text right, wrapping)": 'class="hero-img"' in html and 'class="hero-txt"' in html,
        "wrapping card grid": 'class="grid"' in html,
        # A brief with one story has only the top story, so there is no card to check.
        "inline-block columns with max-width": len(stories) < 2 or re.search(r'class="col card" style="display:inline-block;[^"]*max-width:\d+px', html) is not None,
        "1000px sheet": "max-width:1000px" in html,
    }
    for label, ok in checks.items():
        if not ok:
            errors.append(f"design: {label} not found; render with render_email.py, do not hand-edit HTML")
    cards = len(re.findall(r'class="col card"', html))
    if stories and cards != len(stories) - 1:
        errors.append(f"design: {cards} cards in the grid, expected {len(stories) - 1}")
    if "executive summary" in html.lower():
        errors.append("design: executive summary is not part of the approved template")
    if re.search(r'<td[^>]*bgcolor="%s"[^>]*>\s*</td>' % TEAL, html):
        errors.append("design: empty teal media tile")

    # ---- images: only inline cid images are allowed ----
    external = re.findall(r'<img[^>]+src="(https?:[^"]+)"', html)
    if external:
        errors.append(f"{len(external)} <img> with external URLs; mail clients block them. Use image_file + inline attachments")
    if "data:image" in html:
        errors.append("data: images found; this is a --preview render, not the email render")
    cids = re.findall(r'src="cid:(att\d+)"', html)
    expected = [f"att{i}" for i in range(len(atts))]
    if cids != expected:
        errors.append(f"cid references {cids} do not match attachments.json order {expected}")
    with_image = [s for s in stories if s.get("image_file")]
    if len(atts) != len(with_image):
        errors.append(f"{len(atts)} inline attachments but {len(with_image)} stories have image_file")
    total = 0
    for a in atts:
        f = a.get("file", "")
        if not os.path.exists(f):
            errors.append(f"{a.get('cid')}: file missing {f}")
            continue
        raw = open(f, "rb").read()
        total += len(raw)
        if hashlib.sha256(raw).hexdigest() != a.get("sha256"):
            errors.append(f"{a.get('cid')}: sha256 does not match the file")
        size = jpeg_size(f)
        if size != THUMB_SIZE:
            errors.append(f"{a.get('cid')}: image is {size}, expected {THUMB_SIZE}; use thumbnail.py --download")
    if total > 10_000_000:
        errors.append(f"inline images total {total // 1024} KB; keep under 10 MB")
    coverage = len(with_image) / len(stories) if stories else 0
    if coverage < 0.7:
        warnings.append(f"only {len(with_image)}/{len(stories)} stories have a thumbnail (target 70%); say why in the report")

    # ---- size / text ----
    hb = len(html.encode("utf-8"))
    if hb > GMAIL_CLIP_BYTES:
        errors.append(f"HTML is {hb // 1024} KB; Gmail clips above ~102 KB. Shorten summaries or drop a story")
    txt = open(txt_path, encoding="utf-8").read()
    for s in stories:
        if s.get("url") and s["url"] not in txt:
            errors.append(f"plain-text version misses the link for {s.get('title', '')[:40]!r}")
            break

    stats = {"stories": len(stories), "cards": cards, "inline_images": len(atts),
             "image_kb": total // 1024, "html_kb": hb // 1024,
             "tiers": {t: sum(1 for s in stories if s.get("tier") == t) for t in sorted(TIERS)}}
    return errors, warnings, stats


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    errs, warns, stats = main(sys.argv[1], sys.argv[2])
    print(json.dumps({"ok": not errs, "errors": errs, "warnings": warns, "stats": stats}, indent=1, ensure_ascii=False))
    sys.exit(0 if not errs else 1)
