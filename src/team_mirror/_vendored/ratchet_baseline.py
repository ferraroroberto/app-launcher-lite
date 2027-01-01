"""Where every gate ratchet keeps its baseline: `.ratchets/<name>.json`, so the repo root holds no debt records.

Each ratchet loads this sibling to resolve its baseline path. A ratchet from before the folder kept
the file at the root as `.<name>-ratchet-baseline.json`; the first run of a newer copy moves it into
`.ratchets/` and says so, and the move must be committed. There is never a second copy: when both
exist, `resolve` names them and returns None, and the ratchet exits 2 with both left untouched.

Adopters wrote the old default out in `.fleet.toml` (`baseline = ".<name>-ratchet-baseline.json"`);
`configured` reads that value as the new default, so an existing table needs no edit. Any other
`baseline` value is a deliberate choice and is used as written, with no move.

It also holds the warn-first switch: a rule a ratchet ships after the package's 1.0.0 is listed in
`WARN_FIRST` and reports as a warning, never a failure, until the repo names it in the table's
`switch_on` list. The security ratchet never uses it: a new security rule fails at once.

And it answers which shared `src/` helpers the repo takes from the pinned `fleet-helpers` package
instead of holding a copy, for the ratchets that would otherwise look for the copy.

And it holds the scan guard: a check whose scan target matched no file read nothing, so it exits 4
(`EMPTY_SCAN`), never a pass, unless `may_be_empty` in the ratchet's table names the target and why.

It also holds the tiers: the checks in `WEEKLY` are judged by the weekly sweep (`update_bot/weekly_sweep.py`, which
sets `FLEET_RATCHET_TIER=weekly`) and not by the per-change gate, which says so instead of passing them.

And it holds the patterns of the personal data ratchet, beside the private address the port host ratchet reads too.

Vendor-verbatim (manifest key `ratchet_baseline`), stdlib-only, no import of any ratchet.
Mechanism: docs/ratchets/general/ratchet-catalog.md in project-scaffolding.
"""

from __future__ import annotations

import importlib.util
import os
import posixpath
import re
import sys
import tomllib
from collections.abc import Callable, Collection, Iterable
from pathlib import Path, PurePosixPath
from typing import NoReturn

FOLDER = ".ratchets"
#: The `[<name>_ratchet]` key a repo lists a warn-first rule under to make it fail like any other.
SWITCH_ON = "switch_on"
#: The package `src/__init__.py` puts on the app's own `src` path (docs/shared-code/helpers-package.md in project-scaffolding).
HELPERS_PACKAGE = "fleet-helpers"
_WEB_SUFFIXES = (".html", ".js", ".mjs", ".css")
#: `<group>/<component>` in a path that goes through the component channel.
_COMPONENT = re.compile(r"_vendored/([\w-]+/[\w-]+)/")
_RELATIVE = re.compile(r"""['"](\.{1,2}/[\w\-./]+)['"]""")
#: Rules each ratchet added after the package's 1.0.0, by table name. Until a repo switches one on, its
#: hits are printed as a warning, kept out of the baseline, and never fail. Never holds `security_ratchet`.
WARN_FIRST: dict[str, tuple[str, ...]] = {
    "personal_data_ratchet": ("internal-host", "internal-value"),
    "structure_ratchet": ("loose", "entries", "name-claim", "thin", "init-only", "test-level", "test-domain",
                          "security-tests"),
}

#: Set to `WEEKLY_TIER` by the weekly sweep; any other value is a per-change run.
TIER_ENV = "FLEET_RATCHET_TIER"
WEEKLY_TIER = "weekly"
#: A ratchet whose whole check is weekly, rather than some of its rules.
WHOLE_CHECK = "*"
#: Checks the weekly sweep judges, by table name. Everything not listed is judged on every change.
#: A check belongs here when its reds have been upkeep rather than a functional or security defect.
WEEKLY: dict[str, tuple[str, ...]] = {
    "dead_code_ratchet": (WHOLE_CHECK,),
    "glossary_ratchet": (WHOLE_CHECK,),
    "instruction_ratchet": ("R-14", "S-03"),  # the two size caps
    "personal_data_ratchet": ("user-path",),
    "runtime_write_ratchet": (WHOLE_CHECK,),  # the static scan; the probe around the tests stays per change
    "structure_ratchet": ("band",),
    "test_value_ratchet": (WHOLE_CHECK,),
}

