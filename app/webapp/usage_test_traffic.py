"""Keeps a test run out of the usage log, which counts real use only."""

from __future__ import annotations

from fastapi import HTTPException, Request

#: What static/usage.js sends from an automated browser. The name and the value
#: are app-launcher's, so one declaration reads the same in both apps.
ORIGIN_HEADER = "x-launcher-origin"
TEST_ORIGIN = "test"


def drop_test_traffic(request: Request) -> None:
    """Dependency of the usage routes: answer a test run's batch, store nothing.

    Only the write is skipped, so a test still reads the summary and time routes.
    """
    if request.method == "POST" and request.headers.get(ORIGIN_HEADER) == TEST_ORIGIN:
        raise HTTPException(status_code=204)
