#!/usr/bin/env python3
"""Render the Daily AI Engineering News Brief from a JSON content file.

Usage:
  python3 -I render_email.py brief.json <out_dir>            # email: images as cid:attN
  python3 -I render_email.py brief.json <out_dir> --preview  # browser preview: remote image URLs

Writes <out_dir>/brief.html, <out_dir>/brief.txt and, in email mode,
<out_dir>/attachments.json: the inline attachments in cid order, each
{"cid": "att0", "file": ..., "sha256": ..., "filename": ..., "mimeType": "image/jpeg"}.
The mailers attach them inline in that order, so each image is referenced as cid:attN.

The layout lives here, not in the model's head: the model only writes the content, and
code merges it with the checked facts into brief.json (see pipeline.py and assemble.py).
"""
import hashlib
import html
import json
import os
import sys

TEAL = "#0f766e"
TEAL_DARK = "#0b3b38"
TEAL_PALE = "#e8f6f5"
TEAL_LINE = "#b7e3df"
INK = "#12202b"
BODY = "#3c4a55"
MUTED = "#6b7780"
LINE = "#e3e7ea"
FONT = "Inter,Helvetica,Arial,sans-serif"

CSS = """
  body { margin:0; padding:0; }
  a { color:%s; }
  /* Progressive enhancement only. The layout already wraps without this block (inline-block
     columns with max-width), because some clients, e.g. Gmail apps, drop or ignore <style>. */
  @media only screen and (max-width:640px) {
    .pad { padding-left:14px !important; padding-right:14px !important; }
    .h1 { font-size:25px !important; line-height:1.22 !important; }
    .hero-h { font-size:21px !important; }
    .col, .hero-img, .hero-txt { max-width:100%% !important; width:100%% !important; margin-left:0 !important; margin-right:0 !important; }
    .hero-txt { padding:14px 0 0 0 !important; }
  }
""" % TEAL


def esc(s):
    return html.escape(s or "", quote=True)


def raw(s):
    """Fields documented as HTML-allowed (links/bold only) pass through as written."""
    return s or ""


class Images:
    def __init__(self, preview):
        self.preview = preview
        self.attachments = []

    def src(self, story):
        f = story.get("image_file")
        if self.preview:
            if f and os.path.exists(f):  # embed the same cropped JPEG the email will carry
                import base64
                return "data:image/jpeg;base64," + base64.b64encode(open(f, "rb").read()).decode()
            return story.get("image_url")
        if not f or not os.path.exists(f):
            return None
        data = open(f, "rb").read()
        cid = f"att{len(self.attachments)}"
        self.attachments.append({
            "cid": cid, "file": os.path.abspath(f),
            "sha256": hashlib.sha256(data).hexdigest(),
            "filename": f"{cid}.jpg", "mimeType": "image/jpeg",
        })
        return f"cid:{cid}"


def pill(tag):
    return (f'<span style="display:inline-block;background:{TEAL_PALE};color:{TEAL};font-size:11px;'
            f'font-weight:700;letter-spacing:1px;text-transform:uppercase;padding:3px 9px;border-radius:999px;'
            f'font-family:{FONT}">{esc(tag)}</span>')


def meta(s):
    return (f'<div style="font-size:12px;color:{MUTED};margin-top:10px;font-family:{FONT}">'
            f'<span style="font-weight:700;letter-spacing:.6px;text-transform:uppercase">{esc(s.get("tier"))}</span>'
            f' &middot; {esc(s.get("source_name"))}{" &middot; " if s.get("source_name") else ""}{esc(s.get("date"))} &middot; '
            f'<a href="{esc(s["url"])}" style="color:{TEAL};font-weight:700;text-decoration:none">Read source &rarr;</a></div>')


WIDTH = 1000        # desktop sheet; narrower screens shrink it to 100%
CARD_W = 300        # card max width: 3 per row on desktop, 2 on tablets, 1 on phones
GAP = 7             # horizontal margin on each side of a card
CARD_IMG = 300      # card image width (fills the card)
HERO_IMG_W = 470    # top story image column (max width)
HERO_TXT_W = 430    # top story text column (max width; leaves room for a scrollbar)
SIDE_W = 465        # side-by-side panels (hiring, charts)


