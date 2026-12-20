"""#1349 — a session's ⋮ → Changed files.

Every file the session's edits touched, folded from its transcript (never
git), in the Show changes panel (#977) so the two viewers match. Pinned
against stubbed routes (every path and line synthetic):

* the item sits in the session view's own ⋮ menu for every agent with a
  transcript reader (#1356) — a Codex session's opens the same panel, its
  unnumbered diffs show no gutter and say so, and a deleted file is a step;
* the panel opens *over* the session view, says what it read, lists each
  file with its A / M / D badge and +/− counts, and opens a file into its
  own edits in order (numbered diffs, the Chat step renderer);
* the rows meet the 44px floor and nothing scrolls sideways at 390px;
* a long list (past 12) gets a search field over name and folder, with the
  match count and a no-match way back (#2424); a short one has none;
* the bar's one ⋮ holds Re-read and a type filter (all, new, modified, deleted) that
  narrows the list with the search field, the summary counting the matches;
* a long transcript read in part offers Load older: each tap merges the next older
  chunk (a file in two chunks is one row, counts summed) until the start (#2425);
* a file only git status shows the session changed (a shell wrote it) is added to
  the list, marked, and opens git's diff instead of edit steps;
* no edits, and a session whose transcript can't be read, each get their
  own sentence — never a blank panel.

Geometry goes through ``stable_read`` (#680): the session view re-renders on its own poll.
"""
from __future__ import annotations

import json as _json
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.fixtures.ui import open_row_menu
from tests.e2e.fixtures.waits import (
    OVERLAY_OPEN_MS,
    flush_requests,
    stable_read,
    wait_until,
)
from tests.e2e.session.test_session_mode_toggle import (
    _mock_git_status,
    _mock_sessions_list,
    _row,
    _session_row,
)

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

_SID = "sid-changed-files-1349"
_TRANSCRIPT = {
    "available": True, "source": "native", "reason": None, "session_id": _SID,
    "next_cursor": None, "tool_errors": "reported",
    "entries": [
        {"kind": "user", "timestamp": "2026-09-30T10:00:00Z", "text": "tidy up",
         "truncated": False, "sidechain": False},
        {"kind": "assistant", "timestamp": "2026-09-30T10:00:05Z", "text": "Done.",
         "truncated": False, "sidechain": False},
    ],
}
_FILES = {
    "available": True, "reason": None, "session_id": _SID, "source": "transcript",
    "partial": False, "project_exists": True,
    "counts": {"additions": 9, "deletions": 3},
    "files": [
        {"path": "docs/notes.md", "key": "E:/stub/proj/docs/notes.md", "status": "A",
         "additions": 5, "deletions": 0, "steps": 2},
        {"path": "src/pkg/" + "very_long_module_name_" * 4 + ".py",
         "key": "E:/stub/proj/src/pkg/long.py", "status": "M", "additions": 4, "deletions": 2, "steps": 1},
        {"path": "old.txt", "key": "E:/stub/proj/old.txt", "status": "D",
         "additions": 0, "deletions": 1, "steps": 1},
    ],
}
_STEPS = {
    "available": True, "reason": None, "session_id": _SID, "truncated": False, "partial": False,
    "steps": [
        {"timestamp": "2026-09-30T10:01:00Z", "created": True,
         "diff": {"hunks": [{"old_start": 0, "new_start": 1, "lines": ["+# Notes", "+one", "+two"]}],
                  "numbered": True, "truncated": False}},
        {"timestamp": "2026-09-30T10:04:00Z", "created": False,
         "diff": {"hunks": [{"old_start": 3, "new_start": 3, "lines": [" two", "+three", "+four"]}],
                  "numbered": True, "truncated": False}},
    ],
}


def _mock(page: Page, *, agent: str = "copilot", files: dict = _FILES, steps: dict = _STEPS) -> list:
    _mock_git_status(page)
    _mock_sessions_list(page, [_session_row(_SID, kind="remote", agent=agent, title="Changes demo")])
    page.route(
        re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/transcript(\?.*)?$"),
        lambda route: route.fulfill(status=200, content_type="application/json",
                                    body=_json.dumps(_TRANSCRIPT)),
    )
    page.route(
        re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files$"),
        lambda route: route.fulfill(status=200, content_type="application/json",
                                    body=_json.dumps(files)),
    )
    diffs: list = []

    def _diff(route):
        diffs.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(steps))

    page.route(
        re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files/diff\?.*"),
        _diff,
    )
    return diffs