EXIT_CONFIG, EXIT_EMPTY_SCAN = 2, 4
#: The `[<name>_ratchet]` key that maps a scan target which may match no file to the reason.
MAY_BE_EMPTY = "may_be_empty"
#: The name of the target every scan has: all the files the ratchet reads in this repo.
WHOLE_SCAN = "."


def installed(script: Path) -> bool:
    """True when the script runs from an installed package rather than a copy inside a repo."""
    return "site-packages" in script.resolve().parts


def repo_root(script: Path) -> Path:
    """The repo a ratchet script serves: the nearest folder above it holding `.fleet.toml`.

    The scaffold keeps the scripts one folder deeper (`scripts/ratchets/`) than an adopter's flat
    `scripts/`, so the bytes cannot say how far up the root is. Two levels up when no folder has one.
    Run from the installed package, the repo is the working folder or the nearest one above it holding
    `.fleet.toml`: an environment can be shared by several checkouts, so its own location says nothing.
    """
    here = script.resolve()
    if installed(here):
        cwd = Path.cwd().resolve()
        return next((p for p in (cwd, *cwd.parents) if (p / ".fleet.toml").is_file()), cwd)
    return next((p for p in here.parents if (p / ".fleet.toml").is_file()), here.parent.parent)


def packaged_helpers_dir(root: Path) -> Path | None:
    """The folder of the installed package this repo's `fleet-helpers` pin (`requirements.txt`) puts on `src`.

    None without the pin, and None when the pinned package is not installed here: the caller then
    judges the repo as if the helpers were missing, so an environment that lacks them never passes.
    """
    pins = root / "requirements.txt"
    if not pins.is_file() or not any(
            line.startswith(HELPERS_PACKAGE) for line in pins.read_text(encoding="utf-8").splitlines()):
        return None
    spec = importlib.util.find_spec(HELPERS_PACKAGE.replace("-", "_"))
    return Path(spec.origin).parent / "modules" if spec is not None and spec.origin else None


def packaged_helpers(root: Path) -> frozenset[str]:
    """The `src/` modules (`build_info`, `notify`) that come from the pinned package; empty when none do."""
    modules = packaged_helpers_dir(root)
    return frozenset() if modules is None else frozenset(
        p.stem for p in modules.iterdir() if p.suffix == ".py" or (p / "__init__.py").is_file())


def packaged_components(root: Path, paths: Iterable[str]) -> dict[str, Path]:
    """The web component files this repo uses from the installed `fleet-helpers`, `_vendored/<path>` -> file.

    Used means a web file among `paths` names the component, or a component so named imports it: the package
    holds every component, and one no page loads says nothing about the app.
    """
    modules = packaged_helpers_dir(root)
    web = modules.parent / "web" if modules is not None else None
    if web is None or not web.is_dir():
        return {}
    named: set[str] = set()
    for path in paths:
        if path.endswith(_WEB_SUFFIXES) and (root / path).is_file():
            named |= set(_COMPONENT.findall((root / path).read_text(encoding="utf-8", errors="replace")))
    found: dict[str, Path] = {}
    while named:
        folder = web / "_vendored" / named.pop()
        for file in sorted(folder.rglob("*")) if folder.is_dir() else ():
            key = file.relative_to(web).as_posix()
            if key in found or file.suffix not in _WEB_SUFFIXES:
                continue
            found[key] = file
            text = file.read_text(encoding="utf-8", errors="replace")
            linked = [posixpath.normpath(posixpath.join(posixpath.dirname(key), rel)) for rel in _RELATIVE.findall(text)]
            named |= set(_COMPONENT.findall("\n".join(linked)))
    return found


def warned_rules(table_name: str, table: dict[str, object]) -> frozenset[str]:
    """The warn-first rules of `table_name` this repo has not switched on; ValueError on a malformed `switch_on`."""
    new = WARN_FIRST.get(table_name, ())
    value = table.get(SWITCH_ON, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"[{table_name}] {SWITCH_ON} must be a list of rule names")
    unknown = sorted(set(value) - set(new))
    if unknown:
        raise ValueError(f"[{table_name}] {SWITCH_ON} names a rule that is not warn-first: {', '.join(unknown)}"
                         f" (warn-first here: {', '.join(new) or 'none'})")
    return frozenset(new) - frozenset(value)


