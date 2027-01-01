"""Deterministic operations helper for the lite fleet chief (Copilot CLI).

The lite counterpart of fleet-config's `chief_ops.py`: one CLI the chief calls
instead of retyping board, plan and session operations. The modules behind
each subcommand are byte-identical ports of fleet-config's `skills/_lib/chief/`
wherever the format is shared with app-launcher-lite's readers; the state they
write lives under `~/.copilot/hooks/state/` (`fleet_core/hooks_state.py`,
override `COPILOT_HOOKS_STATE_DIR`).

Every launcher call goes to app-launcher-lite on the webapp port its own
`config/config.json` sets (`lite_ports.py`; 8465 when unset; `--base-url`
overrides, loopback only), over HTTP or HTTPS, whichever that port serves
(`lite_webapp.py`); every forge read goes through `glab`.

Subcommands
-----------
  board [--json]          ~12-line Board digest (`chief/digest.py`).
  sessions [--json]       repo occupancy: the "is this repo busy" read before a dispatch;
      `OCCUPANCY=unknown` (exit 1) when the session list was not read.
  exchange <sid> [--tail N]   the last assistant text of a live session.
  issues <repo>#<N> ...   one GitLab state line per ref (`glab issue view`).
  dispatch <repo> <N> [--mode start|yolo] [--model M] [--effort E] [--brief-file F] [--owner-asked]
      Guard-railed `POST /api/board/issues/start`: `rails.refuse_dispatch`
      (occupied repo, worker cap, unconfirmed yolo) and the `needs-owner` label
      refuse before the POST (`REFUSED=...`); a spawn the launcher may still be
      running is `DISPATCH=unconfirmed`, never retried. On success it marks the
      session chief-managed and prints `DISPATCHED`, `DISPATCH_ID=`. At worker
      cap 0, `--owner-asked` starts one lane while no chief lane is live. A session list that
      was not read, or a stale Board copy (`sessions stale`), refuses at every cap.
  open <repo> [--message-file F] [--issue N] [--request-id ID] [--settle S] [--timeout T]
      A Copilot lane in a Coding project through `POST /api/apps/<id>/launch`,
      behind `dispatch`'s occupied-repo and worker-cap rails. Always marked
      chief-managed (`--issue N` records the issue), left running; a mark that could not
      be written prints `WARNING=lane not marked` and exits 1. With a message it waits
      `--settle`, sends once, and prints `OPENED session=<sid>` plus `DELIVERED` only
      when the transcript shows the message as a user turn; otherwise `STRANDED` or
      `UNKNOWN`, `SESSION_LIVE` and exit 1, never `OPENED`. Always ends with
      `LAUNCHED=`, `PROMPT_DELIVERED=` and `EXCHANGE_CONFIRMED=` (yes|no|unknown|none);
      after `OPEN=unconfirmed`, rerun with the printed `REQUEST_ID=` to resume.
  file <repo> --title T --body-file F
      Files one GitLab issue through the launcher's `POST /api/board/issues/file`
      (the Board's file button; no labels). Prints `FILED=<repo>#<N>` and `URL=`,
      `REFUSED=<reason>` for a 4xx or bad input, or `UNCONFIRMED=...` (exit 1) when
      the launcher may have filed it anyway: re-read the board, never retry blind.
  queue <repo>#<N>... [--where back|front] [--model M] [--weight W] [--after COND]
  file-queue <repo> --title T --body-file F --label TYPE --model M
             [--brief-extra F] [--where back|front|only] [--weight W] [--after COND]
      Brief, queue and place in one command (`chief/file_queue.py`). `queue` takes filed issues
      (the Board's "Queue from the Board" message); `file-queue` files the GitLab issue first,
      with its type label. Each row gets the standard brief (`chief-briefs/` in the state dir),
      `after no-lane:<repo>` and one `QUEUED=... POSITION=` line. `front` keeps the order given
      from position 1; `back` goes before the `plan tail` anchor, else to the end. A closed,
      unread, record, out-of-group or already planned ref prints `QUEUE_REFUSED=` (exit 1).
  email inbox [--limit N] | open <id> [--out-dir D] | done <id> [--keep-copy --folder P]
      The owner's Outlook Inbox through folder-explorer's service API (`chief/lite_email.py`),
      read-only apart from `done`, which archives and only on the owner's ask for that mail. Each
      verb first reads the launcher's `GET /api/email/status`; the switch off or folder-explorer
      not available prints `EMAIL=off reason=...` and exits 1. `inbox` prints `INBOX=<n>|empty`
      and one `MAIL id= date= from= attachments= subject=` line each; `open` saves the text and
      the attachments as files (`TEXT=`, `ATTACHMENT ... path=`); `done` prints `DONE=archived`,
      `DONE=refused` or, when the archive may have run, `DONE=unconfirmed`.
  chief-sid               `CHIEF_SID=<sid>|none`.
  say <sid> [--file F] [--verify]   one POST of input; `--verify` reports
      DELIVERED / PENDING / STRANDED / UNKNOWN and never resends.
  stop <sid> [--kill]     quit (or kill) a live session.
  context [<sid>]         `CONTEXT sid=<8> percent=<n>|unknown`, from the session's
      newest Copilot `session.usage_record` (inputTokens / maxPromptTokens).
  compact-due             `COMPACT_DUE` / `COMPACT_NOT_DUE` / `COMPACT_OFF` against the
      Settings threshold; `COMPACT_DUE=unknown` (exit 1) when unreadable.
  handover append "<text>" | --file F   add one timestamped block to the end of the live log
      (`HANDOVER_APPENDED=<bytes>`, or `HANDOVER_APPEND=failed reason=...` exit 1); append only.
      This is what clears `self-compact`'s stale-log refusal.
  handover-distill [--model M] [--full]   rewrite the handover log into
      `chief-handover-current.md` plus a dated archive (`HANDOVER_DISTILL=done|nothing`;
      `skipped: chief busy` exits 3); the log itself is never written, so it does not refresh it.
  self-compact | lane-compact   queue `/compact <focus>` on the caller's own
      session behind `chief/compact.py`'s refusals (`COMPACT_QUEUED`).
  mr-create <N> [--timeout S]   open the branch's merge request with `--yes` and a
      kill timeout: `MR=created url=...` or `MR=failed|timeout|unknown reason=...`.
  merge <repo>#<N> --branch B [--ask]   `glab mr merge --auto-merge`, then GitLab's
      state read back: `MERGE=merged|queued|refused|unknown`; with `--ask` a
      refusal becomes a plan question (`MERGE_ASKED=merge-<repo>-<N>`).
  verify <repo> --expect mr-open|merged [--branch B]
      `STATUS=CLEAN|DIRTY|UNKNOWN`: a clean checkout plus the lane's GitLab
      merge request open (or merged and back on the default branch).
  crosscheck <repo>#<N> [--sid S] [--why REASON]
      After `verify` printed `STATUS=UNKNOWN`: reads the issue and its closing merge request.
      `CROSSCHECK=merged` stops the lane `--sid` (when live) and marks the plan row merged with
      the verifier gap as its note; `CROSSCHECK=asked` files one Board question when the sources
      disagree or one could not be read (`ASKED=<id>`); `CROSSCHECK=not-merged` changes nothing.

  leftovers [--root DIR] [--apply] [--check PATH]   `sweep` in JSON for
      app-launcher-lite's Board (`chief/lite_leftovers.py`): session rows on stdin,
      `--apply` removes `finished` only, `--check` says what holds one tree.

  autopilot [--dry-run]   close out finished chief lanes without the chief model, then `drain`
      (`chief/autopilot.py`; the launcher's chief tick runs it behind Settings > Chief >
      Autopilot): `AUTOPILOT_EVENT ...` per worker event, `AUTOPILOT=done|dry-run ...`.

  startable [--plan-file PATH]   whether any queued plan row could start now (the launcher
      fallback wake's read): `STARTABLE=yes|no|unknown`; writes nothing.

  plan [--plan-file PATH] show|lane|drop-lane|add|set|move|remove|prune|wait|ask|unwait|tail|clear ...
      The chief's structured plan, `chief-plan.json` format v1 (`chief_plan.py`
      is its only writer; `chief/plan_cli.py` the argv). Each transition is
      journalled beside the plan file.

  note <text> [--kind K] [--ref <repo>#<N>] [--journal-file PATH]
      Append one line to `chief-journal.jsonl` for the Board's "since you
      last looked" card (`chief/journal.py`).

  inbox [--count [--older-than SECS]] [--stale-after SECS]
      Mailbox v2 reader (`chief/mailbox.py`; with Autopilot on or dry-run, worker events are
      judged by `chief/autopilot.py` first): re-offers claims unacked for
      `--stale-after` (default 900 s), then claims every pending event into
      `chief-inbox/.claimed/` and prints the batch (`INBOX=events n=N ...`, one
      block per event, then `ACK=`), or `INBOX=empty`. Nothing is deleted until
      `ack`. `--count` claims nothing and prints `PENDING=<n>`
      (`PENDING=unknown` and exit 1 when the directory can't be listed).

  ack <id> [<id> ...]
      Retires handled events. `ACKED=<n>`, plus `ACK_MISSING=<id>` and exit 1
      for an id with no file.

  doctor [--checkout PATH] [--issue-ref <repo>#<N>]
      Read-only check of this machine's chief setup (`chief/doctor.py`): the
      install, every read verb, the mailbox and doorbell, and 24 h of logs.
      One `CHECK <area>.<name>=pass|fail|unknown ...` line per fact, redacted,
      then `DOCTOR=pass|fail|unknown fails=<n> unknowns=<n>` (exit 0 on pass).

stdout carries the `KEY=value` result lines the chief acts on; breadcrumbs go to
stderr. Exit 2 with `ERROR: ...` on stderr for a refused write.
"""

