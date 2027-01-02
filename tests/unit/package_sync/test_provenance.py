"""The owner rule that names a row's package source, and the step each state names to clear it."""

from __future__ import annotations

import pytest

from src.package_sync import provenance
from src.package_sync.pins import PACKAGES, pin_line
from src.team_mirror import forge

RELEASE = "fleet-helpers @ https://github.com/o/r/releases/download/helpers-v1.0.0/fleet_helpers-1.0.0-py3-none-any.whl"
TAG = "fleet-helpers @ git+https://gitlab.example.com/grp/r.git@helpers-v1.0.0"
REGISTRY = "fleet-helpers @ https://gitlab.com/api/v4/projects/1/packages/pypi/files/a/helpers-v1.0.0.whl"


@pytest.mark.parametrize("origin, spec, source, note", [
    ("https://github.com/me/app.git", RELEASE, "GitHub release", ""),
    ("git@gitlab.com:grp/app.git", REGISTRY, "GitLab package registry", ""),
    ("https://gitlab.example.com/grp/app.git", TAG, "GitLab package registry", "but the pin line names: GitLab tag"),
    ("https://gitlab.com/grp/app.git", RELEASE, "GitLab package registry", "but the pin line names: GitHub release"),
    ("", RELEASE, "unknown", "its origin is on neither GitHub nor GitLab; the pin line names: GitHub release"),
    ("https://git.other.example/me/app.git", "fleet-helpers==1.0.0", "unknown",
     "its origin is on neither GitHub nor GitLab; the pin line names: a package index"),
])
def test_the_owner_decides_the_source_and_a_pin_that_differs_is_said(origin, spec, source, note):
    owner = forge.source_of(origin, "gitlab.example.com")
    assert provenance.source_for(owner) == source
    assert provenance.source_note(owner, spec, "gitlab.example.com") == note


def test_the_pin_line_number_is_the_pins_own():
    assert pin_line(PACKAGES[1], "a\n\n" + RELEASE + "\nb\n") == 3
    assert pin_line(PACKAGES[1], "a\n") == 0


def _row(**over):
    return {"state": "current", "forge": "github", "pinned": "1.0.0", "latest": "1.1.0", "installed": "1.0.0",
            "pin_file": "requirements.txt", "source_error": None, "settings_error": None, **over}


@pytest.mark.parametrize("over, step", [
    ({}, ""),
    ({"live": {"state": "live", "step": ""}}, ""),
    ({"installed": "0.9.0"}, "install requirements.txt into its .venv"),
    ({"settings_error": "bad"}, "repair its .fleet.toml"),
    ({"state": "stale"}, "pull this checkout"),
    ({"state": "behind"}, "bump the pin to 1.1.0 (in the repo, then pull it)"),
    ({"state": "behind", "forge": "gitlab"}, "bump the pin to 1.1.0 (press Update)"),
    ({"state": "behind", "forge": "gitlab", "settings_error": "bad"},
     "repair its .fleet.toml, then bump the pin to 1.1.0 (in the repo, then pull it)"),
    ({"state": "unknown", "source_error": "no answer"}, "get its package source to list its releases, then Refresh"),
    ({"state": "unknown", "pinned": "2.0.0"},
     "release 2.0.0 on its package source, or pin a listed release (latest 1.1.0)"),
    ({"live": {"state": "behind", "step": "restart its app to go live"}}, "restart its app to go live"),
    ({"state": "stale", "live": {"state": "unknown", "step": "pull and look"}}, "pull and look"),
])
def test_each_state_names_what_clears_it(over, step):
    assert provenance.clears(_row(**over)) == step
