"""Read the fleet chief's plan file for the Board's "Chief's plan" card.

The chief records its lanes, its queue and what waits on the owner in
``chief-plan.json`` in the Copilot state folder (format v1, written only through
the ``chief_ops.py plan`` helper under ``copilot/``). This module is the app's reader,
and it is tolerant by contract: unknown fields are dropped, a missing file or
a plan with no rows, lanes or questions is ``empty``, and anything it cannot trust is ``unreadable`` —
never an exception, never an error toast. Status values pass through
unvalidated; the card shows an unknown one as a neutral chip.

A ``waiting_on_owner`` item is one of the chief's questions for the Board's
answer sheet. Beyond v1's ``text`` and ``ref`` it may carry the
additive fields ``id``, ``repo``, ``question``, ``detail``, ``recommendation``,
``options``, ``multi`` and ``asked_at`` (a ``YYYY-MM-DD`` date, blank when
absent or malformed so no date is invented). A field of the wrong type is
dropped on its own, never failing the item, and an old text-only item reads as a free-text
question. A ``ref`` shaped ``repo#N`` (or ``#N`` beside a ``repo``) gains a
``ref_url`` on the configured GitLab host and group (:func:`ref_linker`); any
other ref stays plain text.
Queue rows gain a ``ref_url`` the same way, and lanes from their ``item``: the card's rows open that issue on a tap.

The Board shows only the configured GitLab group's work: given a membership
check, a lane, queue row or question of a repo outside the group is left out,
and one whose membership is not established stays with ``group_unknown`` and,
when the check says why, ``group_unknown_why``. A row
that names no repo is fleet-wide and always stays. When a question is left out,
the others carry ``position``, their place in the chief's file, so an id-less
one keeps its answer key.

Lane and queue rows may carry an optional ``model`` (a Copilot model id or ``default``). It passes through unvalidated for the card's quiet text; anything but
a string reads as blank. A queue row may also carry ``trigger`` (``label`` | ``ci`` |
``schedule``), the event that queued it without anyone asking, read the same way.
So are a held row's ``reason`` (why), ``clears`` (the condition that releases it)
and ``live`` (that condition's state as of the last plan write, starting with
``unknown`` when it could not be read). A ``queued`` row whose ``brief`` is
blank or not a string carries ``no_brief: true``, unless drain queued it: drain
briefs its own rows at dispatch.

Finished rows (merged or closed) are read as ``history``, never as ``queue``. A
file no writer has touched since the split still holds them in ``queue``, so the
row's status decides, not the list it sits in.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)
from urllib.parse import urlsplit

from src._json_io import read_json_or
from src.chief.planning.queue_status import FINISHED, QueueStatus, queue_status
from src.clients import gitlab
from src.clients.glab_signin import host_name

logger = logging.getLogger(__name__)

SUPPORTED_VERSION = 1

_LANE_FIELDS = ("repo", "session", "item", "status", "model")
_QUEUE_FIELDS = (
    "repo", "ref", "title", "status", "note", "model", "trigger", "reason", "clears", "live", "brief",
)
# What the backlog buckets read off a queue row: the card above has no use
# for why a row is parked or what it waits for.
_INDEX_QUEUE_FIELDS = ("repo", "ref", "status", "kind", "blocked_by", "after")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_WAITING_FIELDS = ("text", "ref", "repo", "detail", "recommendation")
# Read only when the chief wrote a string: a number here is a wrong type, not
# a label to show.
_STRING_ONLY_FIELDS = frozenset({"model", "trigger", "reason", "clears", "live", "brief"})
# `copilot/skills/_lib/chief/drain.py` keeps the refs it queued here, beside the plan.
_DRAIN_LEDGER = "chief-drain.json"
MAX_OPTIONS = 4
# ``repo -> True / False / why not established (a str, or None)``: gitlab.membership.
Membership = Callable[[str], Union[bool, str, None]]
_REF = re.compile(r"^([A-Za-z0-9._-]*)#(\d+)$")


def _text(value: Any) -> str:
    """A field as one line of text; anything that isn't a scalar is blank."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return " ".join(str(value).split())


def _field(entry: Mapping[str, Any], name: str) -> str:
    """One row field as text; a string-only field of any other type is blank."""
    value = entry.get(name)
    if name in _STRING_ONLY_FIELDS and not isinstance(value, str):
        return ""
    return _text(value)


def _rows(value: Any, fields: Sequence[str]) -> List[Dict[str, str]]:
    """The dict entries of a list, each cut down to ``fields``."""
    if not isinstance(value, list):
        return []
    return [
        {name: _field(entry, name) for name in fields}
        for entry in value
        if isinstance(entry, Mapping)
    ]


