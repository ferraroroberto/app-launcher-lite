"""The runtime-data isolation tests and the e2e autoboot webapp run under.

The disposable webapp mounts the usage log on ``runtime_db_path("app-launcher-lite",
...)``, which falls back to the real ``C:\\sqlite\\app-launcher-lite`` when no
override is set, so a run would write its browser traffic into the file the
owner's own visits land in. Kept out of ``conftest.py`` so ``tests/conftest.py``
and a non-browser test can use it without importing the browser fixtures.
"""
from __future__ import annotations

from pathlib import Path

from src.runtime_data import app_dir_env_var

APP_SLUG = "app-launcher-lite"


def runtime_data_env(runtime_data_dir: Path) -> dict[str, str]:
    """Env that points every ``src.runtime_data`` lookup at a per-run folder."""
    return {app_dir_env_var(APP_SLUG): str(runtime_data_dir)}
