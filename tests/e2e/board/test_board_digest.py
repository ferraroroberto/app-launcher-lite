"""The Board's morning digest card: its counts and their lists, Answer, an unread source, being read, and counted as shown.

Hermetic: /api/board is a made-up payload with a ``digest`` section, and the
read stamp and the answer sheet's send are captured.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._surface import surface
from tests.e2e.board._chief_support import (
    _QUESTIONS,
    _board_payload,
    _capture_chief_input,
    _mock_board,
    _plan_with,
    _route_plan_from,
)
from tests.e2e.board._support import _open_board, _route_board_from
from tests.e2e.fixtures.usage_events import capture_taps
from tests.e2e.fixtures.waits import wait_until

pytestmark = pytest.mark.smoke

_RED_PIPELINE = {
    "kind": "ci", "repo": "demo-repo", "state": "failed", "branch": "main", "pipeline_id": 7,
    "pipeline_url": "https://gitlab.com/octo/demo-repo/-/pipelines/7", "age_seconds": 3600, "error": None,
}


def _entry(number: int) -> dict:
    return {"ts": "2026-11-14T01:00:00Z", "ref": f"demo-repo#{number}", "text": f"made-up change {number}",
            "ref_url": f"https://gitlab.com/octo/demo-repo/-/issues/{number}"}


def _payload(morning: str) -> dict:
    payload = _board_payload(with_chief=True)
    payload["columns"]["other"] = [dict(_RED_PIPELINE)]
    payload["digest"] = {
        "show": True, "morning": morning,
        "journal": {"state": "ok", "reason": "", "merged": [_entry(12), _entry(13)], "failed": []},
        "jobs": {"reason": "", "failed": [
            {"job_id": "demo-job", "name": "made-up backup", "ts": "2026-11-13T23:10:00"},
        ]},
    }
    return payload


def _serve_reads(page: Page) -> list:
    reads: list = []

    def _read(route):
        reads.append(route.request.method)
        route.fulfill(json={"read_at": "2026-11-14T08:00:00Z"})

    page.route(re.compile(r".*/api/board/digest/read$"), _read)
    return reads


def test_digest_counts_open_their_lists_and_a_read_card_stays_gone(
    authed_page: Page, base_url: str, tmp_path
) -> None:
    page = authed_page
    current = {"body": _payload("2026-11-14")}
    _mock_board(page, current["body"])
    _route_board_from(page, current)
    _route_plan_from(page, {"plan": _plan_with(tmp_path, _QUESTIONS)})
    _capture_chief_input(page)
    reads = _serve_reads(page)
    sent = capture_taps(page)
    _open_board(page, base_url)

    card = page.locator("#boardDigest")
    counts = card.locator(".board-digest-count:visible")
    # A known zero (failed) is left out; the sessions count is Bot's turn's.
    sessions = page.locator("#boardColClaude .board-count")
    expect(sessions).not_to_have_text("0")
    running = int(sessions.inner_text())
    expect(counts).to_have_text([
        "2 merged", "1 job failed", "1 pipeline red (demo-repo)",
        f"{running} session{'' if running == 1 else 's'} running",
    ])
    expect(card.locator(".board-digest-head")).to_have_text("For you (3)")
    expect(card.locator(".board-digest-line").first).to_have_text("fleet-config: Approve the plans")
    surface(page, "board.digest")

    counts.first.click()
    merged = page.locator('#boardColDone [data-kind="merged"]')
    expect(merged).to_be_visible()
    expect(merged.locator(".board-digest-entry")).to_have_count(2)
    expect(page.locator('#boardColDone [data-kind="jobs"] .board-digest-entry')).to_have_count(1)

    # An unread source says so, with why, never zero.
    current["body"] = _payload("2026-11-14")
    current["body"]["github"] = {"fetched_at": None, "error": None}
    page.locator("#tabBoard").click()
    expect(counts.nth(2)).to_have_text("pipelines ?")
    expect(card.locator(".board-digest-unknown")).to_have_text("pipelines: GitLab not fetched yet")

    # A submitted answer reads the card; a poll still offering it keeps it hidden.
    card.get_by_role("button", name="Answer 3").click()
    dialog = page.locator("#chiefAnswersDialog")
    expect(dialog.locator(".chief-answer")).to_have_count(3)
    dialog.locator("#chiefAnswersDone").click()
    expect(card).to_be_hidden()
    dialog.locator("#chiefAnswersClose").click()
    page.locator("#tabBoard").click()
    expect(card).to_be_hidden()
    expect(merged).to_have_count(0)
    # The card hides before the stamp is sent, so a hidden card is no proof of it.
    wait_until(page, lambda: len(reads) >= 1, "the answered card's read stamp")
    assert reads == ["POST"], reads

    # The next morning's card is offered again, and Dismiss reads it.
    current["body"] = _payload("2026-11-15")
    page.locator("#tabBoard").click()
    expect(card).to_be_visible()
    # Shown is counted once a morning, through every repaint and a reload.
    assert sent("board.digest-shown") == ["board.digest-shown"] * 2
    page.reload(wait_until="domcontentloaded")
    expect(card).to_be_visible()
    assert sent("board.digest-shown") == ["board.digest-shown"] * 2
    card.get_by_role("button", name="Dismiss").click()
    expect(card).to_be_hidden()
    wait_until(page, lambda: len(reads) >= 2, "the dismissed card's read stamp")
    assert reads == ["POST", "POST"], reads
