"""The shared session row (issue #1433, step 1/7 of #1432), on both tabs.

The Code tab's session rows and the Board's session cards render one
anatomy of a one-line title and a one-line meta line, chips only for
exceptions. A Board card leads with the agent's avatar; a Code row (#1556)
shows no agent and is the Team OS conversation row: a status mark before the
kebab, swipe right to Stop and left to Copy link. "full control" is gone,
"detached" is a neutral chip, a stalled Board session carries a danger
"stalled" chip, and nothing draws a left-edge status border or dims an idle
card. A session carrying the shared
cross-tab title shows that same title on both tabs.

Hermetic: the session list and the Board payload are route-mocked before
``goto()`` (#510), with fictional sessions.
"""

from __future__ import annotations

import json as _json
import re
import time

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_session_row, stub_session_mirror
from tests.e2e.fixtures.waits import stable_eval, wait_until

pytestmark = pytest.mark.smoke

_NOW = int(time.time())
_SHARED_SID = "s-shared"
_SHARED_NAME = "Fixing the chunk merge bug"

_SESSIONS = [
    {"session_id": "s-chief", "kind": "pty", "agent": "copilot", "label": "chief",
     "project_dir": "E:/stub/control-room", "name": "chief", "flags": "",
     "started_at": _NOW - 7200, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": "", "manual_title": "chief", "output_chars": 10},
    {"session_id": "s-pty", "kind": "pty", "agent": "copilot", "label": "",
     "project_dir": "E:/stub/demo-garden", "name": "demo-garden", "flags": "",
     "started_at": _NOW - 600, "alive": True, "rows": 40, "cols": 120,
     "live_title": "",
     "prompt_title": "a deliberately long session title that cannot fit on one phone line",
     "manual_title": "", "output_chars": 10},
    {"session_id": "s-remote", "kind": "remote", "agent": "copilot", "label": "",
     "project_dir": "E:/stub/a-rather-long-project-folder-name-for-the-meta-line",
     "name": "remote", "flags": "", "started_at": _NOW - 60, "alive": True,
     "live_title": "", "prompt_title": "detached worker", "manual_title": "",
     "output_chars": 0},
    # One live session carrying the shared cross-tab title (fleet-config#302),
    # on both tabs under the same id.
    {"session_id": _SHARED_SID, "kind": "pty", "agent": "copilot", "label": "",
     "project_dir": "E:/stub/photo-lab", "name": "photo-lab", "flags": "",
     "started_at": _NOW - 300, "alive": True, "rows": 40, "cols": 120,
     "live_title": "", "prompt_title": "", "manual_title": "", "output_chars": 10,
     "shared_name": _SHARED_NAME, "shared_name_source": None},
]


def _card(sid: str, status: str, **extra) -> dict:
    card = {"session_id": sid, "kind": "pty", "agent": "copilot", "alive": True,
            "project_dir": "E:/stub/demo-garden", "name": "demo-garden",
            "live_title": "", "prompt_title": sid + " title", "project": "demo-garden",
            "status": status, "age_seconds": 300, "started_at": "2026-09-10T11:00:00Z"}
    card.update(extra)
    return card


_BOARD = {
    "generated_at": "2026-09-10T12:00:00Z",
    "columns": {
        "backlog": [],
        "claude_turn": [
            _card("b-chief", "working", label="chief", name="chief", manual_title="chief"),
            _card("b-idle", "idle"),
            _card(_SHARED_SID, "working", project_dir="E:/stub/photo-lab", name="photo-lab",
                  project="photo-lab", prompt_title="", shared_name=_SHARED_NAME,
                  shared_name_source=None),
        ],
        "your_turn": [_card("b-stalled", "stalled"), _card("b-wait", "awaiting-input")],
        "other": [], "done": [],
    },
    "github": {"fetched_at": "2026-09-10T12:00:00Z", "error": None},
    "live_sessions": {"available": True, "error": None},
    "sessions_state": {"available": True, "stale": False, "updated_at": None},
    "active_issues": {"available": True, "updated_at": None, "count": 0},
}


def _mock(page: Page) -> None:
    def json_route(pattern: str, body: dict) -> None:
        page.route(re.compile(pattern), lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(body)))
    json_route(r".*/api/claude-code/sessions$", {"sessions": _SESSIONS})
    json_route(r".*/api/board(\?.*)?$", _BOARD)
    json_route(r".*/api/board/chief-plan$", {"state": "empty"})
    json_route(r".*/api/claude-code/git-status$", {"projects": []})
    json_route(r".*/api/board/github/refresh$", {"fetched_at": None, "error": None})