def _drain_refs(plan_path: Path) -> Set[str]:
    """The lowercased ``repo#N`` refs drain queued. An unreadable ledger names
    none: drain cannot run on it either, so no brief-less row would start."""
    doc = read_json_or(plan_path.with_name(_DRAIN_LEDGER), {}, "drain ledger", expect=dict)
    refs = doc.get("refs")
    return {ref.lower() for ref in refs} if isinstance(refs, dict) else set()


def _mark_briefless(rows: List[Dict[str, Any]], plan_path: Path) -> None:
    """Flag each ``queued`` row nothing can start for want of a brief. The
    brief is a path on this machine, so it is not passed on."""
    briefless = [
        row for row in rows
        if not row.pop("brief") and queue_status(row) is QueueStatus.QUEUED
    ]
    if not briefless:
        return
    drain = _drain_refs(plan_path)
    for row in briefless:
        if f"{row['repo']}{row['ref']}".lower() not in drain:
            row["no_brief"] = True


def _in_group(
    rows: List[Dict[str, Any]], ref_field: str, member_of: Optional[Membership]
) -> List[Dict[str, Any]]:
    """``rows`` less those of a repo outside the group; unknown ones are marked.

    The repo is the one in a ``repo#N`` ref, else the row's own ``repo``.
    """
    if member_of is None:
        return rows
    kept: List[Dict[str, Any]] = []
    for row in rows:
        match = _REF.match(row.get(ref_field, ""))
        repo = (match.group(1) if match else "") or row.get("repo", "")
        member = member_of(repo) if repo else True
        if member is False:
            continue
        if member is not True:
            row["group_unknown"] = True
            if member:
                row["group_unknown_why"] = member
        kept.append(row)
    return kept


def _questions_in_group(
    items: List[Dict[str, Any]], member_of: Optional[Membership]
) -> List[Dict[str, Any]]:
    """:func:`_in_group` for the waiting list, whose items are keyed by position."""
    for position, item in enumerate(items):
        item["position"] = position
    kept = _in_group(items, "ref", member_of)
    if len(kept) == len(items):
        for item in kept:
            del item["position"]
    return kept


def _options(value: Any) -> List[Dict[str, Any]]:
    """An item's choices: the first :data:`MAX_OPTIONS` entries with a label."""
    if not isinstance(value, list):
        return []
    options = [
        {
            "label": _text(entry.get("label")),
            "description": _text(entry.get("description")),
            "recommended": entry.get("recommended") is True,
        }
        for entry in value
        if isinstance(entry, Mapping) and _text(entry.get("label"))
    ]
    return options[:MAX_OPTIONS]


def ref_linker(owner: str, host: str = "") -> Callable[[str, str], str]:
    """``(ref, repo) -> link`` for one read: the GitLab link of a ``repo#N`` ref
    under group ``owner`` on ``host`` (empty is gitlab.com), or ``""``.

    The issue's own ``web_url`` wins when the cached Board read holds it, since
    it knows a project in a subgroup. A URL on another host or group (read
    before a settings change), or two cached projects of one name, leave the
    built link.
    """
    group = owner.strip().strip("/")
    netloc = host_name(host)
    snap = gitlab.snapshot()
    known: Dict[Tuple[str, str], Set[str]] = {}
    for row in [*snap["issues"], *snap["records"], *snap["done"]]:
        url = str(row.get("url") or "")
        parts = urlsplit(url)
        if parts.netloc.lower() == netloc and parts.path.lower().startswith(f"/{group.lower()}/"):
            known.setdefault((str(row.get("repo")), str(row.get("number"))), set()).add(url)

    def link(ref: str, repo: str) -> str:
        match = _REF.match(ref)
        repo = (match.group(1) or repo) if match else ""
        if not (match and repo and group):
            return ""
        urls = known.get((repo, match.group(2)), set())
        if len(urls) == 1:
            return next(iter(urls))
        return f"https://{netloc}/{group}/{repo}/-/issues/{match.group(2)}"

    return link


