"""The files of a GitLab project's Python package registry, as GitLab itself reports them, and the delete of one version.

Runs on glab's own login (:func:`src.clients.glab_cli.run_own`), the one the package source's
publisher uses too, so a check and a publish see the same registry.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Set
from urllib.parse import quote

from src.clients import glab_cli

_TIMEOUT_S = 30
_PAGE = 100
#: A list longer than this is refused, never read in part: a part would report files as missing.
_MAX_PAGES = 10
#: A listed file the registry reports no SHA-256 for: uploaded without one, so it proves nothing either way.
NO_DIGEST = ""
OMITS_DIGESTS = "the GitLab package registry omits file SHA-256 digests"


class DigestsOmitted(glab_cli.GlabError):
    """The registry lists the files, and no SHA-256 for any of them."""

    def __init__(self) -> None:
        super().__init__(OMITS_DIGESTS)


def _rows(path: str, host: str) -> List[Dict[str, Any]]:
    """Every row of a paged API list; :class:`~src.clients.glab_cli.GlabError` when it cannot be read whole."""
    rows: List[Dict[str, Any]] = []
    joint = "&" if "?" in path else "?"
    for page in range(1, _MAX_PAGES + 1):
        out = glab_cli.run_own(["api", "--hostname", host, f"{path}{joint}per_page={_PAGE}&page={page}"],
                               host=host, timeout=_TIMEOUT_S)
        try:
            found = json.loads(out)
        except ValueError as exc:
            raise glab_cli.GlabError("glab api: the answer is not JSON") from exc
        if not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
            raise glab_cli.GlabError("glab api: the answer is not a list")
        rows += found
        if len(found) < _PAGE:
            return rows
    raise glab_cli.GlabError("glab api: the list is too long to read whole")


def package_ids(project: str, package: str, host: str) -> Dict[str, List[int]]:
    """``{version: [package id]}`` of ``package`` in the project's registry."""
    found: Dict[str, List[int]] = {}
    for row in _rows(f"projects/{quote(project, safe='')}/packages?package_type=pypi&package_name={quote(package)}", host):
        if row.get("name") == package and isinstance(row.get("id"), int):
            found.setdefault(str(row.get("version")), []).append(row["id"])
    return found


def file_digests(project: str, ids: List[int], host: str) -> Set[str]:
    """The SHA-256 of every file those packages hold; :data:`NO_DIGEST` stands for a file listed without one.

    A list where no file has one raises :class:`DigestsOmitted`: it says nothing about which files are there.
    """
    found = {str(row.get("file_sha256") or NO_DIGEST) for package_id in ids
             for row in _rows(f"projects/{quote(project, safe='')}/packages/{package_id}/package_files", host)}
    if found == {NO_DIGEST}:
        raise DigestsOmitted()
    return found


def delete_package(project: str, package_id: int, host: str) -> None:
    """Delete one version of one package, its files with it; the caller reads the list again to see it gone."""
    glab_cli.run_own(["api", "--hostname", host, "--method", "DELETE",
                      f"projects/{quote(project, safe='')}/packages/{package_id}"], host=host, timeout=_TIMEOUT_S)
