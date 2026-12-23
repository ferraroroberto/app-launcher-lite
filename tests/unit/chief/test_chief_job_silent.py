"""The job-silent early warning: the chief mailbox event and the Board push.

The inbox is always a ``tmp_path``; the chief, the canonical instance and the
push transport are faked at their seams, as in ``test_chief_job_failed``.
"""

from __future__ import annotations

import pytest

from src import instance_role, web_push
from src.chief.events import job_failed as cjf
from src.chief.events import job_silent as cjs
from tests.unit.chief.test_chief_job_failed import _cfg, _events, _job, _run_dir


@pytest.fixture
def pushes(monkeypatch):
    sent: list = []
    monkeypatch.setattr(web_push, "notify", lambda *a, **k: sent.append(a) or 1)
    return sent


@pytest.fixture
def armed(monkeypatch):
    monkeypatch.setattr(instance_role, "canonical_instance", lambda *a, **k: (True, "canonical"))
    monkeypatch.setattr(cjf, "chief_live", lambda cfg, kind=cjf.KIND: True)


def _warn(tmp_path, cfg=None):
    cfg = cfg or _cfg(tmp_path)
    cjs.publish_job_silent(
        cfg, _job(tmp_path), _run_dir(tmp_path, output="still working\n"),
        quiet_seconds=1800.5, bound_seconds=3600,
    )
    return cfg


def test_event_is_a_job_failed_envelope_with_the_silent_fields(tmp_path, armed, pushes):
    (event,) = _events(_warn(tmp_path))
    assert (event["kind"], event["event"], event["outcome"], event["exit_code"]) == (
        "job-silent", "JobSilent", "silent", None)
    assert (event["quiet_seconds"], event["bound_seconds"]) == (1800, 3600)
    assert (event["job_id"], event["run_id"], event["repo"], event["v"]) == (
        "snapshot", "20261022-040000", "repo-f", 2)
    assert event["excerpt"] == "still working"


def test_board_push_names_the_run_and_opens_the_board(tmp_path, armed, pushes):
    _warn(tmp_path)
    ((kind, key, title, body, url),) = pushes
    assert (kind, key, url) == (
        web_push.KIND_FAILED, "job-silent:snapshot:20261022-040000", "/?board=other")
    assert "Snapshot freshness" in title and "30min" in body and "60min" in body


@pytest.mark.parametrize("why", ["switch-off", "not-canonical", "no-chief", "chief-unknown"])
def test_no_chief_event_without_every_precondition(tmp_path, monkeypatch, pushes, why):
    monkeypatch.setattr(instance_role, "canonical_instance",
                        lambda *a, **k: (why != "not-canonical", "x"))
    monkeypatch.setattr(cjf, "chief_live", lambda cfg, kind=cjf.KIND: {
        "no-chief": False, "chief-unknown": None}.get(why, True))
    cfg = _warn(tmp_path, _cfg(tmp_path, chief_job_failures=why != "switch-off"))
    assert _events(cfg) == []
    assert len(pushes) == 1  # the push has its own gates, inside web_push.notify


def test_a_failed_publish_is_swallowed_and_the_push_still_goes(
    tmp_path, armed, pushes, monkeypatch
):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(cjs, "publish_event", boom)
    assert cjs.publish_job_silent(
        _cfg(tmp_path), _job(tmp_path), _run_dir(tmp_path),
        quiet_seconds=1, bound_seconds=2,
    ) is None
    assert len(pushes) == 1

