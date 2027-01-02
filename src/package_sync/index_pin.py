"""What stops a move of an ``==`` pin before anything is changed.

Such a pin names a version and no address, so pip resolves it from the package index this
computer configures. With none configured pip would ask the public index, where these packages
are not released and another owner may hold the name.
"""

from __future__ import annotations

import re
from typing import Callable, Optional, Sequence, Tuple

from src.installer import venv_python
from src.package_sync.pins import pin_hashed
from src.package_sync.repos import PinnedRepo

#: ``pip config list`` reads local files and the environment only.
CONFIG_TIMEOUT_S = 60
#: A line of ``pip config list`` that gives pip somewhere besides its default to find a package.
_INDEX_SETTING = re.compile(r"^(?:global|install|:env:)\.(?:index-url|extra-index-url|find-links)=", re.MULTILINE)


def refusal(
    row: PinnedRepo, run: Callable[[Sequence[str], int], Tuple[Optional[int], str]],
) -> Optional[Tuple[bool, str]]:
    """``(failed, reason)`` when ``row``'s index pin must not be moved, else None; not ``failed`` is a skip.

    ``run`` runs a command in the repo and gives ``(exit code or None, output)``.
    """
    try:
        text = (row.path / row.settings.requirements).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return True, f"{row.settings.requirements} could not be read ({exc}); nothing was changed"
    if pin_hashed(row.package, text):
        return False, "its pin carries a --hash, which a version move would leave wrong: move it in the repo"
    py = venv_python(row.path)
    if not py.is_file():
        return None  # the install says so
    # The output can hold a registry address with its credentials, so it is matched and never shown.
    code, out = run([str(py), "-m", "pip", "config", "list"], CONFIG_TIMEOUT_S)
    if code != 0:
        return True, "the install was not tried: pip's configuration could not be read; nothing was changed"
    if not _INDEX_SETTING.search(out):
        return True, (
            f"the install was not tried: pip on this computer has no package index for {row.package.name}; "
            "add the GitLab package registry as extra-index-url in its pip configuration; nothing was changed"
        )
    return None