def report_warned(label: str, table_name: str, counts: dict[str, int]) -> None:
    """One warning line per warn-first rule with hits; nothing when none has any."""
    for rule in sorted(r for r, n in counts.items() if n):
        print(f"{label}: WARN (warn-first rule, not failing): {counts[rule]} hit(s) of `{rule}` -- to make it "
              f"fail, add \"{rule}\" to {SWITCH_ON} in [{table_name}] and run --update-baseline "
              "--allow-additions once, so the baseline absorbs what exists")


def deferred(table_name: str, rule: str = WHOLE_CHECK) -> bool:
    """True when this is a per-change run and the check (or `rule` of it) is the weekly sweep's to judge."""
    return os.environ.get(TIER_ENV) != WEEKLY_TIER and rule in WEEKLY.get(table_name, ())


def report_deferred(label: str, what: str) -> None:
    """Say what a per-change run did not judge, so it never reads as checked and clean."""
    print(f"{label}: WEEKLY -- {what} not judged on this change, so not checked as clean; the weekly sweep fails on it")


_PRIVATE_V4 = re.compile(
    r"(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
    r"\.\d{1,3}\.\d{1,3}(?![\w.]|/\d)")
_TAILNET_NAME = re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b")


def private_host(line: str) -> str | None:
    """The first private-LAN or CGNAT/tailnet IPv4 address on the line, else the first `*.ts.net` name; a CIDR network is neither."""
    for match in _PRIVATE_V4.finditer(line):
        if all(int(octet) <= 255 for octet in match.group(0).split(".")):
            return match.group(0)
    # Looked for first: on a long line of dotted words the pattern alone takes seconds.
    tailnet = _TAILNET_NAME.search(line) if ".ts.net" in line.lower() else None
    return tailnet.group(0) if tailnet else None


# ------------------------------------------- what a line says about a network or a person
# The personal data ratchet's patterns. They need no term list; every one answers yes or no, so no caller can print a match.

_PLACEHOLDERS = frozenset({"<root>", "<you>", "me", "you", "sample"})
_PROJECT_ROOTS = r"(?:projects?|automation|code|dev|repos?|git|github|src|work|workspace)"
_SEGMENT = r"([^\\/\s\"'`|:;,()\[\]{}*?]*(?:\{[^}\s]*\})?)"
_AFTER_ROOT = r"(?![\w.\-])(?:[\\/]+" + _SEGMENT + r")?"
# `<letter>:\Users\<name>` and `<letter>:\<projects root>`, with `\`, `\\` or `/` separators.
_DRIVE_PATH = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]+(?:(?P<users>(?i:users))|(?i:" + _PROJECT_ROOTS + r"))" + _AFTER_ROOT)
# The same through a Git Bash or WSL mount (`/c/...`, `/mnt/e/...`).
_MOUNT_PATH = re.compile(
    r"(?<![\w.\-~}\]:])(?:/mnt)?/[a-z]/(?:(?P<users>(?i:users))|" + _PROJECT_ROOTS + r")" + _AFTER_ROOT)
# `/home/<you>` and `/Users/<you>`; a URL path or `{base}/home/` is preceded by a character excluded here.
_HOME_PATH = re.compile(r"(?<![\w.\-~}\]:>])/(?P<users>home|Users)/" + _SEGMENT)
# `/opt/homebrew` and `/opt/local` are where a Mac package manager lives on every machine.
_SERVER_PATH = re.compile(r"(?<![\w.\-~}\]:>/])/(?:srv|mnt|opt(?!/(?:homebrew|local)\b))/([\w-]+)")

# Where a host is written: after `//` or `@`, or alone in quotes or as a value. `threading.local` and `.env.local` are not.
_INTERNAL_HOST = re.compile(
    r"(?i)(?:(?<=//)|(?<=[\w]@)|(?<=[\"'=]))(?:[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?\.)+(?:internal|lan|local|home\.arpa|corp|intranet)"
    r"(?=[:/\"'`\s,;)\]}<]|$)")
_UNQUOTED_HOST = re.compile(r"(?i)[:=]\s*(?:[a-z0-9][\w-]*\.)+(?:internal|lan|local|home\.arpa|corp|intranet)(?=[:/\s,;]|$)")