# One read per row (#1346): the row, its title and meta, and every chip, so a
# rebuild between reads can never mix two renders.
_ROW_GEOMETRY = """el => {
  if (!el.isConnected) return null;
  // Both tabs' rows are action-rows (#1502, #1556): the <li>, whose 60px
  // include the hairline above it.
  const tap = el;
  const r = tap.getBoundingClientRect();
  // The same anatomy on both tabs.
  const title = el.querySelector('.action-row-title');
  const meta = el.querySelector('.srow-meta, .action-row-meta');
  const line = (n) => parseFloat(getComputedStyle(n).lineHeight);
  const chips = Array.from(el.querySelectorAll('.srow-meta .chip, .action-row-meta .chip')).map(c => {
    const b = c.getBoundingClientRect();
    return {text: c.textContent, inside: b.right <= r.right + 0.5,
            whole: c.scrollWidth <= c.clientWidth + 0.5};
  });
  const style = getComputedStyle(tap);
  return {
    height: r.height,
    titleOneLine: title.getBoundingClientRect().height <= line(title) + 1,
    metaOneLine: meta.getBoundingClientRect().height <= line(meta) + 1,
    avatar: el.querySelector('.avatar') ? el.querySelector('.avatar').getBoundingClientRect().width : 0,
    chips,
    borderLeft: parseFloat(style.borderLeftWidth),
    opacity: parseFloat(style.opacity),
  };
}"""


def _assert_two_line_row(geom: dict, what: str, avatar: int) -> None:
    assert 60 <= geom["height"] <= 64, f"{what}: row is {geom['height']}px, not two lines"
    assert geom["titleOneLine"], f"{what}: title wraps"
    assert geom["metaOneLine"], f"{what}: meta wraps"
    assert geom["avatar"] == avatar, f"{what}: avatar is {geom['avatar']}px"
    assert geom["borderLeft"] == 0, f"{what}: left-edge status border is back"
    assert geom["opacity"] == 1, f"{what}: the card is dimmed"
    for c in geom["chips"]:
        assert c["inside"] and c["whole"], f"{what}: chip {c['text']!r} is cut"