from __future__ import annotations

import argparse
import http.client
import logging
import sys
import urllib.error
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chief_handover  # noqa: E402

from chief import (  # noqa: E402
    autopilot,
    doctor,
    drain,
    file_queue,
    journal,
    launcher,
    lite_commands,
    lite_compact,
    lite_crosscheck,
    lite_email,
    lite_file,
    lite_lanes,
    lite_leftovers,
    lite_merge,
    lite_open,
    lite_rerun,
    lite_sweep,
    lite_verify,
    plan_cli,
)


def build_parser() -> argparse.ArgumentParser:
    """The lite `chief_ops` parser: every subcommand this tree carries so far."""
    parser = argparse.ArgumentParser(prog="chief_ops", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    journal.add_parser(sub)
    plan_cli.add_cli(sub.add_parser("plan", help="read or change the chief's plan"))
    lite_commands.add_mailbox_parsers(sub)
    # `inbox` judges worker events for the autopilot before it claims them.
    sub.choices["inbox"].set_defaults(func=autopilot.cmd_judged_inbox)
    autopilot.add_parser(sub)
    lite_lanes.add_lane_parsers(sub)
    lite_open.add_parser(sub)
    lite_file.add_parser(sub)
    file_queue.add_parser(sub)
    lite_email.add_parser(sub)
    lite_verify.add_parser(sub)
    lite_crosscheck.add_parser(sub)
    lite_merge.add_parser(sub)
    lite_rerun.add_parser(sub)
    lite_sweep.add_parser(sub)
    lite_leftovers.add_parser(sub)
    drain.add_parsers(sub)
    lite_compact.add_compact_parsers(sub)
    chief_handover.add_parser(sub)
    doctor.add_parser(sub)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    # Breadcrumbs go to stderr, so every command's stdout format is unchanged.
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        return args.func(args)
    except (ValueError, urllib.error.URLError, TimeoutError, ConnectionResetError,
            ConnectionAbortedError, http.client.HTTPException) as exc:
        failure = launcher.transport_failure(exc)
        if failure is not None:
            print(failure[0])
            return failure[1]
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except ImportError as exc:
        # A verb whose helper this lite tree does not carry yet (e.g. `--kind owner`
        # needs owner_check): refused before anything is written.
        print(f"ERROR: not available in this checkout: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