def why(s, size=13):
    if not s.get("why"):
        return ""
    return (f'<div style="margin-top:10px;padding:7px 10px;border-left:3px solid {TEAL};background:#f6faf9;'
            f'font-size:{size}px;line-height:1.5;color:{INK};font-family:{FONT}"><b>Why it matters:</b> {esc(s["why"])}</div>')


def fallback_tile(label, width, height, radius="10px"):
    return (f'<table role="presentation" class="fbwrap" width="{width}" cellpadding="0" cellspacing="0" border="0" style="width:100%">'
            f'<tr><td height="{height}" bgcolor="{TEAL}" align="center" valign="middle" '
            f'style="height:{height}px;border-radius:{radius};color:#ffffff;font-family:{FONT};font-size:16px;font-weight:700;'
            f'line-height:1.3;padding:0 14px">{esc(label)}</td></tr></table>')


def img_tag(src, alt, width, href, radius="10px"):
    return (f'<a href="{esc(href)}" style="text-decoration:none;display:block"><img src="{esc(src)}" alt="{esc(alt)}" width="{width}" '
            f'style="display:block;width:100%;max-width:{width}px;height:auto;border:0;border-radius:{radius};'
            f'background:{TEAL};color:#ffffff;font-family:{FONT};font-size:14px;font-weight:700"></a>')


def media(s, imgs, width, height, radius):
    src = imgs.src(s)
    label = s.get("fallback_label") or s["title"]
    return img_tag(src, label, width, s["url"], radius) if src else fallback_tile(label, width, height, radius)


def column(inner, max_w, cls, style=""):
    """One inline-block column. Columns sit side by side while they fit and wrap one per row on
    narrow screens, with or without CSS media queries (hybrid email layout)."""
    return (f'<div class="{cls}" style="display:inline-block;vertical-align:top;width:100%;max-width:{max_w}px;'
            f'text-align:left;font-size:14px;{style}">{inner}</div>')


def mso_wrap(cells, widths):
    """Outlook for Windows ignores max-width: give it a ghost table with fixed columns."""
    out, opened = "", False
    for i, (cell, w) in enumerate(zip(cells, widths)):
        out += f'<!--[if mso]>{"<table role=presentation cellpadding=0 cellspacing=0><tr>" if i == 0 else ""}<td width="{w}" valign="top"><![endif]-->'
        out += cell
        out += '<!--[if mso]></td><![endif]-->'
        opened = True
    if opened:
        out += "<!--[if mso]></tr></table><![endif]-->"
    return out


def hero(s, imgs):
    """Top story: image left, text right when there is room; stacked on phones."""
    img = column(media(s, imgs, HERO_IMG_W, 247, "12px"), HERO_IMG_W, "hero-img")
    txt = column(f"""{pill(s["tag"])}
      <div class="hero-h" style="font-size:24px;line-height:1.25;font-weight:800;color:{INK};margin:10px 0 8px;font-family:{FONT};overflow-wrap:break-word"><a href="{esc(s["url"])}" style="color:{INK};text-decoration:none">{esc(s["title"])}</a></div>
      <div style="font-size:15px;line-height:1.6;color:{BODY};font-family:{FONT}">{esc(s["summary"])}</div>
      {why(s, 14)}
      {meta(s)}""", HERO_TXT_W, "hero-txt", "padding:14px 0 0 0;box-sizing:border-box")
    return f"""
<tr><td class="pad" style="padding:22px 24px 6px">
  <div style="font-size:11px;font-weight:700;letter-spacing:2px;color:{MUTED};text-transform:uppercase;margin-bottom:10px;font-family:{FONT}">Top story</div>
  <div class="hero" style="font-size:0;text-align:left">{mso_wrap([img, hero_gap() + txt], [HERO_IMG_W, HERO_TXT_W + 22])}</div>
</td></tr>"""


def hero_gap():
    # a spacer that only takes room when both columns share a row (it wraps away on phones)
    return '<div class="hero-gap" style="display:inline-block;width:22px;font-size:0;line-height:0">&nbsp;</div>'


