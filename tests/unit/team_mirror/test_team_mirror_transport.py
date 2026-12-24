"""Which git failures Team Mirror calls a transport error, over a fake git result."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.team_mirror import snapshot


def _fake_git(monkeypatch, stderr: str) -> None:
    def run(repo, args, **_kwargs):
        return subprocess.CompletedProcess(args, 128, "", stderr)

    monkeypatch.setattr(snapshot, "run_git_proc", run)


def _fetch_error() -> snapshot.SnapshotError:
    with pytest.raises(snapshot.SnapshotError) as caught:
        snapshot.fetch_team(Path("scratch"), "https://team.test/app.git", "main")
    return caught.value


@pytest.mark.parametrize("stderr", [
    "fatal: The remote end hung up unexpectedly\n",
    "error: RPC failed; curl 56 Recv failure: Connection was reset\nfatal: expected flush after ref listing\n",
    "ssh: connect to host team.test port 22: Connection timed out\nfatal: Could not read from remote repository.\n",
    "fatal: early EOF\nfatal: index-pack failed\n",
])
def test_a_dropped_connection_is_a_transport_error(monkeypatch, stderr):
    _fake_git(monkeypatch, stderr)
    assert _fetch_error().transport


@pytest.mark.parametrize("stderr", [
    "fatal: Authentication failed for 'https://team.test/app.git/'\n",
    "fatal: couldn't find remote ref refs/heads/main\n",
    " ! [rejected] abc -> main (non-fast-forward)\n",
])
def test_a_refused_request_is_not(monkeypatch, stderr):
    _fake_git(monkeypatch, stderr)
    assert not _fetch_error().transport


def test_a_network_step_that_times_out_is_one_and_a_local_step_never_is(monkeypatch):
    def slow(repo, args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(snapshot, "run_git_proc", slow)
    assert _fetch_error().transport
    with pytest.raises(snapshot.SnapshotError) as caught:
        snapshot.tree_of(Path("scratch"), "abc")
    assert not caught.value.transport
