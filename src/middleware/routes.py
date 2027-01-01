"""Which paths skip auth, and which are terminal-grade (Tailscale, passkey)."""

from __future__ import annotations

from typing import Callable, Optional, Tuple

AUTH_EXEMPT_PREFIXES = ("/static/", "/healthz")
# /push-sw.js is the push service worker: public code with no secret in it,
# fetched by the browser on its own, where no bearer header rides along.
AUTH_EXEMPT_EXACT = frozenset({"/", "/healthz", "/api/login", "/push-sw.js"})


def is_webhook_hook_path(path: str) -> bool:
    """``POST /api/jobs/<id>/hook`` authenticates itself via the
    job's provider-specific signature, never the bearer token — an external
    service (GitHub, Stripe, …) can't carry it, and the whole point is a URL
    that's safe to hand to a third party in plaintext.
    """
    return path.startswith("/api/jobs/") and path.endswith("/hook")

# Gated-endpoint inventory driving terminal_guard_level, as a table of
# ``(predicate, level, comment)`` instead of an accreting if-chain (one check
# per feature/issue number) — a new gated endpoint is one row here, and the
# full inventory stays scannable in one place instead of spread across prose
# comments. Order matters only in that the first matching predicate wins;
# in practice every predicate here targets a disjoint path shape.
#
# The rule a new route is measured against: anything that spawns a
# coding session, or reads or injects terminal-grade content, is passkey-gated.
# Starting an app or a job (/api/apps, /api/jobs) is ordinary launcher work
# and stays on the bearer token.
_TerminalGuardRule = Tuple[Callable[[str], bool], str, str]

