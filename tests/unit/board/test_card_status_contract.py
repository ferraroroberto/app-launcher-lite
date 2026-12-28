"""``glance.js``'s status tables match the declared card-status set.

The UI falls back to the ``unknown`` label for a status it has no entry for,
so a server-side status missing from ``STATUS_META`` would render blank with
no error anywhere. The chief's "standing by" set is the ``chief_resting``
property, written again in JS.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.board.cards import card_status
from src.board.live import sessions as board_sessions
from tests.unit.board._support import NOW

_GLANCE = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static" / "widgets" / "glance.js"


def _glance() -> str:
    return _GLANCE.read_text(encoding="utf-8")


def test_status_meta_keys_are_the_declared_card_statuses():
    block = re.search(r"const STATUS_META = \{(.*?)\n\};", _glance(), re.S)
    assert block, "STATUS_META not found in glance.js"
    keys = re.findall(r"^\s*'?([a-z-]+)'?\s*:\s*\{", block.group(1), re.M)
    assert sorted(keys) == sorted(card_status.CARD_STATUSES)


def test_chief_standing_by_is_the_chief_resting_property():
    found = re.search(r"const CHIEF_STANDING_BY_STATUSES = new Set\(\[(.*?)\]\)", _glance())
    assert found, "CHIEF_STANDING_BY_STATUSES not found in glance.js"
    members = set(re.findall(r"'([a-z-]+)'", found.group(1)))
    assert members == card_status.CHIEF_RESTING


def test_the_code_tabs_spinner_statuses_are_team_os_working_set():
    from src.team_os import live_state

    found = re.search(r"const IN_TURN_STATUSES = new Set\(\[(.*?)\]\)", _glance())
    assert found, "IN_TURN_STATUSES not found in glance.js"
    assert set(re.findall(r"'([a-z-]+)'", found.group(1))) == set(live_state._WORKING)


def test_a_raw_idle_stamp_is_resting_for_the_chief_and_idle_for_the_doorbell():
    """A raw ``idle`` stamp passes through the derivation as the ``idle`` card
    value; both chief groupings must hold it, or the chief reads as busy."""
    from app.webapp import chief_doorbell

    assert card_status.IDLE in card_status.HOOK_STAMPS
    assert card_status.IDLE in card_status.CHIEF_RESTING
    assert card_status.IDLE in card_status.DOORBELL_IDLE
    assert chief_doorbell.Observation(pending=1, status=card_status.IDLE).idle is True


def test_declared_groupings_are_the_ones_consumers_routed_by():
    assert card_status.NEEDS_HUMAN == {"stalled", "awaiting-decision", "awaiting-input", "turn-failed"}
    assert card_status.CHIEF_RESTING == {
        "idle", "idle-finished", "awaiting-input", "awaiting-decision",
    }
    assert card_status.DOORBELL_IDLE == {
        "idle", "idle-finished", "awaiting-input", "waiting-on-task", "stalled", "turn-failed",
    }
    assert card_status.HOOK_STAMPS == {"working", "needs-you", "idle"}
    assert card_status.NEEDS_YOU_STAMP not in card_status.CARD_STATUSES
    assert {s.lane for s in card_status.CARD_STATUSES.values()} == {
        card_status.LANE_YOUR_TURN, card_status.LANE_CLAUDE_TURN,
    }


def test_enum_is_the_declared_card_status_set():
    assert {member.value for member in card_status.CardValue} == set(card_status.CARD_STATUSES)


@pytest.mark.parametrize("raw", ["bogus", "needs_you", "Working", "", None, 7])
def test_card_derivation_refuses_a_stamp_the_hook_writer_never_emits(raw):
    """A raw stamp outside the hook vocabulary renders ``unknown``, never a guessed card value.

    state-machine-proof: board-card-status
    """
    row = {"status": raw, "project": "proof", "transcript_path": None}
    status, _anchor = board_sessions.derive_card_status(
        row, None, now=NOW, project="proof", active_repos=frozenset(),
    )
    assert status == card_status.UNKNOWN


def test_card_derivation_never_emits_the_raw_needs_you_stamp():
    """The ``needs-you`` stamp is split into a card value; it is not itself a card status.

    state-machine-proof: board-card-status
    """
    row = {"status": card_status.NEEDS_YOU_STAMP, "project": "proof", "transcript_path": None}
    status, _anchor = board_sessions.derive_card_status(
        row, None, now=NOW, project="proof", active_repos=frozenset(),
    )
    assert status in card_status.CARD_STATUSES
    assert status != card_status.NEEDS_YOU_STAMP