def _waiting(value: Any, link: Callable[[str, str], str]) -> List[Dict[str, Any]]:
    """The questions waiting on the owner, each read field by field.

    ``question`` falls back to ``text``, so an old item still has a line to
    ask. A missing ``id`` stays blank: the sheet keys that item on its
    position, and the message it sends quotes only ids the chief wrote.
    """
    if not isinstance(value, list):
        return []
    items: List[Dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            continue
        item: Dict[str, Any] = {name: _text(entry.get(name)) for name in _WAITING_FIELDS}
        item["id"] = _text(entry.get("id"))
        asked_at = _text(entry.get("asked_at"))
        item["asked_at"] = asked_at if _DATE.fullmatch(asked_at) else ""
        item["question"] = _text(entry.get("question")) or item["text"]
        # When this asking was written: tells a re-asked question from the answered one.
        if _text(entry.get("asked_ts")):
            item["asked_ts"] = _text(entry.get("asked_ts"))
        item["options"] = _options(entry.get("options"))
        item["multi"] = entry.get("multi") is True
        item["ref_url"] = link(item["ref"], item["repo"])
        items.append(item)
    return items


def _current_names(data: Dict[str, Any]) -> Dict[str, Any]:
    """An older file names the waiting list and status after the owner
    (``waiting_on_<name>``, ``waiting-<name>``): read both under today's names."""
    if "waiting_on_owner" not in data:
        for key in [k for k in data if re.fullmatch(r"waiting_on_[a-z]+", k)][:1]:
            data["waiting_on_owner"] = data[key]
    queue = data.get("queue")
    for row in queue if isinstance(queue, list) else []:
        if isinstance(row, dict) and re.fullmatch(r"waiting-[a-z]+", str(row.get("status"))):
            row["status"] = QueueStatus.WAITING_OWNER.value
    return data


def _split_finished(data: Dict[str, Any]) -> Dict[str, Any]:
    """The plan with its finished rows in ``history`` and every other row in ``queue``."""
    listed = [
        row for name in ("history", "queue")
        for row in (data[name] if isinstance(data.get(name), list) else [])
        if isinstance(row, dict)
    ]
    data["history"] = [row for row in listed if queue_status(row) in FINISHED]
    data["queue"] = [row for row in listed if queue_status(row) not in FINISHED]
    return data


def _load_plan(path: Path) -> Dict[str, Any] | str:
    """The plan document as a dict, or the state ``"empty"`` / ``"unreadable"``.

    ``empty`` is no file; ``unreadable`` is a file that can't be read, isn't
    JSON, isn't an object, or names a version other than
    :data:`SUPPORTED_VERSION`.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "empty"
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("⚠️ chief plan unreadable: %s", exc.__class__.__name__)
        return "unreadable"
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("⚠️ chief plan is not valid JSON")
        return "unreadable"
    if not isinstance(data, dict) or data.get("version") != SUPPORTED_VERSION:
        logger.warning("⚠️ chief plan has an unsupported shape or version")
        return "unreadable"
    return _split_finished(_current_names(data))


def read_chief_plan(
    path: Path, github_owner: str = "", gitlab_host: str = "",
    member_of: Optional[Membership] = None,
) -> Dict[str, Any]:
    """The plan as ``{"state": "ok", ...}``, or ``{"state": "empty"}`` /
    ``{"state": "unreadable"}``. ``github_owner`` and ``gitlab_host`` resolve
    question, queue-row and lane refs to links; without an owner they stay
    plain text. ``member_of`` limits the plan to the group's repos.

    ``empty``: no file, or no queue rows, finished rows, lanes or questions. ``unreadable``: see
    :func:`_load_plan`.
    """
    data = _load_plan(path)
    if isinstance(data, str):
        return {"state": data}
    queue = _in_group(_rows(data.get("queue"), _QUEUE_FIELDS), "ref", member_of)
    history = _in_group(_rows(data.get("history"), _QUEUE_FIELDS), "ref", member_of)
    lanes = _in_group(_rows(data.get("lanes"), _LANE_FIELDS), "item", member_of)
    link = ref_linker(github_owner, gitlab_host)
    waiting = _questions_in_group(_waiting(data.get("waiting_on_owner"), link), member_of)
    # A chief with nothing queued is exactly when it asks what to work on, so
    # a question or a lane alone keeps the plan readable.
    if not (queue or history or lanes or waiting):
        return {"state": "empty"}
    _mark_briefless([*queue, *history], path)
    for row in [*queue, *history]:
        row["ref_url"] = link(row["ref"], row["repo"])
    for lane in lanes:
        lane["ref_url"] = link(lane["item"], lane["repo"])
    return {
        "state": "ok",
        "updated_at": _text(data.get("updated_at")),
        "lanes": lanes,
        "queue": queue,
        "history": history,
        "waiting_on_owner": waiting,
    }


def read_plan_index(path: Path, member_of: Optional[Membership] = None) -> Dict[str, Any]:
    """The plan's lanes, queue and question refs for the backlog buckets.

    Unlike :func:`read_chief_plan` it never reports ``empty``: an empty plan
    is ``ok`` with empty lists. ``state`` is ``ok``
    (a readable plan, missing file included: no plan is a known answer),
    or ``unreadable``, which the buckets show as unknown. ``member_of`` limits
    it to the group's repos, as :func:`read_chief_plan` does.
    """
    data = _load_plan(path)
    if data == "unreadable":
        return {"state": "unreadable", "lanes": [], "queue": [], "waiting": []}
    if isinstance(data, str):
        return {"state": "ok", "lanes": [], "queue": [], "waiting": []}
    return {
        "state": "ok",
        "lanes": _in_group(_rows(data.get("lanes"), _LANE_FIELDS), "item", member_of),
        "queue": _in_group(_rows(data.get("queue"), _INDEX_QUEUE_FIELDS), "ref", member_of),
        "waiting": _in_group(_rows(data.get("waiting_on_owner"), ("ref", "repo")), "ref", member_of),
    }