_LIVE_LINK = re.compile(
    r"(?i)https?://(?:(?:www\.)?mentimeter\.com/app/presentation/[\w-]{12,}"
    r"|play\.kahoot\.it/v2/[^\s\"'<>]*\b(?:quizId|hostId)=[0-9a-f-]{36}"
    r"|(?:[a-z0-9-]+\.)?(?:zoom\.us|zoomgov\.com)/(?:j|wc)/\d{9,11}\b"
    r"|meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}\b"
    r"|teams\.microsoft\.com/l/meetup-join/[^\s\"'<>]+)")
_NOT_LIVE = re.compile(r"(?i)placeholder|synthetic|fixture|0{8}-0{4}-0{4}-0{4}-0{12}")

#: A setting named for a resource, and one named for a person, with any prefix (`bq_project`, `report-owner`).
_ENDPOINTS = r"host(?:[_-]?name)?|server|service[_-]name|proxy"
_ENDPOINT = re.compile(r"(?i)^(?:[a-z0-9]+[_-])*(?:" + _ENDPOINTS + r")$")
_RESOURCE = re.compile(
    r"(?i)^(?:[a-z0-9]+[_-])*(?:project(?:[_-]id)?|" + _ENDPOINTS + r"|dataset|bucket(?:[_-]name)?"
    r"|instance(?:[_-]name)?|account[_-]id|tenant(?:[_-]id)?|subscription[_-]id|schema[_-]name)$")
_PERSON = re.compile(
    r"(?i)^(?:[a-z0-9]+[_-])*(?:owner|contact|responsible|user(?:[_-]id)?|employee(?:[_-]id)?|email|recipient)$")
_QUOTED = re.compile(r"""(?<![\w$.-])(["']?)(?P<name>[A-Za-z][\w-]*)\1\s*[:=]\s*(["'])(?P<value>[^"'\r\n]*)\3""")
_FALLBACK = re.compile(r"""(?:getenv|\.get)\(\s*["'](?P<name>[\w-]+)["']\s*,\s*["'](?P<value>[^"'\r\n]*)["']""")
_FLAG = re.compile(r"--(?P<name>[a-z][a-z-]*)[= ](?P<value>[\w.:/-]+)")
_UNQUOTED = re.compile(
    r"""^\s*(?:-\s+|export\s+|set\s+"?|\$(?:env:)?)?(?P<name>[A-Za-z][\w-]*)\s*[:=]\s*(?P<value>[^\s"',;#}\](){\[]+)\s*"?\s*(?:#.*)?$""")
_HOST = re.compile(r"(?i)^(?:https?://)?(?:[a-z0-9_-]+\.)+[a-z][a-z0-9-]*(?::\d+)?(?:/|$)")
_INTERNAL_LABEL = re.compile(r"(?i)(?:^|//|\.)(?:corp|intra|intranet|internal|lan|priv|private|prod|pre|uat|qa)\.")
_IDENTIFIER = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+")
_ENVIRONMENT = re.compile(r"(?i)(?:^|[-_])(?:prod|prd|pre|preprod|dev|uat|qa|stg|staging)(?:[-_]|$)")
_STAFF_ID = r"(?i:[a-z]{1,3}\d{4,9})"
_VARIABLE_NAME = re.compile(r"(?i)(?:env|var|host|project|name|_id)$")  # `project = "GCP_PROJECT"` names a variable
_MADE_UP = re.compile(
    r"(?i)[<>{}$%*]|(?:^|[^a-z])(?:mock|demo|samples?|synthetic|placeholder|dummy|redacted|canary|your|my|test|fake|fixture|example"
    r"|invalid|localhost|default|acme|foo|bar)(?:[^a-z]|$)|127\.0\.0\.1|0\.0\.0\.0")
_PERSON_ID = re.compile(r"(?<![A-Za-z0-9])([XYZ]\d{7}|\d{8})([A-Z])(?![A-Za-z0-9])")
_COMPANY_ID = re.compile(r"(?<![A-Za-z0-9])[ABCDEFGHJNPQRSUVW](\d{7})([0-9A-J])(?![A-Za-z0-9])")
_SPECIMENS = ("12345678Z", "X1234567L")  # the numbers every form shows as its example


