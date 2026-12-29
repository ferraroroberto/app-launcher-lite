"""Geometry check shared by two tests: the session bar's icon and title sit where
the Coding tab header's do, so opening a session reads as the same header with
new words.

Boxes come from the rendered page, never from CSS: the header's glyph and the
first text node of its title, against the bar's glyph and the first text node of
its title. Text width is the one thing that differs (the words), so it is not
compared.
"""
from __future__ import annotations

from playwright.sync_api import Page

from tests.e2e.fixtures.waits import stable_read

# Within a pixel, per the acceptance criteria.
_TOL = 1.0

_MEASURE = """
(sel) => {
  const root = document.querySelector(sel.title);
  if (!root) return null;
  const icon = root.querySelector('svg.icon');
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node && !node.textContent.trim()) node = walker.nextNode();
  if (!icon || !node) return null;
  const range = document.createRange();
  range.selectNodeContents(node);
  const box = (r) => ({ x: r.left, y: r.top, w: r.width, h: r.height });
  const title = getComputedStyle(root);
  const text = getComputedStyle(node.parentElement);
  return {
    icon: box(icon.getBoundingClientRect()),
    text: box(range.getBoundingClientRect()),
    type: [text.fontFamily, text.fontSize, text.fontWeight].join('|'),
    textColor: text.color,
    iconColor: getComputedStyle(icon).color,
    shown: root.getClientRects().length > 0,
  };
}
"""

_HEAD = {"title": "#paneClaude .home-head .home-title"}
_BAR = {"title": "#terminalOverlay #terminalTitle"}


def head_boxes(page: Page) -> dict:
    """The Coding tab header's glyph and title, once the tab is laid out."""
    box = stable_read(lambda: page.evaluate(_MEASURE, _HEAD))
    assert box and box["shown"], "the Coding header's title is not laid out"
    return box


def bar_boxes(page: Page) -> dict:
    box = stable_read(lambda: page.evaluate(_MEASURE, _BAR))
    assert box and box["shown"], "the session bar's icon and title are not laid out"
    return box


def assert_bar_matches_head(
    head: dict, bar: dict, *, chief: bool, where: str, docked: bool = False
) -> None:
    """The bar's icon box and title text match the header's.

    A bar that covers the header (a phone) puts the glyph and the words on the
    header's own coordinates. ``docked`` beside the list (a wide window) the two
    are in different columns and the bar centres its own row, so only the sizes
    and the glyph-to-text gap are compared. ``chief``: the glyph is the
    accent-coloured crown, not the header's muted one.
    """
    def near(a: float, b: float, what: str) -> None:
        assert abs(a - b) <= _TOL, f"{where}: {what} is {a:.2f}, the Coding header's is {b:.2f}"

    for axis in ("w", "h"):
        near(bar["icon"][axis], head["icon"][axis], f"icon {axis}")
    near(bar["text"]["h"], head["text"]["h"], "title h")
    near(
        bar["text"]["x"] - (bar["icon"]["x"] + bar["icon"]["w"]),
        head["text"]["x"] - (head["icon"]["x"] + head["icon"]["w"]),
        "gap from icon to title",
    )
    if not docked:
        for part, label in (("icon", "icon"), ("text", "title")):
            for axis in ("x", "y"):
                near(bar[part][axis], head[part][axis], f"{label} {axis}")
    assert bar["type"] == head["type"], (
        f"{where}: title type is {bar['type']}, the Coding header's is {head['type']}"
    )
    assert bar["textColor"] == head["textColor"], f"{where}: title colour differs"
    if not chief:
        assert bar["iconColor"] == head["iconColor"], f"{where}: icon colour differs"