def card(s, imgs):
    inner = f"""{media(s, imgs, CARD_IMG, 158, "11px 11px 0 0")}
      <div style="padding:12px 14px 14px;font-family:{FONT}">
        {pill(s["tag"])}
        <div style="font-size:16px;line-height:1.3;font-weight:700;color:{INK};margin:8px 0 6px;overflow-wrap:break-word"><a href="{esc(s["url"])}" style="color:{INK};text-decoration:none">{esc(s["title"])}</a></div>
        <div style="font-size:13px;line-height:1.55;color:{BODY}">{esc(s["summary"])}</div>
        {why(s)}
        {meta(s)}
      </div>"""
    return column(inner, CARD_W, "col card",
                  f"margin:0 {GAP}px 14px;background:#ffffff;border:1px solid {LINE};border-radius:12px;box-sizing:border-box")


def grid(cells, widths, fill_width=None, fill_count=0):
    """Wrapping row of inline-block columns, centred; equal widths, natural heights.

    The block of columns is centred in the sheet, but an incomplete last row must start at the left
    like the rows above it. Invisible zero-height fillers of column width complete that row, so the
    centring applies to a full row and the real columns keep their left position (works for any
    number of columns per row, without CSS support)."""
    fillers = ""
    if fill_width and fill_count:
        one = (f'<div class="col-fill" aria-hidden="true" style="display:inline-block;vertical-align:top;width:100%;'
               f'max-width:{fill_width}px;margin:0 {GAP}px;height:0;line-height:0;font-size:0;box-sizing:border-box"></div>')
        fillers = "<!--[if !mso]><!-->" + one * fill_count + "<!--<![endif]-->"
    return (f'<div class="grid" style="font-size:0;text-align:center;padding:14px 0 0">{mso_wrap(cells, widths)}'
            f'{fillers}</div>')


def section_label(text):
    return f"""
<tr><td class="pad" style="padding:22px 24px 0">
  <div style="font-size:12px;font-weight:700;letter-spacing:2px;color:{TEAL};text-transform:uppercase;font-family:{FONT};padding-bottom:8px;border-bottom:2px solid {TEAL}">{esc(text)}</div>
</td></tr>"""


def panel(label, inner, pale=False, max_w=SIDE_W):
    """A bordered panel as a wrapping column (side by side when there is room)."""
    bg = TEAL_PALE if pale else "#ffffff"
    bd = TEAL_LINE if pale else LINE
    body = (f'<div style="font-size:12px;font-weight:700;letter-spacing:2px;color:{TEAL};text-transform:uppercase;margin-bottom:10px">{esc(label)}</div>'
            f'{inner}')
    return column(body, max_w, "col panel",
                  f"margin:0 {GAP}px 14px;background:{bg};border:1px solid {bd};border-radius:12px;padding:16px 18px;"
                  f"box-sizing:border-box;font-family:{FONT}")


def hiring_inner(h):
    note = f'<div style="font-size:13px;color:{MUTED};margin-bottom:8px">{esc(h.get("note"))}</div>' if h.get("note") else ""
    items = "".join(f'<li style="margin-bottom:8px">{raw(i)}</li>' for i in h.get("items", []))
    ul = f'<ul style="margin:0;padding-left:18px;font-size:14px;line-height:1.6;color:{INK}">{items}</ul>' if items else ""
    take = (f'<div style="margin-top:10px;font-size:14px;line-height:1.6;color:{INK}"><b>For a backend/full-stack + AI agents profile:</b> '
            f'{esc(h["takeaway"])}</div>') if h.get("takeaway") else ""
    return note + ul + take


def chart(c):
    axis = c.get("axis_max") or max(b["value"] for b in c["bars"]) or 1
    rows = ""
    for b in c["bars"]:
        pct = max(1, min(100, round(100 * b["value"] / axis)))
        color = b.get("color") or TEAL
        rows += f"""
    <div style="font-size:13px;color:{INK};margin:9px 0 4px;font-family:{FONT}">{esc(b["label"])}</div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
      <td width="{pct}%" bgcolor="{color}" style="height:12px;border-radius:3px;font-size:0;line-height:0">&nbsp;</td>
      <td style="padding-left:8px;font-size:13px;font-weight:700;color:{INK};white-space:nowrap;font-family:{FONT}">{esc(b["display"])}</td>
      {'<td width="' + str(100 - pct) + '%"></td>' if pct < 85 else ''}
    </tr></table>"""
    return (f'<div style="font-size:15px;font-weight:700;color:{INK};margin:4px 0 2px">{esc(c["title"])}</div>'
            f'{rows}<div style="font-size:11px;color:{MUTED};margin:10px 0 16px">{raw(c.get("source_html"))}</div>')