@pytest.mark.iphone
def test_code_rows_and_board_cards_share_the_session_row(
    authed_page: Page, base_url: str
) -> None:
    _mock(authed_page)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    # -- Code tab --
    def row(sid: str):
        return authed_page.locator(f'#sessionsList li[data-session-id="{sid}"]')

    expect(row("s-pty")).to_be_visible(timeout=10_000)
    expect(authed_page.locator("#sessionsList")).not_to_contain_text("full control")
    # No avatar and no agent anywhere on a Code row (#1556).
    expect(authed_page.locator("#sessionsList :is(.avatar, .agent-icon, .session-agent-icon)")).to_have_count(0)
    # The normal case gets no chip; a detached row says so, neutrally.
    expect(row("s-pty").locator(".chip")).to_have_count(0)
    detached = row("s-remote").locator(".chip.session-detached")
    expect(detached).to_have_text("detached")
    expect(detached).to_have_attribute("data-tone", "neutral")
    # Meta is the folder, then the uptime as a tail figure, on Code.
    expect(row("s-pty").locator(".srow-meta-text")).to_have_text("demo-garden")
    expect(row("s-pty").locator(".action-row-meta-tail")).to_have_text(
        re.compile(r"^up \d+m"))
    for sid in ("s-chief", "s-pty", "s-remote"):
        _assert_two_line_row(stable_eval(row(sid), _ROW_GEOMETRY), sid, 0)
    # Both tabs call the same sessionTitle(), so the shared title is the one
    # name the Code row and the Board card show for that session.
    expect(row(_SHARED_SID).locator(".name")).to_have_text(_SHARED_NAME)

    # -- Board --
    authed_page.locator("#tabBoard").click()

    def card(sid: str):
        return authed_page.locator(f'#boardColumns li.board-item[data-session-id="{sid}"]')

    expect(card("b-stalled")).to_be_visible(timeout=10_000)
    stalled = card("b-stalled").locator(".chip.board-stalled-chip")
    expect(stalled).to_have_text("stalled")
    expect(stalled).to_have_attribute("data-tone", "danger")
    # Status is plain meta, the age its tail figure: "repo · status", "age";
    # stalled says it once, as the chip.
    expect(card("b-wait").locator(".board-card-meta .action-row-meta-text")).to_have_text(
        "demo-garden · needs you")
    expect(card("b-wait").locator(".board-card-meta .action-row-meta-tail").first).to_have_text("5m")
    expect(card("b-stalled").locator(".board-card-meta .action-row-meta-text")).to_have_text(
        "demo-garden")
    expect(card("b-stalled").locator(".board-card-meta .action-row-meta-tail").first).to_have_text(
        "5m")
    expect(card("b-wait").locator(".chip")).to_have_count(0)
    expect(card("b-idle").locator('.avatar-badge[data-badge="alive"]')).to_have_count(1)
    for sid in ("b-idle", "b-stalled", "b-wait"):
        _assert_two_line_row(stable_eval(card(sid), _ROW_GEOMETRY), sid, 36)
    expect(card(_SHARED_SID).locator(".board-card-title")).to_have_text(_SHARED_NAME)
    # The brand mark is a sprite <svg>, so its accessible name is aria-label.
    expect(card(_SHARED_SID).locator(".board-agent-icon")).to_have_attribute(
        "aria-label", "GitHub Copilot CLI")

    # Tap behaviour is unchanged: the card still toggles its drawer.
    card("b-wait").locator("button.board-card").click()
    expect(card("b-wait").locator(".board-drawer")).to_be_visible()

    authed_page.locator("#tabClaude").click()
    _check_marks_swipes_and_hover(authed_page, base_url)
    _check_cpu_figures(authed_page, base_url)


# Each row's status, and the mark it must draw (None: no mark).
_MARKS = [
    ("m-work", {"board_status": "working"}, "running"),
    ("m-wait", {"board_status": "awaiting-input"}, "waiting"),
    ("m-idle", {"board_status": "idle"}, "idle"),
    ("m-remote", {"board_status": "working", "kind": "remote"}, None),
    ("m-unread", {"board_status": None}, "unknown"),
]

# Synthetic touch pointer events through the real handlers (the vendored swipe.js);
# Playwright's touch emulation only taps.
_SWIPE = """async (el, dx) => {
  const surface = el.querySelector('.action-row-swipe-surface');
  const r = surface.getBoundingClientRect();
  const x0 = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  const fire = (kind, x) => surface.dispatchEvent(new PointerEvent(kind, {
    pointerId: 7, pointerType: 'touch', isPrimary: true,
    clientX: x, clientY: y, bubbles: true, cancelable: true,
  }));
  fire('pointerdown', x0);
  for (let i = 1; i <= 8; i++) {
    await new Promise((done) => setTimeout(done, 16));
    fire('pointermove', x0 + dx * i / 8);
  }
  fire('pointerup', x0 + dx);
}"""