def _open_session(page: Page, base_url: str) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(base_url, wait_until="domcontentloaded")
    _row(page, _SID).locator(".session-open").click()
    expect(page.locator("#terminalOverlay")).to_be_visible(timeout=OVERLAY_OPEN_MS)


def _menu(page: Page):
    page.locator("#terminalMenu").click()
    menu = page.locator(".terminal-menu")
    expect(menu).to_be_visible()
    return menu


_FIT = """
(() => {
  const overlay = document.getElementById('changesOverlay');
  const rows = [...overlay.querySelectorAll('.chg-file > summary')];
  if (!rows.length || !rows[0].getBoundingClientRect().height) return null;
  const de = document.documentElement;
  const body = document.getElementById('changesBody');
  const r = overlay.getBoundingClientRect();
  const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return {minRow: Math.min(...rows.map(x => x.getBoundingClientRect().height)),
          body: body.scrollWidth - body.clientWidth, doc: de.scrollWidth - de.clientWidth,
          onTop: overlay.contains(top)};
})()
"""


def test_changed_files_lists_the_sessions_edits_and_opens_one(
    authed_page: Page, base_url: str
) -> None:
    diffs = _mock(authed_page)
    _open_session(authed_page, base_url)
    _menu(authed_page).get_by_role("menuitem", name="Changed files").click()

    overlay = authed_page.locator("#changesOverlay")
    expect(overlay).to_be_visible()
    expect(authed_page.locator("#changesTitle")).to_have_text("Changed files · Changes demo")
    summary = authed_page.locator("#changesList .chg-summary")
    expect(summary).to_contain_text("3 files")
    expect(summary).to_contain_text("+9")
    expect(summary).to_contain_text("from this session’s transcript")
    rows = authed_page.locator("#changesList .chg-file")
    expect(rows).to_have_count(3)
    expect(rows.locator(".chg-badge")).to_have_text(["A", "M", "D"])
    expect(rows.nth(2).locator(".chg-badge")).to_have_attribute("title", "deleted")
    expect(rows.first.locator(".chg-add")).to_have_text("+5")
    # One flat list: no Changes / Untracked groups for a session.
    expect(authed_page.locator("#changesList .chg-group-title")).to_have_count(0)
    expect(authed_page.locator("#changesList .chg-filter")).to_have_count(0)   # a short list needs no search
    assert diffs == []
    _assert_type_filter_narrows_by_status(authed_page)

    fit = stable_read(lambda: authed_page.evaluate(_FIT))
    assert fit["onTop"], f"the panel is not above the session view: {fit}"
    assert fit["minRow"] >= 44, f"a file row is under the 44px floor: {fit}"
    assert fit["body"] <= 0 and fit["doc"] <= 0, f"sideways scroll at 390px: {fit}"

    first = rows.first
    first.locator("summary").click()
    steps = first.locator(".chg-step")
    expect(steps).to_have_count(2)
    expect(steps.nth(0)).to_contain_text("Created")
    expect(steps.nth(1)).to_contain_text("Edit 2 of 2")
    diffs_shown = first.locator(".tr-diff")
    expect(diffs_shown).to_have_count(2)
    expect(diffs_shown.nth(1).locator(".d-add .d-ln").first).to_have_text("4")
    expect(diffs_shown.nth(0).locator(".d-add").first).not_to_have_css("background-color", "rgba(0, 0, 0, 0)")
    assert len(diffs) == 1 and "path=E%3A%2Fstub%2Fproj%2Fdocs%2Fnotes.md" in diffs[0], diffs

    _assert_long_list_filters_by_name_and_folder(authed_page)
    _assert_empty_and_unreadable_say_so(authed_page)
    _assert_git_only_file_is_marked_and_opens_its_git_diff(authed_page)
    _assert_partial_read_loads_older_in_chunks(authed_page, diffs)
    _assert_a_slow_read_from_a_closed_panel_is_dropped(authed_page)

    # Closing lands back on the session view it came from.
    authed_page.locator("#changesClose").click()
    expect(overlay).to_be_hidden()
    expect(authed_page.locator("#terminalOverlay")).to_be_visible()
    _assert_show_repo_diff_says_it_is_repo_wide(authed_page)