def in_pad(inner):
    return f'<tr><td class="pad" style="padding:0 10px">{inner}</td></tr>'


def render(data, preview=False):
    imgs = Images(preview)
    stories = data["stories"]
    body = hero(stories[0], imgs)
    if len(stories) > 1:
        body += section_label("More stories")
        cards = [card(s, imgs) for s in stories[1:]]
        body += in_pad(grid(cards, [CARD_W + 2 * GAP] * len(cards), fill_width=CARD_W, fill_count=2))
    side = []
    if data.get("hiring"):
        side.append(panel("Germany SE hiring", hiring_inner(data["hiring"])))
    if data.get("charts"):
        side.append(panel("At a glance", "".join(chart(c) for c in data["charts"])))
    if side:
        body += section_label("Market & numbers")
        body += in_pad(grid(side, [SIDE_W + 2 * GAP] * len(side)))
    if data.get("tip"):
        t = data["tip"]
        tip = panel("Tip of the day",
                    f'<div style="font-size:15px;line-height:1.65;color:{INK}">{esc(t["text"])} '
                    f'<a href="{esc(t["url"])}" style="color:{TEAL};font-weight:700;text-decoration:none">Read more &rarr;</a></div>',
                    pale=True, max_w=WIDTH)
        body += in_pad(grid([tip], [WIDTH]))
    sources = " &middot; ".join(f'<a href="{esc(s["url"])}" style="color:{MUTED}">{esc(s["label"])}</a>'
                                for s in data.get("sources", []))
    rumours = f'<br><b>Rumours, not verified:</b> {esc(data["rumours"])}' if data.get("rumours") else ""
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="x-apple-disable-message-reformatting">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<title>Daily AI Engineering News Brief - {esc(data["date"])}</title>
<style>{CSS}</style></head>
<body style="margin:0;padding:0;background:#f1f3f4">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#f1f3f4">
<tr><td align="center" style="padding:20px 8px">
<table role="presentation" class="wrap" width="{WIDTH}" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="width:100%;max-width:{WIDTH}px;border-radius:14px;border-collapse:separate;overflow:hidden">
<tr><td class="pad" bgcolor="{TEAL_DARK}" style="padding:24px 24px 22px;border-radius:14px 14px 0 0">
  <div style="font-size:12px;font-weight:700;letter-spacing:2px;color:#7fd6cc;text-transform:uppercase;font-family:{FONT}">AI Engineering Brief &middot; {esc(data["display_date"])}</div>
  <div class="h1" style="font-size:30px;line-height:1.2;font-weight:800;color:#ffffff;margin:10px 0 8px;font-family:{FONT}">{esc(data["headline"])}</div>
  <div style="font-size:14px;line-height:1.5;color:#c9e6e2;font-family:{FONT}">{esc(data["subtitle"])}</div>
</td></tr>
{body}
<tr><td class="pad" style="padding:12px 24px 24px">
  <div style="border-top:1px solid {LINE};padding-top:14px;font-size:12px;line-height:1.7;color:{MUTED};font-family:{FONT}">
    <b>Sources:</b> {sources}{rumours}<br>Generated automatically by Claude.
  </div>
</td></tr>
</table>
</td></tr></table>
</body></html>"""
    return page, imgs.attachments


def plain(data):
    lines = [f'Daily AI Engineering News Brief - {data["date"]}', "", data["headline"], ""]
    for s in data["stories"]:
        lines.append(f'[{s["tag"]}] {s["title"]} ({s.get("tier")}, {s.get("date")})')
        lines.append(f'  {s["url"]}')
    if data.get("tip"):
        lines += ["", "TIP OF THE DAY", data["tip"]["text"], data["tip"]["url"]]
    lines += ["", "Generated automatically by Claude."]
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    data = json.load(open(sys.argv[1]))
    out = sys.argv[2]
    preview = "--preview" in sys.argv
    os.makedirs(out, exist_ok=True)
    page, atts = render(data, preview)
    open(os.path.join(out, "brief.html"), "w").write(page)
    open(os.path.join(out, "brief.txt"), "w").write(plain(data))
    if not preview:
        json.dump(atts, open(os.path.join(out, "attachments.json"), "w"), indent=1)
    print(json.dumps({"html": os.path.join(out, "brief.html"), "html_bytes": len(page.encode()),
                      "inline_images": len(atts), "stories": len(data["stories"])}))
