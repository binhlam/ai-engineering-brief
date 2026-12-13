"""Email layout on phone, tablet and desktop widths, rendered by Chromium through Playwright.

Each viewport runs twice: with the <style> block (clients that honour media queries) and with it
removed (clients such as Gmail apps that drop or ignore it). The layout must work in both.
Screenshots go to $UI_ARTIFACTS (default: a temp folder) for review and CI artifacts.

Chromium is not Gmail: these tests prove the HTML degrades correctly without CSS support; they
do not replace a look at the real inbox."""
import os
import re
import tempfile

import pytest

if os.environ.get("UI_TESTS_REQUIRED"):   # set in the UI test image: a missing browser must fail, not skip
    import playwright.sync_api as pw
else:
    pw = pytest.importorskip("playwright.sync_api")

from brief import render_email  # noqa: E402

from .fixture_brief import make_brief  # noqa: E402

VIEWPORTS = [  # name, width, height, expected cards per row, hero side by side?
    ("phone-375", 375, 812, 1, False),
    ("phone-393", 393, 852, 1, False),
    ("phone-430", 430, 932, 1, False),
    ("tablet-768", 768, 1024, 2, False),
    ("tablet-1024", 1024, 768, 3, True),
    ("desktop-1440", 1440, 1000, 3, True),
]
@pytest.fixture(scope="module")
def pages_html():
    with tempfile.TemporaryDirectory() as tmp:
        html, _ = render_email.render(make_brief(tmp), preview=True)  # images inlined as data: URIs
    stripped = re.sub(r"<style>.*?</style>", "", html, flags=re.S)
    assert "@media" not in stripped
    return {"styled": html, "no-style": stripped}


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


MEASURE = """() => {
  const r = el => el.getBoundingClientRect();
  const cards = [...document.querySelectorAll('.card')].map(r);
  const rows = {};
  for (const c of cards) { const k = Math.round(c.top); rows[k] = (rows[k] || 0) + 1; }
  const firstRow = cards.length ? cards.filter(c => Math.abs(c.top - cards[0].top) < 2).length : 0;
  const overflowing = [...document.querySelectorAll('.card a, .hero-h a, .h1')]
      .filter(el => el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== 'inline').length;
  const texts = [...document.querySelectorAll('div, span, a, li, td')]
      .filter(el => el.childNodes.length && [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()));
  const minFont = Math.min(...texts.map(el => parseFloat(getComputedStyle(el).fontSize)));
  const img = document.querySelector('.hero-img'), txt = document.querySelector('.hero-txt');
  return {
    scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth,
    cardCount: cards.length, firstRow, maxPerRow: Math.max(...Object.values(rows)),
    lastCardLeft: cards.length ? Math.round(Math.min(...cards.filter(c => Math.abs(c.top - cards[cards.length - 1].top) < 2).map(c => c.left))) : 0,
    lastRowCount: cards.length ? cards.filter(c => Math.abs(c.top - cards[cards.length - 1].top) < 2).length : 0,
    firstCardLeft: cards.length ? Math.round(cards[0].left) : 0,
    pageHeight: document.documentElement.scrollHeight,
    minCardWidth: Math.min(...cards.map(c => c.width)),
    cardsOutside: cards.filter(c => c.left < -1 || c.right > window.innerWidth + 1).length,
    heroSideBySide: Math.abs(r(img).top - r(txt).top) < 4 && r(txt).left >= r(img).right - 1,
    heroStacked: r(txt).top >= r(img).bottom - 1,
    overflowing, minFont,
  };
}"""


@pytest.mark.parametrize("variant", ["styled", "no-style"])
@pytest.mark.parametrize("name,width,height,per_row,side_by_side", VIEWPORTS)
def test_layout(browser, pages_html, variant, name, width, height, per_row, side_by_side):
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_content(pages_html[variant], wait_until="load")
    out = os.environ.get("UI_ARTIFACTS") or tempfile.gettempdir()
    os.makedirs(out, exist_ok=True)
    page.screenshot(path=os.path.join(out, f"{name}-{variant}.png"), full_page=True)
    m = page.evaluate(MEASURE)
    page.close()

    assert m["scrollWidth"] <= m["innerWidth"], f"horizontal scroll: {m}"
    assert m["cardCount"] == 11
    assert m["cardsOutside"] == 0, m
    assert m["firstRow"] == per_row and m["maxPerRow"] == per_row, m
    # 11 cards: the last row is incomplete at 2 and 3 per row; it must start at the left edge
    # of the grid like the rows above, not centred.
    if per_row > 1:
        assert m["lastRowCount"] < per_row, m
        assert abs(m["lastCardLeft"] - m["firstCardLeft"]) <= 1, m
    assert m["minCardWidth"] >= min(280, width - 60), m          # never squeezed into slivers
    assert m["overflowing"] == 0, m                              # no words cut or spilling out
    assert m["minFont"] >= 11, m
    if side_by_side:
        assert m["heroSideBySide"], m
    else:
        assert m["heroStacked"], m


@pytest.mark.parametrize("count", [1, 2, 5])
@pytest.mark.parametrize("name,width,height", [("phone-375", 375, 812), ("desktop-1440", 1440, 1000)])
def test_quiet_day_layout(browser, count, name, width, height):
    """A brief with few stories (down to the top story alone) keeps the layout: no sideways
    scroll, one card per story after the first, nothing cut."""
    with tempfile.TemporaryDirectory() as tmp:
        html, _ = render_email.render(make_brief(tmp, count), preview=True)
    page = browser.new_page(viewport={"width": width, "height": height})
    page.set_content(html, wait_until="load")
    out = os.environ.get("UI_ARTIFACTS") or tempfile.gettempdir()
    os.makedirs(out, exist_ok=True)
    page.screenshot(path=os.path.join(out, f"quiet-{count}-{name}.png"), full_page=True)
    m = page.evaluate(MEASURE)
    page.close()

    assert m["scrollWidth"] <= m["innerWidth"], f"horizontal scroll: {m}"
    assert m["cardCount"] == count - 1
    assert m["cardsOutside"] == 0 and m["overflowing"] == 0, m
    assert m["minFont"] >= 11, m
    assert m["heroSideBySide"] if width >= 1024 else m["heroStacked"], m
