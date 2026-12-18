"""Read this machine's fleet answer from ``~/.fleet`` (stdlib only, read-only).

The config repo's own installer writes ``~/.fleet/fleet.toml`` (``version = 1``,
``config_kind``, ``config_home``, ``fleet_root``); this module only reads it, in the
order the fleet-paths contract fixes: the environment (``FLEET_CONFIG_HOME``,
``FLEET_ROOT``), then ``$FLEET_HOME/fleet.toml`` (``FLEET_HOME`` replaces ``~/.fleet``
rather than adding to it), then nothing. There is no marker walk for the fleet root:
the installer compares the answer with its own location, and a walk from that location
could only agree with itself.

Every answer is one of three states, so a caller never mistakes one for another:

- ``absent``: nothing was written for this key, so the caller derives as before;
- a source (``env:<VAR>`` or ``file:<path>``) with a path: the answer;
- ``unknown`` with a reason: something was written but cannot be used (not absolute,
  not a directory, a file that does not parse, a ``version`` other than 1, Python older
  than 3.11). Never replaced by a guess.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import List, Optional, Tuple

FLEET_HOME_ENV = "FLEET_HOME"
CONFIG_HOME_ENV = "FLEET_CONFIG_HOME"
FLEET_ROOT_ENV = "FLEET_ROOT"
FLEET_FILE = "fleet.toml"
SUPPORTED_VERSION = 1
ABSENT = "absent"
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Answer:
    """One fleet path: where it is and how it was found, or why it is absent or unusable."""

    name: str
    path: Optional[str]
    source: str
    reason: str = ""

    @property
    def known(self) -> bool:
        return self.path is not None

    @property
    def unusable(self) -> bool:
        return self.source == UNKNOWN


def fleet_dir() -> str:
    """The folder holding the answer: ``$FLEET_HOME``, else ``~/.fleet``."""
    override = os.environ.get(FLEET_HOME_ENV, "").strip()
    if override:
        return os.path.expanduser(override)
    return os.path.join(os.path.expanduser("~"), ".fleet")


def _checked_dir(raw: object, label: str) -> Tuple[Optional[str], str]:
    if not isinstance(raw, str) or not raw.strip():
        return None, f"{label} must be a non-empty string"
    path = os.path.expanduser(raw.strip())
    if not os.path.isabs(path):
        return None, f"{label} is not an absolute path: {raw!r}"
    if not os.path.isdir(path):
        return None, f"{label} is not an existing directory: {raw!r}"
    return path, ""


def _read_file() -> Tuple[Optional[dict], str]:
    """(data, "") for a readable file, (None, "") when there is none, (None, reason) when unusable."""
    fleet_file = os.path.join(fleet_dir(), FLEET_FILE)
    if not os.path.isfile(fleet_file):
        return None, ""
    try:
        import tomllib
    except ModuleNotFoundError:
        return None, f"reading {fleet_file} needs Python 3.11+ (tomllib); this is {sys.version_info[0]}.{sys.version_info[1]}"
    try:
        with open(fleet_file, encoding="utf-8-sig") as fh:
            data = tomllib.loads(fh.read())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return None, f"cannot read {fleet_file}: {exc}"
    if data.get("version") != SUPPORTED_VERSION:
        return None, f"{fleet_file} has version {data.get('version')!r}; this reader reads version {SUPPORTED_VERSION}"
    return data, ""


def _resolve(name: str, env_var: str, key: str) -> Answer:
    raw = os.environ.get(env_var, "").strip()
    if raw:
        path, why = _checked_dir(raw, f"${env_var}")
        return Answer(name, path, f"env:{env_var}") if path else Answer(name, None, UNKNOWN, why)
    data, why = _read_file()
    if why:
        return Answer(name, None, UNKNOWN, why)
    if data is None or key not in data:
        return Answer(name, None, ABSENT)
    fleet_file = os.path.join(fleet_dir(), FLEET_FILE)
    path, why = _checked_dir(data[key], f"{fleet_file} key {key!r}")
    return Answer(name, path, f"file:{fleet_file}") if path else Answer(name, None, UNKNOWN, why)


def config_home() -> Answer:
    """The config repo's root (fleet-config, or the lite config repo under any name)."""
    return _resolve("config_home", CONFIG_HOME_ENV, "config_home")


def fleet_root() -> Answer:
    """The folder holding the fleet's repos."""
    return _resolve("fleet_root", FLEET_ROOT_ENV, "fleet_root")


def config_python() -> Answer:
    """The config repo's venv interpreter; absent when the config home is, unknown when it has none."""
    home = config_home()
    if home.path is None:
        return Answer("config_python", None, home.source, home.reason)
    if sys.platform == "win32":
        python = os.path.join(home.path, ".venv", "Scripts", "python.exe")
    else:
        python = os.path.join(home.path, ".venv", "bin", "python")
    if not os.path.isfile(python):
        return Answer("config_python", None, UNKNOWN, f"{python} does not exist")
    return Answer("config_python", python, home.source)


def notes(checkout: str) -> List[str]:
    """One line per way ~/.fleet cannot be used or disagrees with where ``checkout`` sits.

    Empty when ~/.fleet is absent (the caller derives as before, silently) or agrees. A warning
    is all a disagreement earns, and the caller keeps pointing at its own checkout.
    """
    found: List[str] = []
    root = fleet_root()
    for answer in (config_python(), root):
        line = f"~/.fleet is not usable, so this install derives its paths as before: {answer.reason}"
        if answer.unusable and line not in found:
            found.append(line)
    if root.path:
        parent = os.path.normcase(os.path.realpath(os.path.dirname(checkout)))
        if parent != os.path.normcase(os.path.realpath(root.path)):
            found.append(f"this checkout is not directly under the fleet root {root.path} ({root.source}); "
                         f"the hooks point at this checkout -> {checkout}")
    return found