def _bar_menu(page: Page):
    page.locator("#changesMore").click()
    surface(page, "code.changes-bar-menu")
    return open_row_menu(page)


def _reread(page: Page) -> None:
    _bar_menu(page).locator("[data-item=chg-reread]").click()


def _choose_type(page: Page, key: str) -> None:
    _bar_menu(page).locator(f"[data-item=chg-type-{key}]").click()


def _assert_type_filter_narrows_by_status(page: Page) -> None:
    """The bar menu replaces the refresh icon: Re-read and a single-choice type sit in it.
    New is A (or U), deleted is D, the rest is modified; the summary counts the matches."""
    expect(page.locator("#changesMore")).to_have_attribute("aria-label", "More actions")
    expect(page.locator("#changesRefresh")).to_have_count(0)
    menu = _bar_menu(page)
    expect(menu.locator("[data-item=chg-reread]")).to_have_text("Re-read the transcript")
    expect(menu.locator("[data-item^=chg-type-]")).to_have_text(
        ["All files", "New only", "Modified only", "Deleted only"])
    expect(menu.locator("[data-item=chg-type-all]")).to_have_attribute("aria-label", "All files, selected")
    expect(menu.locator("[data-item=chg-discard-all]")).to_have_count(0)   # a session discards nothing
    page.keyboard.press("Escape")
    expect(open_row_menu(page)).to_have_count(0)

    rows = page.locator("#changesList .chg-file:visible")
    summary = page.locator("#changesList .chg-summary")
    for key, badge, text in (("new", "A", "1 of 3 files"), ("modified", "M", "1 of 3 files"),
                             ("deleted", "D", "1 of 3 files")):
        _choose_type(page, key)
        expect(rows).to_have_count(1)
        expect(rows.locator(".chg-badge")).to_have_text(badge)
        expect(summary).to_contain_text(text)
        expect(_bar_menu(page).locator(f"[data-item=chg-type-{key}]")).to_have_attribute(
            "aria-label", re.compile(", selected$"))
        page.keyboard.press("Escape")
        expect(open_row_menu(page)).to_have_count(0)
    _choose_type(page, "all")
    expect(rows).to_have_count(3)
    expect(summary).to_have_text(re.compile(r"^3 files · "))

    _choose_type(page, "deleted")                         # Re-read keeps the type
    _reread(page)
    expect(rows).to_have_count(1)
    expect(rows.locator(".chg-badge")).to_have_text("D")
    _choose_type(page, "all")
    expect(rows).to_have_count(3)


def _serve_files(page: Page, body: dict) -> None:
    pattern = re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files$")
    page.unroute(pattern)
    page.route(pattern, lambda route: route.fulfill(
        status=200, content_type="application/json", body=_json.dumps(body)))


def _assert_a_slow_read_from_a_closed_panel_is_dropped(page: Page) -> None:
    """The first open's list read, still on the wire when the panel is closed
    and opened again, must not draw into the second open.

    A fresh open starts its sequence at 1, so a guard that compares only the
    number accepts the late answer. The read is held in the stub, so the
    order is fixed."""
    held: list = []

    def answer(route) -> None:
        if not held:
            held.append(route)
            return
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(
            {**_FILES, "files": [], "counts": {"additions": 0, "deletions": 0}}))

    pattern = re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files$")
    # Start from a closed panel: a Refresh would raise the first open's sequence
    # past 1 and hide the collision.
    page.locator("#changesClose").click()
    expect(page.locator("#changesOverlay")).to_be_hidden()
    page.unroute(pattern)
    page.route(pattern, answer)
    _menu(page).get_by_role("menuitem", name="Changed files").click()
    wait_until(page, lambda: held, "the first read of the list")
    page.locator("#changesClose").click()
    expect(page.locator("#changesOverlay")).to_be_hidden()
    _menu(page).get_by_role("menuitem", name="Changed files").click()
    expect(page.locator("#changesState")).to_have_text("No files changed in this session")
    # The wrong draw can be undone by the next read, so watch for the rows
    # arriving rather than for them being there afterwards.
    page.evaluate("""() => {
        window.__lateDraw = false;
        new MutationObserver((records) => {
            for (const r of records) for (const n of r.addedNodes) {
                if (n.nodeType === 1 && (n.matches('.chg-file') || n.querySelector('.chg-file'))) window.__lateDraw = true;
            }
        }).observe(document.getElementById('changesList'), {childList: true, subtree: true});
    }""")
    held[0].fulfill(status=200, content_type="application/json", body=_json.dumps(_FILES))
    flush_requests(page)
    assert not page.evaluate("window.__lateDraw"), "the closed panel's list was drawn into the new one"
    expect(page.locator("#changesList .chg-file")).to_have_count(0)


