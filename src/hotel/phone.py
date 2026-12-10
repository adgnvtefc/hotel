"""Checks that a screen fits a phone, for Playwright tests.

A test opens a screen at each size in SIZES and asks for its problems; an empty list
passes. Only screens a test opens are checked, so screens that should scroll (a reading
page, a long list) are simply left out, or their scrolling parts named in `may_scroll`.

    from hotel.phone import SIZES, fit_problems
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(url)
    assert fit_problems(page, may_scroll=".messages") == []
"""

# A small iPhone and a large one, in CSS pixels.
SIZES = ((375, 667), (430, 932))

# iPhone zooms in on a text box whose text is smaller than this, in CSS pixels.
SMALLEST_INPUT_TEXT = 16

_FIT = """
(maySelector) => {
  const W = innerWidth, H = innerHeight, slack = 1, problems = [];
  const name = el => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '')
    + (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\\s+/).join('.') : '');
  const shown = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const mayScroll = el => !!maySelector && !!el.closest(maySelector);
  const root = document.scrollingElement || document.documentElement;
  if (root.scrollHeight > H + slack) problems.push(`the page scrolls: ${root.scrollHeight}px tall in a ${H}px window`);
  if (root.scrollWidth > W + slack) problems.push(`the page is ${root.scrollWidth}px wide in a ${W}px window`);
  for (const el of document.querySelectorAll('body *')) {
    if (!shown(el) || mayScroll(el)) continue;
    const s = getComputedStyle(el);
    if (/auto|scroll/.test(s.overflowY) && el.scrollHeight > el.clientHeight + slack)
      problems.push(`${name(el)} scrolls: ${el.scrollHeight}px of content in ${el.clientHeight}px`);
    if (/auto|scroll/.test(s.overflowX) && el.scrollWidth > el.clientWidth + slack)
      problems.push(`${name(el)} scrolls sideways: ${el.scrollWidth}px of content in ${el.clientWidth}px`);
  }
  // Anything you read or tap must be on screen, unless it sits in a part that may scroll.
  for (const el of document.querySelectorAll('button, a[href], input, select, textarea, h1, h2, h3, [role=button]')) {
    if (!shown(el) || mayScroll(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.top < -slack || r.left < -slack || r.bottom > H + slack || r.right > W + slack)
      problems.push(`${name(el)} is cut off: it spans ${Math.round(r.left)},${Math.round(r.top)} to ${Math.round(r.right)},${Math.round(r.bottom)} in a ${W}x${H} window`);
  }
  return problems;
}
"""

_VIEWPORT = """
() => {
  const meta = document.querySelector('meta[name=viewport]');
  if (!meta) return ['there is no viewport meta tag'];
  const content = meta.content.replace(/\\s/g, '').toLowerCase(), problems = [];
  if (/maximum-scale=1(\\.0*)?(,|$)/.test(content)) problems.push('pinch-to-zoom is off: the viewport tag sets maximum-scale=1');
  if (/user-scalable=(no|0)(,|$)/.test(content)) problems.push('pinch-to-zoom is off: the viewport tag sets user-scalable=no');
  return problems;
}
"""

_INPUTS = """
(smallest) => [...document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select')]
  .filter(el => el.getBoundingClientRect().width > 0)
  .map(el => [el, parseFloat(getComputedStyle(el).fontSize)])
  .filter(([, size]) => size < smallest)
  .map(([el, size]) => `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''} has ${size}px text; iPhone zooms in on text boxes under ${smallest}px`)
"""


def fit_problems(page, may_scroll: str | None = None) -> list[str]:
    """What keeps the screen on show from fitting the window: the page or any part of it
    scrolling, or something to read or tap cut off. `may_scroll` is a CSS selector for
    parts that are meant to scroll (a list, a chat); they and what is inside them are skipped."""
    return page.evaluate(_FIT, may_scroll)


def viewport_problems(page) -> list[str]:
    """Pinch-to-zoom turned off for the whole page by the viewport tag."""
    return page.evaluate(_VIEWPORT)


def input_problems(page) -> list[str]:
    """Text boxes on show whose text is small enough that iPhone zooms in on them."""
    return page.evaluate(_INPUTS, SMALLEST_INPUT_TEXT)
