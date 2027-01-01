"""The app's own `:hover` rules apply only with a mouse, so a tap leaves no style stuck."""

import re
from pathlib import Path

STYLES = Path(__file__).resolve().parents[3] / "app" / "webapp" / "static" / "styles"
MOUSE_ONLY = "@media (hover: hover) and (pointer: fine)"


def test_hover_rules_sit_inside_the_mouse_only_query() -> None:
    stray = []
    for sheet in sorted(STYLES.rglob("*.css")):
        css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
        open_blocks: list[str] = []
        for prelude, brace in re.findall(r"([^{};]*)([{};])", css):
            prelude = " ".join(prelude.split())
            if brace == "}":
                open_blocks.pop()
            elif brace == "{":
                hover = ":hover" in re.sub(r":not\([^)]*\)", "", prelude)
                if hover and MOUSE_ONLY not in open_blocks:
                    stray.append(f"{sheet.name}: {prelude}")
                open_blocks.append(prelude)
    assert not stray
