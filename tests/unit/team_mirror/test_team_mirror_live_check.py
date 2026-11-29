"""The live check's guard: it writes only to the configured, marked, private test project."""

import pytest

from scripts import team_mirror_live_check as live
from src.webapp_config import WebappConfig

_URL = "https://gitlab.team.test/someone/live-check"


def _cfg(url: str = _URL) -> WebappConfig:
    return WebappConfig(team_mirror_test_project=url, gitlab_host="gitlab.team.test")


def _project(**over):
    return {"id": 7, "path_with_namespace": "someone/live-check", "visibility": "private",
            "description": f"{live.MARKER}.", **over}


def _open(cfg, data, **kw):
    return live.open_test_project(cfg, lookup=lambda remote: data, make=lambda remote: _project(), **kw)


def test_the_marked_private_configured_project_opens():
    assert _open(_cfg(), _project()).id == 7


@pytest.mark.parametrize("cfg, data, why", [
    (_cfg(""), _project(), "is empty"),
    (_cfg("/srv/repos/team"), _project(), "GitLab project URL"),
    (WebappConfig(team_mirror_test_project=_URL), _project(), "not on the GitLab host"),
    (_cfg(), _project(path_with_namespace="team/real-app"), "different project"),
    (_cfg(), _project(description="The team's real app"), "lacks the live-check marker"),
    (_cfg(), _project(visibility="internal"), "must be private"),
    (_cfg(), None, "run once with --create"),
])
def test_any_other_project_is_refused(cfg, data, why):
    with pytest.raises(live.Refused, match=why):
        _open(cfg, data)


def test_a_missing_project_is_created_only_when_asked():
    assert _open(_cfg(), None, create=True).id == 7


def test_the_card_text_matches_the_sheet():
    assert live.card_text({"result": "pr_opened", "note": "it is a draft"}) == "PR opened, not merged: it is a draft."
    assert live.card_text({"result": "merge_queued"}) == "MR opened, set to merge when its pipeline passes."