def _assert_empty_and_unreadable_say_so(page: Page) -> None:
    """No edits, and a transcript that can't be read, each get their own
    sentence after Refresh re-reads — never a blank panel."""
    _serve_files(page, {**_FILES, "files": [], "counts": {"additions": 0, "deletions": 0}})
    _reread(page)
    state = page.locator("#changesState")
    expect(state).to_have_text("No files changed in this session")
    expect(page.locator("#changesList .chg-file")).to_have_count(0)

    _serve_files(page, {"available": False, "reason": "no_transcript", "session_id": _SID,
                        "entries": [], "next_cursor": None, "source": None})
    _reread(page)
    expect(state).to_have_text("No transcript for this session")


def _assert_git_only_file_is_marked_and_opens_its_git_diff(page: Page) -> None:
    """A file a shell command wrote has no edit step: the list adds it from git
    status, the row says so, the summary names both sources, and opening it
    shows git's diff instead of edit steps."""
    _serve_files(page, {
        **_FILES, "git": {"state": "ok", "added": 1}, "counts": {"additions": 12, "deletions": 3},
        "files": [*_FILES["files"], {
            "path": "from-shell.txt", "key": "E:/stub/proj/from-shell.txt", "status": "U",
            "additions": 3, "deletions": 0, "steps": 0, "source": "git", "staged": False,
        }],
    })
    asked: list = []

    def _git_diff(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=_json.dumps({
            "available": True, "reason": None, "session_id": _SID, "steps": [], "partial": False,
            "truncated": False, "binary": False,
            "git_diff": "--- /dev/null\n+++ b/from-shell.txt\n@@ -0,0 +1,3 @@\n+made\n+by\n+a shell\n",
        }))

    diff_url = re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files/diff\?.*")
    page.route(diff_url, _git_diff)
    _reread(page)

    summary = page.locator("#changesList .chg-summary")
    expect(summary).to_contain_text("4 files")
    expect(summary).to_contain_text("from this session’s transcript and git status")
    rows = page.locator("#changesList .chg-file")
    row = rows.filter(has_text="from-shell.txt")
    expect(row.locator(".chg-dir")).to_contain_text("from git status")
    expect(rows.filter(has_text="notes.md").locator(".chg-dir")).not_to_contain_text("from git status")

    row.locator("summary").click()
    expect(row.locator(".chg-diff .d-add").first).to_be_visible()
    expect(row.locator(".chg-body")).to_contain_text("Read from git status")
    assert len(asked) == 1 and "from-shell.txt" in asked[0], asked
    page.unroute(diff_url, _git_diff)


def _many_files(n: int = 14) -> dict:
    """`n` synthetic files: two named `*_alpha.py` under `src/`, the rest `docs/note_<i>.md`."""
    names = ["src/one_alpha.py", "src/two_alpha.py"] + [f"docs/note_{i}.md" for i in range(n - 2)]
    return {
        **_FILES,
        "counts": {"additions": n * 2, "deletions": n},
        "files": [
            {"path": p, "key": "E:/stub/proj/" + p, "status": "M", "additions": 2, "deletions": 1, "steps": 1}
            for p in names
        ],
    }


