"""No docstring or comment names the event loop's default executor as a pool in use.

Nothing under ``app/`` or ``src/`` submits to that pool (the request-budget
ratchet's ``default-pool`` rule, empty baseline), so prose that says a read
runs there, that a caller wraps it in ``asyncio.to_thread``, or that requests
share it, names the wrong pool. Not a ratchet: the premise is this repo's own,
and there is no debt to burn.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]

# The modules that build, size or explain that pool, or say only that their own
# thread is not it: naming it there is true.
ABOUT_THE_POOL = {
    "app/webapp/route_pools.py",
    "app/webapp/server.py",
    "app/webapp/session_host/pools.py",
    "src/request_timing.py",
    "src/system_load.py",
}

NAMED = re.compile(r"\bto_thread\b|\bdefault[ -](?:thread )?(?:executor|pool)\b", re.IGNORECASE)
# Wrong even there. "as ``asyncio.to_thread`` does" compares behaviour, it claims no call.
CLAIM = re.compile(
    r"\bto_thread\b(?!`` does)|\bruns? (?:on|in) the (?:(?:event )?loop's )?default[ -](?:executor|pool)",
    re.IGNORECASE,
)


def _hits(pattern: re.Pattern[str], text: str) -> list[str]:
    # Prose wraps, so join lines (and comment markers) before matching.
    return pattern.findall(re.sub(r"\s*\n[ \t]*(?:#:?[ \t]*)?", " ", text))


@pytest.mark.parametrize("text", [
    "reads run on the\n    default executor.",
    "# callers wrap in\n# ``asyncio.to_thread``.",
])
def test_both_patterns_read_wrapped_prose(text: str) -> None:
    assert _hits(NAMED, text) and _hits(CLAIM, text)


@pytest.mark.parametrize("text", [
    "# never a request on the loop's shared\n# default pool.",
    "the default-executor threads the page's reads share",
])
def test_a_shared_default_pool_is_named_too(text: str) -> None:
    assert _hits(NAMED, text)


def test_true_prose_passes() -> None:
    assert not _hits(CLAIM, "as ``asyncio.to_thread`` does; off the default executor")
    assert not _hits(NAMED, "requests' default pool_maxsize; callers run it on the hot-poll pool")


def test_no_prose_names_the_default_executor_as_where_work_runs() -> None:
    files = {
        p.relative_to(ROOT).as_posix(): p.read_text(encoding="utf-8")
        for top in ("app", "src") for p in (ROOT / top).rglob("*.py")
    }
    found = {
        path: hits for path, text in files.items()
        if (hits := _hits(CLAIM if path in ABOUT_THE_POOL else NAMED, text))
    }
    assert not found, f"name the pool that really runs it (app/webapp/route_pools.py): {found}"
    # Also proves the scan read the tree: an allowance nothing needs is dropped.
    unused = [path for path in ABOUT_THE_POOL if not _hits(NAMED, files.get(path, ""))]
    assert not unused, f"no longer names the pool, drop it from ABOUT_THE_POOL: {unused}"