def has_user_path(line: str, in_config: bool = False) -> bool:
    """An absolute local user or checkout path; in a settings file also a server folder (`/srv/<name>`)."""
    for pattern in (_DRIVE_PATH, _MOUNT_PATH, _HOME_PATH):
        for match in pattern.finditer(line):
            segment = (match.group(match.re.groups) or "").rstrip(".")
            if segment.lower() in _PLACEHOLDERS:
                continue
            # Under a users root only a literal name is personal: `%USERNAME%`, `$USER`, `{user}` and `...`
            # name nobody. A projects root is itself the checkout path, whatever follows it.
            if match.group("users") is None or re.match(r"[\w<]", segment):
                return True
    return in_config and any(m.group(1).lower() not in _PLACEHOLDERS for m in _SERVER_PATH.finditer(line))


def has_internal_host(line: str, in_config: bool) -> bool:
    return _INTERNAL_HOST.search(line) is not None or (
        in_config and (private_host(line) is not None or _UNQUOTED_HOST.search(line) is not None))


def has_live_link(line: str) -> bool:
    return _LIVE_LINK.search(line) is not None and not _NOT_LIVE.search(line)


def has_national_id(line: str) -> bool:
    """A Spanish NIF, NIE or CIF whose check character is right; one repeated digit or a specimen number is nobody's."""
    for match in _PERSON_ID.finditer(line):
        body, letter = match.groups()
        number = int(body.translate(str.maketrans("XYZ", "012")))
        if match.group(0) not in _SPECIMENS and len(set(body[-7:])) > 1 and "TRWAGMYFPDXBNJZSQVHLCKE"[number % 23] == letter:
            return True
    for match in _COMPANY_ID.finditer(line):
        body, check = match.groups()
        total = sum(map(int, body[1::2])) + sum(sum(divmod(2 * int(digit), 10)) for digit in body[0::2])
        if len(set(body)) > 1 and check in (str(-total % 10), "JABCDEFGHI"[-total % 10]):
            return True
    return False


def _looks_internal(name: str, value: str, *, fallback: bool) -> bool:
    if len(value) < 6 or _MADE_UP.search(value):
        return False
    if _PERSON.match(name):
        return re.fullmatch(_STAFF_ID, value) is not None
    if not _RESOURCE.match(name):
        return False
    if _HOST.match(value):
        # Any host written as an endpoint's fallback is where one deployment lives, whatever its suffix.
        return _INTERNAL_LABEL.search(value) is not None or (fallback and _ENDPOINT.match(name) is not None)
    return _IDENTIFIER.fullmatch(value) is not None and bool(
        _ENVIRONMENT.search(value) or re.match(_STAFF_ID + "[-_]", value) or (re.fullmatch(r"[A-Z0-9_]+", value) and not _VARIABLE_NAME.search(value)))


def has_internal_value(line: str, in_code: bool) -> bool:
    """A setting whose name says a resource or a person and whose value looks internal; both have to fit.
    An unquoted word after `=` is a value in a settings or shell file, and code in a program."""
    patterns = (_QUOTED, _FALLBACK, _FLAG) if in_code else (_QUOTED, _FALLBACK, _FLAG, _UNQUOTED)
    return any(_looks_internal(m["name"], m["value"], fallback=pattern is _FALLBACK)
               for pattern in patterns for m in pattern.finditer(line))


def history_gap(git: Callable[..., str | None], revisions: str) -> str | None:
    """Why the history of `revisions` cannot be read whole (`git(*args)` gives stdout, or None on a failure); None when it can."""
    if revisions.startswith("-") or git("rev-list", "--max-count=1", revisions, "--") is None:
        return "git could not read the revisions asked for"
    if (git("rev-parse", "--is-shallow-repository") or "").strip() != "false":
        return "this is a shallow clone, or git could not tell: the older commits are not here (`git fetch --unshallow`)"
    return None


def legacy_of(default: str) -> str:
    """The root path a ratchet kept its baseline at before `.ratchets/`: `.ratchets/x.json` -> `.x-ratchet-baseline.json`."""
    return f".{PurePosixPath(default).stem}-ratchet-baseline.json"


def configured(value: object, default: str) -> object:
    """The `baseline` value as the ratchet should read it: the old root default means the new default."""
    return default if value == legacy_of(default) else value