def _assert_long_list_filters_by_name_and_folder(page: Page) -> None:
    """A long list gets a search field: name or folder narrows it, the summary counts the
    matches, no match says so with a way back, and Refresh keeps the text."""
    _serve_files(page, _many_files())
    _reread(page)

    rows = page.locator("#changesList .chg-file:visible")
    expect(rows).to_have_count(14)
    field = page.locator("#changesList .chg-filter input")
    expect(field).to_have_attribute("placeholder", "Filter 14 files…")
    summary = page.locator("#changesList .chg-summary")
    expect(summary).to_contain_text("14 files")

    field.fill("ALPHA")                                   # case-insensitive, on the name
    expect(rows).to_have_count(2)
    expect(summary).to_contain_text("2 of 14 files")
    expect(summary).to_contain_text("+4")

    field.fill("docs/")                                   # on the folder
    expect(rows).to_have_count(12)
    expect(summary).to_contain_text("12 of 14 files")

    field.fill("zzz-nothing")
    expect(rows).to_have_count(0)
    none = page.locator("#changesList .empty-state")
    expect(none).to_contain_text("No files match")
    none.get_by_role("button", name="Clear filter").click()
    expect(rows).to_have_count(14)
    expect(none).to_be_hidden()
    expect(field).to_have_value("")
    expect(summary).to_have_text(re.compile(r"^14 files · "))

    fit = stable_read(lambda: page.evaluate(_FIT))
    assert fit["body"] <= 0 and fit["doc"] <= 0, f"sideways scroll at 390px: {fit}"
    box = stable_read(lambda: field.locator("xpath=..").bounding_box())
    assert box and box["height"] >= 44, f"the filter field is under the 44px floor: {box}"

    field.fill("alpha")                                   # Refresh re-reads and keeps the text
    _reread(page)
    expect(page.locator("#changesList .chg-filter input")).to_have_value("alpha")
    expect(rows).to_have_count(2)

    _choose_type(page, "modified")                        # the type and the text narrow together
    expect(rows).to_have_count(2)
    _choose_type(page, "new")
    expect(rows).to_have_count(0)
    expect(page.locator("#changesList .empty-state")).to_contain_text("No files match")
    page.locator("#changesList .empty-state").get_by_role("button", name="Clear filter").click()
    expect(rows).to_have_count(14)
    expect(field).to_have_value("")
    expect(summary).to_have_text(re.compile(r"^14 files · "))


def test_changed_files_opens_for_a_codex_session_with_unnumbered_diffs(
    authed_page: Page, base_url: str
) -> None:
    steps = {
        **_STEPS,
        "steps": [
            {"timestamp": "2026-09-30T10:01:00Z", "created": False,
             "diff": {"hunks": [{"old_start": None, "new_start": None, "lines": [" ctx", "-old", "+new"]}],
                      "numbered": False, "truncated": False}},
            {"timestamp": "2026-09-30T10:04:00Z", "created": False, "deleted": True,
             "diff": {"hunks": [], "numbered": False, "truncated": False}},
        ],
    }
    diffs = _mock(authed_page, agent="copilot", steps=steps)
    _open_session(authed_page, base_url)
    _menu(authed_page).get_by_role("menuitem", name="Changed files").click()
    expect(authed_page.locator("#changesList .chg-file")).to_have_count(3)

    first = authed_page.locator("#changesList .chg-file").first
    first.locator("summary").click()
    labels = first.locator(".chg-step")
    expect(labels).to_have_count(2)
    expect(labels.nth(0)).to_contain_text("Edit 1 of 2")
    expect(labels.nth(1)).to_contain_text("Deleted")
    expect(first.locator(".tr-diff")).to_have_count(1)          # a delete draws no diff
    expect(first.locator(".tr-diff .d-add")).to_have_count(1)
    expect(first.locator(".tr-diff .d-ln")).to_have_count(0)    # unnumbered: no gutter
    expect(first).to_contain_text("This agent’s diffs carry no line numbers")
    assert len(diffs) == 1, diffs