def _check_marks_swipes_and_hover(authed_page: Page, base_url: str) -> None:
    """The Code rows' marks, swipes and hover, on a second session list."""
    authed_page.set_viewport_size({"width": 390, "height": 844})
    sessions = [
        {**_SESSIONS[1], "session_id": sid, "name": sid, "prompt_title": sid,
         "board_column": "claude_turn", **extra}
        for sid, extra, _ in _MARKS
    ]
    authed_page.route(re.compile(r".*/api/claude-code/sessions$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps({"sessions": sessions})))
    stops: list = []
    authed_page.route(re.compile(r".*/api/claude-code/sessions/[^/]+/stop$"), lambda route: (
        stops.append(route.request.url),
        route.fulfill(status=200, content_type="application/json", body="{}")))
    authed_page.add_init_script(
        "window.__copied = []; Object.defineProperty(navigator, 'clipboard', {value: "
        "{writeText: (t) => { window.__copied.push(t); return Promise.resolve(); }}})")
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    def row(sid: str):
        return authed_page.locator(f'#sessionsList li[data-session-id="{sid}"]')

    for sid, _, mark in _MARKS:
        expect(row(sid)).to_be_visible(timeout=10_000)
        if mark is None:
            expect(row(sid).locator(".action-row-status")).to_have_count(0)
        else:
            expect(row(sid).locator(f'.action-row-status[data-status="{mark}"]')).to_have_attribute(
                "aria-label", re.compile(r"\S"))
    # The kebabs share one column, marked row or not, running chief or not.
    edges = stable_eval(authed_page.locator("#sessionsList"), """el => Array.from(
        el.querySelectorAll('.session-kebab'), k => Math.round(k.getBoundingClientRect().right))""")
    assert len(set(edges)) == 1 and len(edges) == len(_MARKS) + 1, edges

    # Swipe left copies the link and stops nothing.
    row("m-idle").evaluate(_SWIPE, -330)
    expect(authed_page.locator("#toast")).to_contain_text("link copied")
    assert authed_page.evaluate("window.__copied")[0].endswith("?session=m-idle")
    assert stops == []

    # Swipe right stops; the red mark stays for as long as the row does.
    row("m-work").evaluate(_SWIPE, 330)
    wait_until(authed_page, lambda: len(stops) == 1, "the stop POST")
    assert stops[0].endswith("/m-work/stop")
    expect(row("m-work").locator('.action-row-status[data-status="stopping"]')).to_have_attribute(
        "aria-label", "Stopping")

    # A pointer device highlights the whole row; a touch screen has no hover.
    if authed_page.evaluate("matchMedia('(hover: hover) and (pointer: fine)').matches"):
        surface_of = row("m-wait").locator(".action-row-swipe-surface")
        # The sliding surface is opaque, so the row's fill is its inset shadow.
        resting = stable_eval(surface_of, "el => getComputedStyle(el).boxShadow")
        row("m-wait").locator(".session-kebab").hover()
        expect(surface_of).not_to_have_css("box-shadow", resting)


# A working row's CPU reading (the server's, already smoothed).
_LOAD = {"percent": 30, "hot": True, "cores_used": 4.8, "cores": 16, "memory_mb": 3277}
_PROCESSES = {"load": _LOAD, "state": "ok", "total": 1, "processes": [
    {"pid": 11, "name": "python.exe", "entry": "pytest", "cpu_percent": 22.0, "memory_mb": 900}]}


# A row's mark against its own row and text: where its centre sits, and the room
# between the text column's end and what the trailing pair draws.
_MARK_GEOMETRY = """el => Array.from(el.querySelectorAll('li.session-item, li.chief-stopped-row'), li => {
  const box = (e) => e.getBoundingClientRect();
  const mark = li.querySelector('.action-row-status, .chief-verb');
  const share = li.querySelector('.lane-share');
  const m = box(mark), row = box(li);
  const main = li.querySelector('.action-row-main');
  const textEnd = box(main).right - parseFloat(getComputedStyle(main).paddingRight);
  const drawn = box(mark.querySelector('svg') || mark);
  return {x: Math.round(m.left + m.width / 2),
          y: Math.round(m.top + m.height / 2 - (row.top + row.height / 2)),
          gap: (share ? box(share) : drawn).left - textEnd,
          share: share ? Math.round(box(share).right) : null,
          kebab: box(li.querySelector('.session-kebab')).left - m.right};
})"""

_TOTALS = {"state": "ok", "percent": 56, "owners": [
    {"id": "lane", "percent": 22.0}, {"id": "job", "percent": 0.4}, {"id": "app", "percent": 21.0},
    {"id": "other", "percent": 12.6}, {"id": "idle", "percent": 44.0}]}


def _check_cpu_figures(authed_page: Page, base_url: str) -> None:
    """Every row has a plain figure (a dash when unknown) beside its status mark,
    in one column clear of the text; a known one opens the processes instead of
    the session, whose header shows the same figure. The CPU fold under the rows
    follows."""
    sessions = [
        {**_SESSIONS[1], "session_id": "m-ring", "board_status": "working", "load": _LOAD},
        {**_SESSIONS[1], "session_id": "m-blind", "board_status": "working", "load": None},
    ]
    body = {"sessions": sessions}
    # The header and the CPU fold are drawn from this one answer.
    load = {"level": "normal", "reason": None, "cpu": _TOTALS, "top": [], "cores": 8}

    def json_route(pattern: str, payload: dict) -> None:
        authed_page.route(re.compile(pattern), lambda route: route.fulfill(
            status=200, content_type="application/json", body=_json.dumps(payload)))
    json_route(r".*/api/claude-code/sessions$", body)
    json_route(r".*/api/system/load$", load)
    json_route(r".*/api/claude-code/sessions/m-ring/load$", _PROCESSES)
    authed_page.goto(f"{base_url}/", wait_until="domcontentloaded")

    row = authed_page.locator('#sessionsList li[data-session-id="m-ring"]')
    share = row.locator("button.lane-share")
    expect(share).to_have_text("30%")
    expect(share).to_have_attribute("title", "30% of machine · 4.8 of 16 cores · 3.2 GB RAM")
    expect(share).to_have_attribute("aria-label", re.compile("Show processes"))
    expect(row.locator('.action-row-status[data-status="running"]')).to_have_count(1)
    blind = authed_page.locator('#sessionsList li[data-session-id="m-blind"]')
    expect(blind.locator(".lane-share")).to_have_text("\u2013")
    expect(blind.locator(".lane-share")).to_have_attribute("aria-label", "CPU unknown")

    for width in (1280, 390):
        authed_page.set_viewport_size({"width": width, "height": 844})
        marks = stable_eval(authed_page.locator("#sessionsList"), _MARK_GEOMETRY)
        # The stopped chief's Start is a row's mark too.
        assert len(marks) == len(sessions) + 1, marks
        assert len({mark["x"] for mark in marks}) == 1, (width, marks)
        assert all(abs(mark["y"]) <= 1 for mark in marks), (width, marks)
        # 8px is --space-sm.
        assert all(mark["gap"] >= 8 and mark["kebab"] >= 0 for mark in marks), (width, marks)
        assert len({mark["share"] for mark in marks if mark["share"]}) == 1, (width, marks)

    share.click()
    sheet = authed_page.locator("#laneSheet")
    expect(sheet.locator("#laneRows li")).to_contain_text("python.exe · pytest")
    expect(sheet.locator("#laneRows li")).to_contain_text("CPU 22% · 900 MB RAM")
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden()
    authed_page.locator("#laneClose").click()

    _check_header_share(authed_page, row, json_route)
    _check_cpu_fold(authed_page, load)


def _check_header_share(authed_page: Page, row, json_route) -> None:
    """The open session's header shows the row's figure, on a desktop and a
    phone, in both views; a tap opens the processes over the session."""
    context = {"percent": 22, "stale": False, "reason": None, "load": _LOAD}
    json_route(r".*/api/claude-code/sessions/m-ring/context$", context)
    stub_session_mirror(authed_page)
    open_session_row(authed_page, row)
    header = authed_page.locator("#laneHeaderShare .lane-share")
    for width in (1280, 390):
        authed_page.set_viewport_size({"width": width, "height": 844})
        for mode in ("chat", "terminal"):
            authed_page.locator(f"#sessionMode{mode.title()}").click()
            expect(header).to_have_text("30%")
            expect(authed_page.locator("#contextRing")).to_be_visible()
            # The bar's controls never run into each other to make room for it.
            back, ring, figure, title = (authed_page.locator(s).bounding_box() for s in (
                "#terminalBack", "#contextRing", "#laneHeaderShare", "#terminalTitle"))
            if width == 390:
                assert figure["y"] + figure["height"] <= back["y"] + 1, (figure, back)
                assert figure["y"] >= title["y"] - 1, (figure, title)
            else:
                assert ring["x"] + ring["width"] <= figure["x"] + 1, (ring, figure)
    header.click()
    sheet = authed_page.locator("#laneSheet")
    expect(sheet.locator("#laneRows li")).to_contain_text("python.exe · pytest")
    expect(authed_page.locator("#laneOpen")).to_have_text("Done")
    authed_page.locator("#laneOpen").click()
    expect(sheet).to_be_hidden()
    expect(authed_page.locator("#terminalOverlay")).to_be_visible()

    # A reading that goes away is a dash, never a 0% or a kept figure.
    del context["load"]
    authed_page.locator("#sessionModeChat").click()
    expect(header).to_have_text("\u2013")
    expect(header).to_have_attribute("aria-label", "CPU unknown")
    # The dash sits on the middle of its box, as a button's figure does.
    off = header.evaluate("""el => { const r = document.createRange(); r.selectNodeContents(el);
      const text = r.getBoundingClientRect(), box = el.getBoundingClientRect();
      return text.top + text.height / 2 - (box.top + box.height / 2); }""")
    assert abs(off) <= 1, off
    authed_page.locator("#terminalBack").click()
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden()


def _check_cpu_fold(authed_page: Page, body: dict) -> None:
    """Folded by default with the total on show; open, the owners, in both themes
    at phone width; unknown is never 0%."""
    fold = authed_page.locator(".sessions-card #cpuFold")
    rows = fold.locator("li.cpu-owner")
    expect(fold.locator("#cpuFoldLine")).to_have_text("56% of this PC")
    header = authed_page.locator("#paneClaude > .home-head .cpu-reading")
    expect(header).to_have_text("56%")
    expect(rows.first).to_be_hidden()
    assert fold.evaluate("el => el.previousElementSibling.id === 'sessionsEmpty'")

    fold.locator("summary").click()
    expect(rows).to_have_text(["Lanes22%", "Jobs<1%", "Apps21%", "Other13%", "Idle44%"])
    bar = fold.locator("#cpuBar")
    for theme in ("light", "dark"):
        authed_page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        expect(bar).to_be_visible()
        widths = bar.evaluate("el => Array.from(el.children, c => c.getBoundingClientRect().width"
                              " / el.getBoundingClientRect().width * 100)")
        assert widths == pytest.approx([22.0, 0.4, 21.0, 12.6], abs=0.5), (theme, widths)
        # Every part is painted and none is the bare (idle) track.
        fills = bar.evaluate("el => [el, ...el.children].map(c => getComputedStyle(c).backgroundColor)")
        assert len(set(fills)) == len(fills), (theme, fills)
        assert authed_page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    surface(authed_page, "code.sessions-cpu")

    body["cpu"] = {"state": "unknown", "percent": None, "owners": None}
    authed_page.reload(wait_until="domcontentloaded")
    expect(fold.locator("#cpuFoldLine")).to_have_text("unknown")
    expect(header).to_have_text("\u2013")
    expect(rows).to_have_count(0)
    expect(bar).to_be_hidden()
