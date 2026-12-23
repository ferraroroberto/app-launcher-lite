"""Mounts the local-only view/tap log, keeping test runs out of it."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from src.runtime_data import runtime_db_path
from src.usage_log import usage_router

#: What static/shell/usage.js sends from an automated browser. The name and the value
#: are app-launcher's, so one declaration reads the same in both apps.
ORIGIN_HEADER = "x-launcher-origin"
TEST_ORIGIN = "test"


def drop_test_traffic(request: Request) -> None:
    """Answer a test run's batch without storing it: the log counts real use.

    Only the write is skipped, so a test still reads the summary and time routes.
    """
    if request.method == "POST" and request.headers.get(ORIGIN_HEADER) == TEST_ORIGIN:
        raise HTTPException(status_code=204)


def build_usage_router() -> APIRouter:
    """The vendored usage routes over this app's database."""
    return usage_router(
        runtime_db_path("app-launcher-lite", "usage.sqlite3", create=True),
        dependencies=[Depends(drop_test_traffic)],
    )