def _assert_partial_read_loads_older_in_chunks(page: Page, diffs: list) -> None:
    """A long transcript says only part of it was read; Load older adds the next
    older chunk per tap (a file in two chunks stays one row, counts summed) and
    goes away at the start. An older-only file's diff reads as far back as the list."""
    seen_diffs = len(diffs)
    chunks = {
        None: {**_FILES, "partial": True, "next_cursor": 5000},
        "5000": {
            **_FILES, "partial": True, "next_cursor": 1200, "counts": {"additions": 5, "deletions": 1},
            "files": [
                {"path": "docs/notes.md", "key": "E:/stub/proj/docs/notes.md", "status": "A",
                 "additions": 2, "deletions": 0, "steps": 1},
                {"path": "lib/early.py", "key": "E:/stub/proj/lib/early.py", "status": "A",
                 "additions": 3, "deletions": 1, "steps": 1},
            ],
        },
        "1200": {
            **_FILES, "partial": False, "next_cursor": None, "counts": {"additions": 1, "deletions": 0},
            "files": [{"path": "zeta.py", "key": "E:/stub/proj/zeta.py", "status": "A",
                       "additions": 1, "deletions": 0, "steps": 1}],
        },
    }
    asked: list = []

    def _chunk(route):
        match = re.search(r"before=(\d+)", route.request.url)
        asked.append(match.group(1) if match else None)
        route.fulfill(status=200, content_type="application/json",
                      body=_json.dumps(chunks[match.group(1) if match else None]))

    page.route(
        re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/changed-files(\?.*)?$"), _chunk)
    _reread(page)

    rows = page.locator("#changesList .chg-file")
    older = page.locator("#changesList .chg-older")
    summary = page.locator("#changesList .chg-summary")
    expect(rows).to_have_count(3)
    expect(page.locator("#changesList .chg-partial")).to_contain_text("only part of it was read")
    expect(older).to_have_text("Load older")
    box = stable_read(lambda: older.bounding_box())
    assert box and box["height"] >= 44, f"Load older is under the 44px floor: {box}"

    older.click()
    expect(rows).to_have_count(4)
    expect(summary).to_contain_text("4 files")
    expect(summary).to_contain_text("+14")
    expect(rows.filter(has_text="notes.md").locator(".chg-add")).to_have_text("+7")   # one row, 5 + 2
    expect(older).to_have_text("Load older")

    older.click()
    expect(rows).to_have_count(5)
    expect(summary).to_contain_text("+15")
    expect(page.locator("#changesList .chg-partial")).to_have_count(0)
    assert asked == [None, "5000", "1200"], asked

    rows.filter(has_text="zeta.py").locator("summary").click()
    expect(page.locator("#changesList .chg-step").first).to_be_visible()
    assert len(diffs) == seen_diffs + 1 and "since=0" in diffs[-1], diffs
    fit = stable_read(lambda: page.evaluate(_FIT))
    assert fit["body"] <= 0 and fit["doc"] <= 0, f"sideways scroll at 390px: {fit}"



def _assert_show_repo_diff_says_it_is_repo_wide(authed_page: Page) -> None:
    """The session ⋮ keeps Changed files and gains Show repo diff. A shell
    removal reads with its command, an unreadable command leaves a footer that
    opens the repo diff, and that panel names itself the whole checkout with
    no discard."""
    files = {**_FILES, "unsure": True, "counts": {"additions": 0, "deletions": 0}, "files": [
        {"path": "gone.txt", "key": "E:/stub/proj/gone.txt", "status": "D",
         "additions": 0, "deletions": 0, "steps": 1, "via": "rm"}]}
    _serve_files(authed_page, files)
    repo = {"id": _SID, "name": "proj", "dir": "E:/stub/proj", "branch": "main",
            "counts": {"files": 1, "additions": 1, "deletions": 0},
            "files": [{"path": "other.py", "status": "M", "staged": False, "old_path": None,
                       "additions": 1, "deletions": 0, "binary": False}]}
    authed_page.route(
        re.compile(r".*/api/claude-code/sessions/" + re.escape(_SID) + r"/repo-changes$"),
        lambda route: route.fulfill(status=200, content_type="application/json", body=_json.dumps(repo)),
    )
    menu = _menu(authed_page)
    expect(menu.get_by_role("menuitem", name="Changed files")).to_have_count(1)
    expect(menu.get_by_role("menuitem", name="Show repo diff")).to_have_count(1)
    menu.get_by_role("menuitem", name="Changed files").click()
    row = authed_page.locator("#changesList .chg-file")
    expect(row.locator(".chg-dir")).to_contain_text("via rm")
    footer = authed_page.locator("#changesList .chg-unsure")
    expect(footer).to_contain_text("may have removed or moved files")
    footer.get_by_role("button", name="Show repo diff").click()
    expect(authed_page.locator("#changesTitle")).to_contain_text("Repo diff · Changes demo")
    expect(authed_page.locator("#changesList .chg-note")).to_contain_text("includes work from outside this session")
    expect(authed_page.locator("#changesList .chg-file .chg-base")).to_have_text("other.py")
    authed_page.locator("#changesClose").click()
    _menu(authed_page).get_by_role("menuitem", name="Show repo diff").click()
    expect(authed_page.locator("#changesTitle")).to_contain_text("Repo diff · Changes demo")
