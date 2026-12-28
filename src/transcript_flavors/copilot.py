"""GitHub Copilot CLI ``events.jsonl`` line grammar."""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from src.transcript_flavors import _shared, ask_user_question
from src.transcript_flavors._shared import (
    NO_CAP,
    SYSTEM_TEXT_CAP,
    THINKING_TEXT_CAP,
    Entry,
    Line,
    _attach_result,
    _entry,
    _loads,
    _text_entry,
    _tool_action,
    _tool_description,
    _tool_summary,
    _with_action,
)
from src.transcript_flavors.apply_patch import _PATCH_FAILED, parse_apply_patch

# Copilot's own bookkeeping event families, none of which carry conversation
# the reader should render. `model.*` is the worst of them: `model.message`,
# `model.response` and `model.messages_snapshot` each re-serialise the whole
# conversation so far, so a reader keying on a nested "content" anywhere
# would multiply every turn. Listed here for the docstring's sake —
# `copilot_entries` matches on the exact types it wants and drops the rest,
# which is what keeps a newly-added event family from ever being rendered.
_COPILOT_PLUMBING = (
    "model.", "hook.", "assistant.turn_", "session.", "system.message",
)


def _copilot_result_text(result: Any) -> str:
    """The text of a ``tool.execution_complete`` result.

    ``result`` is a dict of ``content`` (+ an optional ``detailedContent``)
    on 25 of 27 completions on this box, and ``content``-only on the other
    two. The two fields are **different views, not a short/long pair** — on
    the three completions where they differ, ``content`` held a file's
    numbered text while ``detailedContent`` held a diff of it, and on one of
    them ``content`` was the longer. So ``content`` — what the model itself
    was given — is the card's text, and ``detailedContent`` is only a
    fallback for a record lacking it. A string result is used as-is; a
    non-textual one becomes a placeholder rather than a dump of its repr.
    """
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("content", "detailedContent"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value
        return "[non-text result]" if result else ""
    if result is None:
        return ""
    return "[non-text result]"


def _copilot_outcome(data: Dict[str, Any]) -> Tuple[str, bool]:
    """A ``tool.execution_complete``'s card text and whether it failed.

    Copilot has **two** outcome fields, at two different levels, and only
    both together cover a failure:

    * ``success`` is about the *tool*. Measured: a ``view`` of a missing
      path writes ``success: false`` with an ``error`` object
      (``{"message": "Path does not exist", "code": "failure"}``) and
      **no** ``result`` key at all — so the reader has to take its card
      text from ``error.message``, or the failed call renders blank.
    * ``shellExecution.exitCode`` is about the *command*. A shell call whose
      command exits non-zero still reports ``success: true`` (measured:
      ``git rev-parse --short NO_SUCH_REF_xyz`` → ``success: true``,
      ``shellExecution: {"exitCode": 1}``), so the tool-level flag alone
      would read that as a clean run.

    The gap that keeps this flavour ``partial`` rather than ``reported``:
    only 2 of 27 completions in the on-disk corpus carry ``shellExecution``
    at all, so a shell call without it leaves its command's exit
    **unrecorded** — the harness's own trailing
    ``<shellId: N completed with exit code 1>`` footer is the only trace,
    and reading an outcome out of result prose is a rule no reader here
    makes (see :data:`src.session_view.reading.transcript.FLAVORS`).
    """
    error = data.get("error")
    if data.get("success") is False:
        message = ""
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
        elif isinstance(error, str):
            message = error.strip()
        return (message or _copilot_result_text(data.get("result"))
                or "[tool failed, no message]"), True
    shell = data.get("shellExecution")
    code = shell.get("exitCode") if isinstance(shell, dict) else None
    failed = isinstance(code, int) and not isinstance(code, bool) and code != 0
    return _copilot_result_text(data.get("result")), failed


#: The main agent's tool that launches a sub-agent (CLI 1.0.129).
SUBAGENT_LAUNCH_TOOL = "task"


def event_owner(obj: Dict[str, Any]) -> str:
    """The sub-agent an event belongs to, or ``""`` for the main agent.

    Measured on CLI 1.0.129: every event a sub-agent writes (its prompt, its
    replies, its tool calls) carries a top-level ``agentId``, and the main
    agent's carry none. ``data.parentToolCallId`` (the launching call's id)
    is the older marker and is still on a sub-agent's ``assistant.turn_*``, so
    it stands in when ``agentId`` is absent. The ``subagent.*`` lifecycle
    events also carry ``agentId`` but are the main session's record of the
    sub-agent, not its own words.
    """
    if str(obj.get("type") or "").startswith("subagent."):
        return ""
    agent = obj.get("agentId")
    if isinstance(agent, str) and agent:
        return agent
    data = obj.get("data")
    parent = data.get("parentToolCallId") if isinstance(data, dict) else None
    return parent if isinstance(parent, str) and parent else ""


def copilot_entries(
    lines: List[Line], *, uncapped: bool = False, only: Optional[FrozenSet[str]] = None,
) -> List[Entry]:
    """Typed entries from a GitHub Copilot CLI ``events.jsonl``, in file order.

    One self-contained JSON event per line — ``{"type", "data", "id",
    "parentId", "timestamp"}`` — so no entry ever needs a neighbouring line
    (:func:`copilot_line_key`) and a line yields at most one turn, which is
    what :func:`src.session_view.reading.transcript.entry_full_text` resolves against.
    Measured on a session launched through the launcher's own API,
    plus the 37 event logs already on disk:

    * A typed prompt is ``user.message``'s ``data.content``. Its sibling
      ``transformedContent`` is the same text wrapped in a
      ``<current_datetime>`` block the model sees and the user never typed,
      so it is not what a card shows.
    * ``assistant.message`` carries ``data.content`` **and**, when the model
      called a tool, ``data.toolRequests``. The tool call is deliberately
      **not** taken from there: the following ``tool.execution_start`` line
      carries the same call with its real arguments, and emitting both would
      double every tool card. A tool-calling message usually has no
      ``content`` at all (5 of 5 in the capture) but may carry narration;
      either way its text is emitted at its own offset and the call comes
      from a *later* line, so a reply can never be hoisted above the call
      that produced it.
    * **Call and result pair by an exact id** — ``data.toolCallId`` on both
      ``tool.execution_start`` and ``tool.execution_complete`` — so there is
      no positional guessing. A result whose
      call fell off the page stands alone.
    * A ``task_complete`` call's ``arguments.summary`` is the agent's reply
      to the user (autopilot's turn-end), so it is an ``assistant`` entry at
      the call's offset and neither the call nor its result gets a tool row.
    * ``apply_patch`` (the edit tool GPT-family models get) takes the patch
      text itself as ``arguments``; each file section becomes its own step
      after the call, sharing the call's result.
    * An ``ask_user`` call carries its form as ``ask`` and its id as
      ``call_id``, so Chat draws a question card. How it ended rides on the
      result as ``ask_outcome``, and the picks as ``ask_answers``, read from
      the ``human_response.recorded`` line Copilot writes just before it
      (:mod:`src.transcript_flavors.ask_user_question`). A sub-agent's own call stays a tool row
      (:func:`_own_entries`).
    * ``data.reasoningText`` is readable thinking and folds as ``thinking``
      (14 of 68 assistant messages here). Its neighbours
      ``reasoningOpaque``, ``encryptedContent`` and ``reasoningBlocks``
      (52, 44 and 7 of them) are **encrypted provider blobs** and are never
      read — a card must not show a screenful of base64.
    * ``session.error`` folds as ``system``: it is where the launcher's
      rejected ``--model`` flag surfaces, worth seeing folded
      rather than dropping silently.
    * Everything else is plumbing (:data:`_COPILOT_PLUMBING`), dropped by
      not being matched.
    * Timestamps are ISO-8601 ``Z`` strings on the event envelope, which the
      client's ``new Date`` reads directly — no epoch conversion, so no
      1970-epoch cards.

    **This grammar is very byte-inefficient.** The capture ran 670 KB for three short turns — ~220 KB per turn, of which
    about 600 bytes was visible text. The bulk is ``model.*`` bookkeeping
    (70%) plus one ~87 KB ``system.message`` holding the whole system prompt
    (written once per session here, not per turn), and a single
    ``assistant.message`` line reaches 14 KB because of its opaque blobs.
    The paging contract absorbs this exactly as designed —
    :data:`src.session_view.reading.transcript.REQUEST_BYTE_CAP` ends a page early and hands
    back a cursor — but a Copilot page carries few turns per request, so
    "Load older" is tapped often. Nothing is
    lost, and the system prompt never reaches a card.

    Known omission: a failed tool call reads much like a successful one.
    Copilot's ``data.success`` describes whether the *tool* ran, not whether
    the command succeeded — a shell command exiting 1 is still
    ``success: true``, with the failure only in the result's own
    ``<shellId: N completed with exit code 1>`` footer. That footer is kept
    in the result text precisely because it is the only signal there is.

    * A sub-agent's events (:func:`event_owner`) carry ``sidechain: True``
      and ``subagent``; the ``task`` call that launched one, ``launch``.

    ``uncapped`` lifts the per-entry text caps, for the Board drawer's
    last-exchange read. ``only`` keeps just the events of the sub-agent those
    keys name (its ``agentId``, launching call id), as plain entries.
    """
    assistant_cap = NO_CAP if uncapped else _shared.ASSISTANT_TEXT_CAP
    user_cap = NO_CAP if uncapped else _shared.USER_TEXT_CAP
    return _entries_of(lines, assistant_cap, user_cap, only)


def _entries_of(lines: List[Line], assistant_cap: int, user_cap: int,
                only: Optional[FrozenSet[str]]) -> List[Entry]:
    """:func:`copilot_entries`' pass over the lines, oldest first."""
    entries: List[Entry] = []
    open_calls: Dict[str, Entry] = {}
    patch_steps: Dict[str, List[Entry]] = {}    # call id → the per-file steps of its patch
    ask_answers: Dict[str, Any] = {}            # call id → what the user answered its question
    for offset, raw in lines:
        obj = _loads(raw)
        if obj is None:
            continue
        owner = event_owner(obj)
        if only is not None and owner not in only:
            continue
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        start = len(entries)
        _copilot_event(entries, open_calls, patch_steps, ask_answers, obj.get("type"), data, offset,
                       obj.get("timestamp"), assistant_cap, user_cap)
        if owner:
            _own_entries(entries[start:], owner, mark=only is None)
    return entries


def _own_entries(added: List[Entry], owner: str, *, mark: bool) -> None:
    """Strip what only the main agent's entries may carry from a sub-agent's,
    and with ``mark`` tag them as its side conversation. A sub-agent's
    question is not one the owner can answer from Chat, and its own ``task``
    call is not a launch the main conversation shows."""
    for entry in added:
        entry.pop("ask", None)
        entry.pop("call_id", None)
        entry.pop("launch", None)
        if mark:
            entry["sidechain"] = True
            entry["subagent"] = owner


def _turn_last_assistant_text(entries: List[Entry]) -> Optional[str]:
    """Text of the current turn's newest assistant entry, or ``None``.

    The turn starts at the last user entry, so an identical reply to an earlier
    prompt is never mistaken for a repeat.
    """
    for entry in reversed(entries):
        if entry.get("sidechain"):
            continue
        if entry["kind"] == "user":
            return None
        if entry["kind"] == "assistant":
            return entry["text"]
    return None


def _copilot_event(
    entries: List[Entry], open_calls: Dict[str, Entry], patch_steps: Dict[str, List[Entry]],
    ask_answers: Dict[str, Any], kind: Any, data: Dict[str, Any],
    offset: int, ts: Any, assistant_cap: int, user_cap: int,
) -> None:
    """Append what one event contributes; plumbing events add nothing."""
    if kind == "user.message":
        text = str(data.get("content") or "")
        if text.strip():
            entries.append(_text_entry(
                "user", offset, ts, text, user_cap, sidechain=False))
        return

    if kind == "assistant.message":
        thinking = str(data.get("reasoningText") or "").strip()
        if thinking:
            entries.append(_text_entry(
                "thinking", offset, ts, thinking, THINKING_TEXT_CAP,
                sidechain=False))
        text = str(data.get("content") or "")
        if text.strip():
            entries.append(_text_entry(
                "assistant", offset, ts, text, assistant_cap, sidechain=False))
        return

    if kind == "tool.execution_start":
        call_id = str(data.get("toolCallId") or "")
        args = data.get("arguments")
        reply = str(args.get("summary") or "") if isinstance(args, dict) else ""
        if data.get("toolName") == "task_complete" and reply.strip():
            # Autopilot ends a turn with this call and its `summary` is the
            # reply, often the turn's only text, so it reads as a message.
            # Its own result is harness bookkeeping: a throwaway entry takes
            # the pairing so the completion emits nothing. Copilot often writes
            # the reply as an `assistant.message` and then repeats it as the
            # summary; that repeat is skipped so the reply shows once.
            summary = _text_entry(
                "assistant", offset, ts, reply, assistant_cap, sidechain=False)
            if summary["text"] != _turn_last_assistant_text(entries):
                entries.append(summary)
            if call_id:
                open_calls[call_id] = {}
            return
        entry = _with_action(_entry(
            "tool_call", offset, ts,
            name=str(data.get("toolName") or "tool"),
            summary=_tool_summary(data.get("arguments")),
            result=None, result_truncated=False, sidechain=False,
        ), _tool_action(str(data.get("toolName") or ""), data.get("arguments")), _tool_description(data.get("arguments")))
        _mark_question(entry, data, call_id)
        _mark_launch(entry, data, call_id)
        entries.append(entry)
        if call_id:
            open_calls[call_id] = entry
        siblings = _patch_siblings(data, offset, ts)
        entries.extend(siblings)
        if siblings and call_id:
            patch_steps[call_id] = siblings
        return

    if kind == "human_response.recorded":
        _record_answers(ask_answers, data)
        return

    if kind == "tool.execution_complete":
        text, failed = _copilot_outcome(data)
        question = open_calls.get(str(data.get("toolCallId") or ""))
        _attach_result(
            entries, open_calls, data.get("toolCallId"),
            text, offset, ts, False, error=failed,
        )
        _finish_question(question or entries[-1], data, ask_answers)
        _finish_patch_steps(patch_steps.pop(str(data.get("toolCallId") or ""), []), text, failed)
        return

    if kind == "session.error":
        text = str(data.get("message") or "").strip()
        if text:
            entries.append(_text_entry(
                "system", offset, ts, text, SYSTEM_TEXT_CAP,
                label=str(data.get("errorType") or "error"), sidechain=False))


def _mark_question(entry: Entry, data: Dict[str, Any], call_id: str) -> None:
    """Give an ``ask_user`` call's entry the form its question card draws."""
    if data.get("toolName") != ask_user_question.TOOL_NAME:
        return
    form = ask_user_question.form_from_arguments(data.get("arguments"))
    if form is not None and call_id:
        entry["ask"] = ask_user_question.form_for_card(form)
        entry["call_id"] = call_id


def _mark_launch(entry: Entry, data: Dict[str, Any], call_id: str) -> None:
    """Give a ``task`` call's entry what its launch line shows: the call id,
    which ``subagent.started`` names too, and the name the agent was given."""
    if data.get("toolName") != SUBAGENT_LAUNCH_TOOL or not call_id:
        return
    args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
    name = str(args.get("name") or args.get("description") or args.get("agent_type") or "sub-agent")
    entry["launch"] = {"call_id": call_id, "name": _shared._cap(name.strip(), _shared.TOOL_SUMMARY_CAP)[0]}


def _record_answers(ask_answers: Dict[str, Any], data: Dict[str, Any]) -> None:
    """Keep what the user answered: the line repeats the form, so it reads the
    same when the call itself is on an earlier page."""
    response = data.get("response")
    if not isinstance(response, dict) or response.get("responseKind") != ask_user_question.TOOL_NAME:
        return
    form = ask_user_question.form_from_arguments(response)
    if form is not None:
        ask_answers[str(data.get("toolCallId") or "")] = ask_user_question.answers_from_content(
            form, response.get("content"))


def _finish_question(entry: Entry, data: Dict[str, Any], ask_answers: Dict[str, Any]) -> None:
    """Put how a question ended on the entry that carries its result: the
    call, or the standalone result when the call is on an earlier page."""
    outcome = ask_user_question.outcome_from_result(data)
    if outcome is None:
        return
    if entry.get("kind") == "tool_call" and "ask" not in entry:
        return
    entry["ask_outcome"] = outcome
    answers = ask_answers.get(str(data.get("toolCallId") or ""))
    if outcome == "answered" and answers is not None:
        entry["ask_answers"] = answers


def _patch_siblings(data: Dict[str, Any], offset: int, ts: Any) -> List[Entry]:
    """One step per file an ``apply_patch`` call touches, after the call's own
    row. Copilot hands GPT-family models a patch tool whose ``arguments`` is
    the patch text itself (``*** Begin Patch`` ...), not an object like its
    ``create`` / ``edit`` tools, so :func:`_tool_action` reads nothing from it
    and the session's Changed files would stay empty."""
    args = data.get("arguments")
    if data.get("toolName") != "apply_patch" or not isinstance(args, str):
        return []
    return [
        _with_action(_entry(
            "tool_call", offset, ts, name="apply_patch", summary=str(a["path"]),
            result=None, result_truncated=False, sidechain=False,
        ), a)
        for a in parse_apply_patch(args)
    ]


def _finish_patch_steps(steps: List[Entry], text: str, failed: bool) -> None:
    """Give a patch's file steps the call's result. A rejected patch changed
    nothing, so its steps are errors with no diff: Copilot flags it with
    ``success: false``, and states a verification failure in the text too."""
    rejected = failed or _PATCH_FAILED in text
    for step in steps:
        step["result"], step["result_truncated"] = _shared._cap(text.strip(), _shared.TOOL_RESULT_CAP)
        if rejected:
            step["error"] = True
            step["action"].pop("diff", None)


def copilot_hook_hold(earlier: Sequence[str], line: str) -> bool:
    """Whether ``line`` is a ``user.message`` that an ``agentStop`` hook's hold
    on a turn end fed back, ``earlier`` being the lines before it in file order.

    Copilot records such a prompt like a typed one. What sets it apart is its
    own record just before (CLI 1.0.114): the hook's ``hook.end`` with
    ``decision: block`` and the prompt as ``reason``, with only ``hook.*`` lines
    between. A typed copy of the same text has no such record, and a block
    record that is not among ``earlier`` leaves the answer False.
    """
    message = _loads(line)
    if message is None or message.get("type") != "user.message":
        return False
    content = (message.get("data") or {}).get("content")
    for raw in reversed(earlier):
        if not raw.strip():
            continue
        event = _loads(raw)
        if event is None or not str(event.get("type") or "").startswith("hook."):
            return False
        data = event.get("data") or {}
        if event["type"] == "hook.end" and data.get("hookType") == "agentStop":
            output = data.get("output")
            return (isinstance(output, dict) and output.get("decision") == "block"
                    and output.get("reason") == content)
    return False


def copilot_line_key(raw: str) -> Optional[str]:
    """Copilot writes one self-contained event per line (see
    :func:`copilot_entries`), so no line ever needs another."""
    return None