def resolve(root: Path, baseline: str, default: str, label: str) -> Path | None:
    """The baseline file, after moving an old root copy into `.ratchets/` once.

    Creates `.ratchets/` so `--init` can write into it. None, after printing why, when both copies exist:
    they could disagree, so neither is picked.
    """
    path, legacy = root / baseline, root / legacy_of(default)
    if baseline != default:
        return path
    # runtime-write-exempt: .ratchets/ holds the repo's baselines, never a code folder
    path.parent.mkdir(exist_ok=True)
    if not legacy.is_file():
        return path
    if path.exists():
        print(f"{label}: CONFIG ERROR: both {legacy.name} and {baseline} exist -- keep one, delete the other")
        return None
    # runtime-write-exempt: the repo's own baseline moving into .ratchets/; os.replace keeps one copy at every instant
    legacy.replace(path)
    print(f"{label}: moved {legacy.name} to {baseline} -- commit the move")
    return path


# -------------------------------------------------------------- scan guard

def _stop(message: str, code: int) -> NoReturn:
    """End the ratchet's run: no caller can go on to a verdict about files it never read."""
    print(message)
    sys.exit(code)


class ScanGuard:
    """How many files each scan target of one ratchet matched, and the refusal to pass on none.

    `declared` adds the targets the repo itself wrote under a config key; a ratchet's built-in default
    is not one, so a repo without `docs/` is judged on the whole scan. `check` closes the scan.
    """

    def __init__(self, root: Path, table_name: str) -> None:
        self._table_name = table_name
        self._label = table_name.replace("_", " ")
        path = root / ".fleet.toml"
        data = tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        table = data.get(table_name)
        self._table: dict[str, object] = table if isinstance(table, dict) else {}
        self._counts: dict[str, int] = {}

    def declared(self, key: str, files: Collection[str], match: Callable[[str, str], bool]) -> ScanGuard:
        """Count the `files` under each target the repo lists in `key`; nothing when the key is absent."""
        value = self._table.get(key)
        return self.targets(value if isinstance(value, list) else (), files, match)

    def targets(self, names: Iterable[str], files: Collection[str], match: Callable[[str, str], bool]) -> ScanGuard:
        """Count the `files` under each named target; a target counted twice keeps its larger count."""
        for name in names:
            self._counts[name] = max(self._counts.get(name, 0), sum(match(f, name) for f in files))
        return self

    def check(self, files: Collection[str]) -> None:
        """Print the counts; exit 4 when a target matched nothing and is not declared so."""
        allowed = self._allowed()
        stale = sorted(set(allowed) - set(self._counts) - {WHOLE_SCAN})
        if stale:
            _stop(f"{self._label}: CONFIG ERROR: [{self._table_name}] {MAY_BE_EMPTY} names no scan target: "
                  f"{', '.join(stale)} (targets here: {', '.join([WHOLE_SCAN, *self._counts])})", EXIT_CONFIG)
        each = ", ".join(f"{name}: {n}" for name, n in self._counts.items())
        print(f"{self._label}: scanned {len(files)} file(s)" + (f" ({each})" if each else ""))
        # The repo's own targets name an empty scan better than the whole does, so the whole speaks only without one.
        empty = [name for name, n in self._counts.items() if not n] or ([] if files else [WHOLE_SCAN])
        for name in empty:
            if name in allowed:
                print(f"{self._label}: {self._named(name)} matched no files, declared {MAY_BE_EMPTY}: {allowed[name]}")
        blocked = [self._named(name) for name in empty if name not in allowed]
        if blocked:
            _stop(
                f"{self._label}: EMPTY_SCAN: {', '.join(blocked)} matched no files, so nothing there was checked\n"
                f"  Point the target at the folder the files moved to, or, when it may be empty, say why: "
                f'{MAY_BE_EMPTY} = {{ "<target>" = "<reason>" }} in [{self._table_name}]', EXIT_EMPTY_SCAN)

    @staticmethod
    def _named(name: str) -> str:
        return f'the whole scan ("{WHOLE_SCAN}")' if name == WHOLE_SCAN else f'scan target "{name}"'

    def _allowed(self) -> dict[str, str]:
        value = self._table.get(MAY_BE_EMPTY, {})
        if not isinstance(value, dict) or not all(isinstance(v, str) and v.strip() for v in value.values()):
            _stop(f"{self._label}: CONFIG ERROR: [{self._table_name}] {MAY_BE_EMPTY} must map a scan target "
                  "to the reason it may match no files", EXIT_CONFIG)
        return {str(name): str(why).strip() for name, why in value.items()}
