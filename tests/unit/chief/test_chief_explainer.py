"""Settings > Chief > How the chief works shows what the runtime reads."""

from __future__ import annotations

import re
from pathlib import Path

from app.webapp import chief_doorbell, chief_explainer
from src.webapp_config import WebappConfig

_SHEETS = Path(__file__).parents[3] / "app/webapp/static/views/settings-sheets.html"


def _now(cfg: WebappConfig) -> dict:
    return {row["key"]: row for row in chief_explainer.right_now(cfg)}


def test_right_now_equals_the_settings_the_runtime_reads():
    cfg = WebappConfig(
        chief_worker_cap=4, chief_doorbell=True, chief_fallback_minutes=25,
        chief_auto_compact_threshold=45,
    )
    rows = _now(cfg)
    assert {key: row["value"] for key, row in rows.items()} == {
        "chief_worker_cap": cfg.chief_worker_cap,
        "chief_doorbell": chief_doorbell.doorbell_on(cfg),
        "chief_fallback_minutes": chief_doorbell.fallback_minutes(cfg),
        "chief_auto_compact_threshold": cfg.chief_auto_compact_threshold,
    }
    assert [row["text"] for row in rows.values()] == [
        "Worker cap 4", "Doorbell on", "Fallback ring after 25 min", "Compact at 45%",
    ]


def test_zero_reads_as_off_and_links_the_control_that_can_be_focused():
    rows = _now(WebappConfig(chief_fallback_minutes=0, chief_auto_compact_threshold=0))
    assert rows["chief_fallback_minutes"]["text"] == "Fallback ring off"
    assert rows["chief_auto_compact_threshold"]["text"] == "Compact off"
    assert rows["chief_auto_compact_threshold"]["setting"] == "chiefAutoCompactToggle"


def test_every_value_links_a_control_in_the_chief_sheet():
    page = _SHEETS.read_text("utf-8")
    sheet = page[page.index('id="chiefSheet"'):]
    sheet = sheet[:sheet.index("</dialog>")]
    for row in chief_explainer.right_now(WebappConfig()):
        assert f'id="{row["setting"]}"' in sheet, row["key"]


def test_an_unreadable_settings_file_reads_unknown_never_a_default():
    cfg = WebappConfig()
    cfg.load_error = "webapp_config.json could not be read: not a JSON object"
    for row in chief_explainer.right_now(cfg):
        assert row["value"] is None, row["key"]
        assert row["text"].endswith(" unknown"), row["text"]


def test_the_words_carry_no_typed_number():
    """Steps, asks and never are prose; a number there would have no constant behind it."""
    words = [text for step in chief_explainer.STEPS for text in step[1:]]
    for line in [*words, *chief_explainer.ASKS, *chief_explainer.NEVER]:
        assert not re.search(r"\d", line), line
