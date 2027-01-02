"""Where a listed pin's package comes from, and the one thing that clears the row's state.

The owner rule: a repo owned on GitLab installs the packages from the GitLab package registry, one
owned on GitHub installs them from its GitHub releases. The owner is the forge of the repo's own
``origin``, so a second remote that only mirrors the repo changes nothing. What the pin line names
is read apart from the rule, and a row whose pin points elsewhere says so.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from src.package_sync.pins import SPEC_URL, is_index_spec
from src.team_mirror import forge

GITHUB_RELEASE, GITLAB_REGISTRY = "GitHub release", "GitLab package registry"
UNKNOWN = "unknown"
#: An ``==`` pin: which index serves it is the machine's pip configuration, not the pin line.
PACKAGE_INDEX = "a package index"

#: The owner rule: the forge of a repo's ``origin`` to the source its packages install from.
_SOURCE_OF_OWNER = {forge.GITHUB: GITHUB_RELEASE, forge.GITLAB: GITLAB_REGISTRY}

#: A forge as the page names it, for a source whose release tags are read there.
_HOST = {forge.GITHUB: "GitHub", forge.GITLAB: "GitLab"}


def source_for(owner: str) -> str:
    """The source a repo whose ``origin`` is on ``owner`` installs from; ``unknown`` for any other forge."""
    return _SOURCE_OF_OWNER.get(owner, UNKNOWN)


def source_host(url: str, gitlab_host: str) -> str:
    """The git host ``url`` is on, in words; a local folder is another source."""
    return _HOST.get(forge.source_of(url, gitlab_host), "another source")


def pinned_from(spec: str, gitlab_host: str) -> str:
    """What the pin line itself installs from; ``unknown`` when it says nothing either way."""
    if is_index_spec(spec):
        return PACKAGE_INDEX
    found = SPEC_URL.search(spec)
    if not found:
        return UNKNOWN
    url = found[1]
    at = forge.source_of(url, gitlab_host)
    if at == forge.GITHUB:
        return GITHUB_RELEASE if "/releases/download/" in url else "GitHub tag"
    if at == forge.GITLAB:
        return GITLAB_REGISTRY if "/packages/" in url else "GitLab tag"
    return "another address"


def source_note(owner: str, spec: str, gitlab_host: str) -> str:
    """Why the source is unknown, or that the pin line installs from another one; else empty."""
    source, actual = source_for(owner), pinned_from(spec, gitlab_host)
    if source == UNKNOWN:
        return f"its origin is on neither GitHub nor GitLab; the pin line names: {actual}"
    # The GitLab registry is a package index, so an ``==`` pin agrees with it.
    if actual == source or (actual == PACKAGE_INDEX and source == GITLAB_REGISTRY):
        return ""
    return f"but the pin line names: {actual}"


def _bump(row: Dict[str, Any]) -> str:
    here = row["forge"] == forge.GITLAB and not row["settings_error"]
    return f"bump the pin to {row['latest']} ({'press Update' if here else 'in the repo, then pull it'})"


def clears(row: Dict[str, Any]) -> str:
    """The next step that clears a listed row's state, empty when there is nothing to clear.

    ``row`` is the listing's own row, with ``live`` where its app is looked at.
    """
    live: Optional[Dict[str, Any]] = row.get("live")
    if row["state"] == "unknown":
        if row["source_error"]:
            return "get its package source to list its releases, then Refresh"
        return f"release {row['pinned']} on its package source, or pin a listed release (latest {row['latest']})"
    if row["state"] == "behind":
        return ("repair its .fleet.toml, then " if row["settings_error"] else "") + _bump(row)
    if live and live["state"] != "live":
        return str(live["step"])
    if row["state"] == "stale":
        return "pull this checkout"
    if row["settings_error"]:
        return "repair its .fleet.toml"
    if live is None and row["installed"] != row["pinned"]:
        return f"install {row['pin_file']} into its .venv"
    return ""