_TERMINAL_GUARD_RULES: Tuple[_TerminalGuardRule, ...] = (
    (
        lambda p: p.startswith("/api/webauthn/"),
        "tailnet",
        "WebAuthn ceremony endpoints — Tailscale-only; no passkey check (that's what they issue).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/image"),
        "passkey",
        "Coding-tab image paste into a live PTY.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/large-file"),
        "passkey",
        "Compose-bar large-file attach (#1430): writes a file of up to "
        "large_upload_max_mb into a session's project, the same reach as /image.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/restart"),
        "passkey",
        "Session Restart: stops a session and spawns a coding session on its "
        "conversation, so it is gated like every route that spawns one.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/input"),
        "passkey",
        "Board drill-down (#301): reply proxy writes into a live PTY.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and "/pending-input/" in p,
        "passkey",
        "Chat queued chip: discarding a pending message presses keys in a live "
        "PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/steer"),
        "passkey",
        "Board drawer Pause and Continue: types a fixed steer into a live PTY, "
        "the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/restart"),
        "passkey",
        "Board drawer Restart: stops a chief lane and spawns a coding session "
        "resuming its conversation.",
    ),
    (
        lambda p: p.startswith("/api/board/sessions/") and p.endswith("/exchange"),
        "passkey",
        "Board drill-down (#301): last-exchange surfaces transcript text (terminal-grade content).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript"),
        "passkey",
        "Coding-tab transcript view (#953): the whole conversation, terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/folder-trust"),
        "passkey",
        "Board folder-trust tap: types the digit that answers Copilot's trust "
        "dialog into a live PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/compact-and-quit"),
        "passkey",
        "Session menu Compact and quit: types /compact into a live PTY, then stops the session.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/permission"),
        "passkey",
        "Board permission card: types Allow or Deny into Copilot's tool-permission "
        "dialog in a live PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/plan-review"),
        "passkey",
        "Board plan card: types Approve or a Suggest-changes note into Copilot's "
        "plan dialog in a live PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/answer"),
        "passkey",
        "Chat question card: types an answer into Copilot's ask_user form in a "
        "live PTY, the same write power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/model"),
        "passkey",
        "Chat model chip: types `/model <id>` into a live PTY, the same write "
        "power as /input.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/context"),
        "passkey",
        "Overlay context ring: reads a live terminal screen: terminal-grade "
        "content, however small the answer.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/entry"),
        "passkey",
        "Coding-tab transcript copy (#985): one turn's uncapped text — the same "
        "sensitivity as /transcript above, and a distinct row because it does not "
        "end with '/transcript' so the rule above does not already cover it.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/transcript/diff"),
        "passkey",
        "Chat per-step diffs (#1349): one edit's whole diff out of the transcript, "
        "fetched on demand: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files"),
        "passkey",
        "Session Changed files (#1349): every file a session edited, with counts, "
        "folded from the transcript: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/links"),
        "passkey",
        "Session Links: every URL a session's transcript mentioned, "
        "credential-looking query strings removed: the transcript's own sensitivity.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/subagents"),
        "passkey",
        "Session Sub-agents (#1557): the sub-agents a session launched and one's own "
        "prompt, steps and replies, read from its transcript: terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/background-tasks"),
        "passkey",
        "Session Background tasks (#1955): what a session launched in the background "
        "and a task's output tail, read from its own transcript and task files: "
        "terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/diff"),
        "passkey",
        "Session Changed files (#1349): one file's edits out of the transcript — "
        "a distinct row, since it does not end with '/changed-files'.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/content"),
        "passkey",
        "Changed files' File view (#1689): one changed file's text off the disk, "
        "jailed to the session's own edited set: terminal-grade content.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and "/repo-changes" in p,
        "passkey",
        "Session repo diff: the session checkout's git working tree and one file's "
        "diff, read-only: the repo's own contents, as sensitive as the transcript.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/changes/") and p.endswith("/discard"),
        "passkey",
        "Show changes' discard: throws away working-tree edits and moves files to the "
        "Recycle Bin, an owner-only write.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and p.endswith("/changed-files/open"),
        "passkey",
        "Changed files' Open on PC (#1689): opens a changed file in the PC's editor. "
        "The route itself also refuses anyone but the PC (403).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and (
            p.endswith(("/files/probe", "/files/raw", "/files/folder")) or "/files/folder/" in p
        ),
        "passkey",
        "Chat file chips: whether a file a reply names may be shown, its bytes, "
        "and the folder view's listing and reads, from disk through the outbox's "
        "guards: the transcript's own sensitivity. Opening a folder on the PC "
        "also refuses anyone but the PC (403).",
    ),
    (
        lambda p: p.startswith("/api/claude-code/sessions/") and (
            p.endswith("/outbox") or "/outbox/" in p
        ),
        "passkey",
        "Chat sent files (#1530): a session's outbox list and one file's bytes. "
        "The POST that fills it is loopback-only in its handler, so this row "
        "only ever admits the phone to read.",
    ),
    (
        lambda p: p.startswith("/api/jobs/") and "/runs/" in p and (
            p.endswith("/outbox") or "/outbox/" in p
        ),
        "passkey",
        "Job sent files: a run's outbox list and one file's bytes, the session "
        "outbox's sensitivity. The POST that fills it is loopback-only in its "
        "handler, so this row only ever admits the phone to read.",
    ),
    (
        lambda p: p.startswith("/api/board/proof/"),
        "passkey",
        "Board Done proof chip: a merged UI PR's walkthrough, real-app screenshots "
        "read from the machine-local store: the transcript's own sensitivity; "
        "and the owner's Looks fine on the proof judge's doubt. The lane's "
        "on-demand judge is loopback-only in its handler.",
    ),
    (
        lambda p: p.startswith("/api/claude-code/resolve-conversation/"),
        "passkey",
        "The #resume/<id> deep link: names the live session running a conversation "
        "and the project it belongs to, the first step of opening that session.",
    ),
    (
        lambda p: p == "/api/board/issues/start",
        "passkey",
        "Board drill-down (#301): issue-start spawns a coding session.",
    ),
    (
        lambda p: p.startswith("/api/board/playbooks/"),
        "passkey",
        "Board playbooks: a saved lane brief's text (scope, queue, constraints) "
        "and its save, rename, edit and delete. The list at /api/board/playbooks "
        "carries no text and stays token-only for the Board's poll.",
    ),
    (
        lambda p: p == "/api/board/answers" or p.startswith("/api/board/answers/"),
        "passkey",
        "Board answers: removes labels and posts comments on GitLab with "
        "the owner's own glab login, and types into the chief's PTY.",
    ),
    (
        lambda p: p.startswith("/api/board/questions/"),
        "passkey",
        "Board Remove question and its Undo: rewrite the plan file the chief "
        "steers by, as /chief-plan/prune does.",
    ),
    (
        lambda p: p.startswith("/api/board/worktrees/") and p.endswith(("/keep", "/remove")),
        "passkey",
        "Board leftover worktrees: Remove deletes a working tree and its "
        "uncommitted work, Keep hides it from that decision.",
    ),
    (
        lambda p: p.startswith("/api/board/chief/") or p == "/api/board/chief-plan/prune",
        "passkey",
        "Fleet chief (#245): ensure spawns + types into a PTY, settings steer "
        "it — both terminal-grade; /answered (#1487) records what the answer "
        "sheet typed into it; /chief-plan/prune (#1866) rewrites the plan "
        "file the chief steers by. Loopback (the daily job, the /chief skill) "
        "bypasses like everything else.",
    ),
    (
        lambda p: p == "/api/transcribe" or p.startswith("/api/transcribe/"),
        "passkey",
        "Voice dictation (#165/#168): the recording is as sensitive as terminal "
        "input — covers the single-shot proxy, the streamed/SSE session proxy and "
        "the takes kept on disk (/api/transcribe/recordings).",
    ),
    (
        lambda p: p in ("/api/tts/speak", "/api/tts/summarize"),
        "passkey",
        "Read-aloud hub TTS (#203/#206) + summarize-&-read (#210): both POST the "
        "agent's last reply — terminal content. /api/tts/health stays token-only "
        "so the SPA can decide button visibility even off-tailnet.",
    ),
    (
        lambda p: p.startswith("/api/documents/"),
        "passkey",
        "Settings > Documents: one document's text, read off the fleet's repos "
        "(the fleet guide, the decision register), which describe the home "
        "stack's internals. The list at /api/documents carries titles and times "
        "only and stays token-gated, so Settings can draw it without a passkey.",
    ),
    (
        lambda p: p == "/api/diagnostics" or p.startswith("/api/diagnostics/"),
        "passkey",
        "Settings > Diagnostics: saving and downloading the redacted log bundle, "
        "which carries session lifecycle and chief mailbox traffic.",
    ),
    (
        lambda p: p.startswith("/api/team-mirror/"),
        "passkey",
        "Team Mirror: saving a link, testing access, the preview, the pull of "
        "the app folder and the publish, which pushes to a team repo with this computer's git "
        "sign-in. The list at /api/team-mirror and one row's check at "
        "/api/team-mirror-status/ stay token-gated so the Coding card can "
        "draw its rows without a passkey.",
    ),
    (
        lambda p: p.startswith("/api/package-sync/"),
        "passkey",
        "Package sync: a run commits a pin, installs it, runs each repo's gate and "
        "pushes or merges with this computer's git sign-in, and a publish pushes release "
        "tags and files to the second git host. The list at /api/package-sync, the count at "
        "/api/package-sync-progress and the check at /api/package-sync-releases stay "
        "token-gated so the Code card can draw its rows and counter without a passkey.",
    ),
    (
        lambda p: p == "/api/team-os/file" or p.startswith("/api/team-os/file/"),
        "passkey",
        "Team OS private-content browser: file read, delete and rename surface "
        "the team-os checkout's private knowledge. The skills list stays token-gated.",
    ),
    (
        lambda p: (
            p == "/api/team-os/recap/launch" or
            (p.startswith("/api/team-os/skills/") and p.endswith("/launch")
             and p.count("/") == 5) or
            # /api/team-os/sources/{source}/skills/{id}/launch
            (p.startswith("/api/team-os/sources/") and p.endswith("/launch")
             and p.count("/") == 7)
        ),
        "passkey",
        "Team OS skill launch (first-source and per-source) and weekly-recap "
        "launch: each spawns a Copilot session, so they are terminal-grade like "
        "/api/board/issues/start. The Team OS tab sends X-Terminal-Token on all.",
    ),
    (
        lambda p: p.startswith("/api/team-os/sources/") and (
            p.endswith("/conversations") or p.endswith("/conversations/resume")
            or p.endswith("/conversations/pin") or p.endswith("/conversations/rename")
        ),
        "passkey",
        "Team OS conversation history: the list holds the text of past conversations, "
        "the resume spawns a Copilot session and the pin and rename write, so all are terminal-grade like the "
        "file reads and launches above.",
    ),
    (
        lambda p: p.startswith("/api/team-os/skills/") and p.endswith("/files"),
        "passkey",
        "Team OS per-skill file tree: same sensitivity as the file endpoint above.",
    ),
    (
        lambda p: p.startswith("/api/screen/"),
        "passkey",
        "Screen view (#1520): the PC's desktop, live — whatever is on screen, "
        "terminals included, so terminal-grade. The /api/screen/ws stream is "
        "a WebSocket this middleware never sees; desktop_screen.screen_ws "
        "re-applies these legs inline.",
    ),
    (
        lambda p: p.startswith("/api/ports/") and p.endswith("/kill"),
        "tailnet",
        "Listener kill (#1002): force-kills whatever process owns the port, "
        "including :8466 and every live PTY under it — the same blast radius "
        "as the rows above, so it carries the same reachability requirement. "
        "No passkey — /api/ports/probe stays token-only so the Apps tab can "
        "still render the listeners panel off-tailnet.",
    ),
    (
        lambda p: p.startswith("/api/web-push/"),
        "passkey",
        "Settings › Notifications: subscribing a device decides where Board events "
        "go, so it carries the passkey of the other private routes. "
        "GET /api/web-push (the public key) stays token-only.",
    ),
)


def terminal_guard_level(path: str) -> Optional[str]:
    """Classify a request path's terminal-gating requirement.

    ``"passkey"`` — Tailscale-only **and** a valid passkey terminal token.
    ``"tailnet"`` — Tailscale-only (the WebAuthn ceremony endpoints).
    ``None``      — not a terminal endpoint; normal bearer-token rules apply.

    Driven by :data:`_TERMINAL_GUARD_RULES`.
    """
    for predicate, level, _comment in _TERMINAL_GUARD_RULES:
        if predicate(path):
            return level
    return None
