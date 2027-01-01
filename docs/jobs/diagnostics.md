# Diagnostics

When App Launcher Lite misbehaves on a computer you cannot sit at, its logs are the only evidence, and they are spread over several files written by several processes. **Save diagnostics** gathers a recent window of all of them into one plain-text file, redacted, so it can be read, searched or sent.

## Saving a file

- **From the phone or the PC:** Settings > Diagnostics > **Diagnostics**. Pick the window (last 15 minutes, last hour, last 3 hours) and tap **Save diagnostics**. The sheet shows how many log records were saved, the size and the path on the PC; **Download the file** then hands it to the browser. Both steps go through the passkey unlock, because the file carries session lifecycle and chief mailbox traffic.
- **From the command line**, on the PC itself, which also works when the webapp is down:

  ```
  .\.venv\Scripts\python.exe scripts/launcher.py diagnostics --minutes 60
  ```

  `--minutes` takes any whole number from 1 to 1440.

Each file lands in `webapp/diagnostics/diagnostics-<date>-<time>.txt` (gitignored with the rest of `webapp/`'s runtime state). Nothing is uploaded; old files stay until you delete them.

## Forced restarts

The same sheet lists the last 4 incidents the tray ended by [force-restarting the webapp](run-troubleshooting.md#if-the-webapp-stops-answering), newest first and short enough for one phone screenshot: the likely cause, when and how it ended, what the probes saw and for how long, and the error of the restart that failed. When the webapp did not come back, the line names what is still failing instead (process, port, PC load or network) and the saved file has the error. The list needs no passkey; it is redacted like the file. Any window that covers an incident has its dated lines in the saved file.

The tray reads the evidence at three moments: just before the self-heal restart, just before the forced one, and after the forced one when the webapp still does not answer. Each bundle holds the last 20 lines of the webapp's output (redacted, thread stacks left out), the PC's CPU and free memory, the webapp process (alive or not, CPU, memory, threads, handles), whether the port accepted a connection and `/api/version` answered and in what time, the session-host's answer and build, and the network: whether the gateway or DNS answers, whether a VPN adapter is seen and a proxy is set, never their addresses. `src/monitoring/failure_evidence.py` captures it without admin rights. The page shows none of it; the saved file has every bundle under **Forced webapp restarts**.

`src/monitoring/failure_cause.py` turns a bundle into the cause. The first line below that fits wins, and the earliest bundle that settles it names the incident:

| Cause | When |
|---|---|
| Webapp process exited | the tray's webapp process has ended; its exit code when known |
| PC busy | CPU at 90% or more, with how long it has been so |
| PC low on memory | 4% or less free |
| Process alive, stuck in a file and function | a stall dump was written during this failure |
| Port refused | nothing accepts on the webapp's port |
| Too slow | `/api/version` answered, but later than the watchdog's 1 second |
| Network down | no adapter is up, or neither the gateway nor DNS answers |
| Cause unknown | none of the above; the line says what was seen or could not be read |

A fact that could not be read is `unknown` and never counts toward a cause. A VPN whose adapter has an ordinary name reads `none seen`.

## Health light

A small mark left of the CPU reading in every tab's header says whether the launcher itself is well. Each state has its own shape as well as its colour:

| Mark | Means |
|---|---|
| Green dot | The webapp and the session host answer, and the last hour had no forced restart and no doorbell ring that failed to reach the chief. |
| Amber triangle | A forced restart, or an undelivered ring, in the last hour. |
| Red square | The webapp or the session host is not answering now. |
| Hollow ring | At least one of those facts could not be read, and none that was read is amber or red. |

The page decides the webapp's own state, because a webapp that is down cannot report it: a CPU poll (every 10 seconds) that is refused, gets no answer in 8 seconds, or gets a proxy's error page turns the mark red. An error the webapp itself sends is an answer, so it reads as unknown. The other facts come with the same poll, from `src/monitoring/launcher_health.py`: a background thread reads them only while a page asks, so the light adds no request.

Tapping it opens **Launcher health**: the last answer, the session host, the last forced restart with its likely cause, the doorbell's last hour, and a row that opens Diagnostics. The sheet opens during an outage too; what it cannot know then says Unknown.

## Lane wake trail

Below them, the sheet shows up to 7 chief-managed lanes of the window picked at the top, newest first, to answer one question from one screenshot: when a lane sat idle, was its turn end missed, or did the chief have it and leave the lane waiting? Each lane's middle line names the cause:

| Cause | Means |
|---|---|
| `A` | A turn end was not published and the lane then stayed quiet for over two minutes, longer than the reconciler takes to publish a dropped one. Nothing could wake the chief. |
| `B` | Every turn end was published and the chief handled the newest one. The time is the longest quiet after a turn end. |
| `unknown` | The logs do not settle it; the line says what is missing. |

The last line holds the lane's newest 2 turn ends. Each is `published`, `debounced` (dropped, the seconds since the last published one in brackets), `no hook line` (the reconciler published it because no hook had), `not written` (the hook could not tell whether the lane was the chief's) or `unknown` (a stamp with no log line). A published one says whether a doorbell ring followed and whether the chief claimed and handled it. A failed ring says why in brackets, for example `the session host refused the call; the session host is older than the webapp: restart it`. **no ring** says in brackets what held it, for example `chief read as working`, `composer dirty` or `chief status unknown, its screen not at an empty prompt`; with nothing in brackets the log names no reason. **Launcher health** shows the same reason for the last failed ring.

The first line says when the trail was built, by the PC's clock, and the window it covers; changing the window rebuilds it. A lane with nothing logged in the window is left out, so one idle for longer than the window does not show: pick a longer one. With no lane at all it says **No lane turns in this window**. When the read fails, it says whether the launcher did not answer or returned an error, and when this page last read the trail.

`src/chief/lanes/wake_trail.py` reads `chief-decisions.log`, `chief-events.log`, `chief-doorbell.log`, the mailbox stamps and `chief-managed.json`, and writes nothing. It reads the last 24 hours whatever the window, so a lane keeps its name and a turn end published just after the window opened keeps its first line. A source that is missing or cannot be read is named above the lanes, and whatever rests on it says `unknown`. With Autopilot on, an event its pass retires has no claim line, so that lane says `unknown`.

## What it collects

The file opens with a snapshot taken at the moment it is saved:

- the build: the checkout's git sha and, from Settings, the sha the running webapp loaded;
- the processes: the webapp, the session-host (by the ports they listen on) and the tray, each with its pid and start time;
- the chief mailbox: each pending and claimed event file with its age;
- the lane marks (`chief-managed.json`) and the session rows (`sessions-state.json`);
- the last 4 forced webapp restarts, each with its likely cause, its reason, the pids stopped and started, and the [evidence](#forced-restarts) behind the cause;
- the last failed self-heal with its traceback, and the last 400 lines of `webapp-stderr.log` and of its `.1`, whatever window was picked.

Then every log record from the window, oldest first, each line tagged with its source:

| Source tag | Written by | What it holds |
|---|---|---|
| `webapp-warnings` | webapp | every warning and error the webapp logs (rotated `.log.N` files too) |
| `webapp-stderr` | webapp | its own output: startup tracebacks, crash stacks, event-loop stall dumps, and copies of lines the other webapp logs hold |
| `slow-requests` | webapp | slow and over-budget requests, in-flight spikes, hot-poll step timings |
| `chief-doorbell` | webapp | each doorbell and fallback ring with its delivery verdict and reason, each skip reason |
| `chief-events` | webapp | the mailbox events the webapp and the Job executor publish (job failed, cap raised, script missing, a lane's missed turn end) and why one was skipped, each lane mark a Board dispatch writes, and what the web push watch found (plan state, event counts) |
| `chief-decisions` | Copilot hooks and chief helpers | each mailbox event written or skipped, each claim and ack, each lane mark `chief_ops.py` writes |
| `terminal_audit` | webapp | session starts and stops |
| `session-host` | session-host | its own output, tracebacks included |
| `watchdog`, `restart`, `startup`, `registered_trays` | tray and `tray.bat` | the tray's tracking, self-heal (a failed restart's traceback included), forced-restart, package-install and restart lines |
| `channel-autostart`, `auth`, others | webapp | any other `*.log` in `webapp/` |

A line without a timestamp of its own (a traceback, a server's bare warning) stays with the line above it. A log with no timestamps at all contributes its last 50 lines, stamped with the time the file last changed, and only when it changed inside the window.

Left out on purpose: the per-session logs under `webapp/sessions/` (they hold what was typed into each session), Job run output, and the disposable gate instances' `e2e-*` and `verify-progress*` logs.

`chief-decisions.log` lives beside the chief mailbox (`~/.copilot/app-launcher-lite-state/` by default), because the processes that write it (the Copilot hooks and `chief_ops.py`) are not the webapp; it rolls to `chief-decisions.log.1` past 5 MB.

## Redaction

Before anything is written, every line passes through `src/diagnostics_bundle.py`'s `redact`, which replaces with `[REDACTED]`:

- auth headers, cookies and terminal tokens (`Authorization:`, `Cookie:`, `Set-Cookie:`, `X-Terminal-Token:`, `X-Api-Key:`) and `Bearer` / `Basic` values;
- any `key=value` or `"key": "value"` whose key names a secret (token, secret, password, api key, access or private key, credential, signature, auth);
- credential query values in URLs (`?tt=`, `&token=`, `&key=`, ...);
- known token shapes wherever they stand: GitHub, GitLab, OpenAI-style `sk-`, Slack, AWS access keys, Telegram bot tokens, JWTs and PEM private-key blocks;
- the exact value of every secret `config/webapp_config.json` holds (the bearer token, the login password, notification tokens, Job secrets).

The redaction errs toward removing too much: a harmless value under a key such as `author` is blanked too. `tests/unit/core/test_diagnostics_bundle.py` proves each rule on a written file.

## Request timings and budgets

A slow answer is either slow work or fast work that waited for a free thread. Every `/api/` response says which, in `Server-Timing`:

```
queue;dur=1.2;desc="default+hot-poll", worker;dur=31.5;desc="default+hot-poll", app;dur=63.3
```

- `queue` is the time the request's work waited for a pool thread, `worker` the time it ran on one, `app` the server's whole time to the response headers (the request's `total_ms`), all in milliseconds. `desc` names the pool: `default` (the event loop's own), `hot-poll`, `session-reads`, `input`, `git-status`, `git-sync`, the Board and session routes' pools (`board-files`, `session-files`, `session-host-calls`, `route-outbound`, `audit-writes`, one per kind of blocking work, in `app/webapp/route_pools.py`; fixed sizes, not tuned in Settings > Performance), or `none` for a request that used no thread.
- Parallel steps add up, so `queue + worker` can exceed `app`. A shared single-flight build is charged to the request that started it. The header carries what had finished when the response began; the log lines below carry the final figures.

`webapp/slow-requests.log` repeats the split as `queue_ms= worker_ms= total_ms= pool=` on every slow-request line (past `LAUNCHER_SLOW_REQUEST_S`, default 3 s) and on every budget line.

Every message send also writes one `📨 send` line naming where its time went: the page's terminal-token step (`cached`, `passkey` for a fresh ceremony, `none` where no gate applies, with its milliseconds, reported by the page in the `X-Send-Token-Ms` and `X-Send-Token-Source` headers), the wait for an input thread, the readiness wait for a just-spawned agent, the session-host call, and inside that call the ingest window (the host's `waited_ms`) and the submit-confirm window (`submitted_at - written_at - waited_ms`). It ends with `reason/submit_state`, or `refused <status>`. A stage that could not be measured reads `unknown`, never zero.

Each request class has a **soft** and a **hard** limit, in seconds:

| Class | Request | Soft | Hard |
|---|---|---|---|
| `transcript-tick` | `GET .../transcript?after=` | 0.5 | 1.5 |
| `transcript-open` | `GET .../transcript` | 1 | 1 |
| `session-list` | `GET /api/claude-code/sessions` | 0.5 | 1.5 |
| `board` | `GET /api/board` | 0.5 | 1.5 |
| `send` | `POST .../input` | 5 | 10 |
| `git-status` | `GET /api/claude-code/git-status` | 5 | 10 |
| `shell` | `GET /` | 0.25 | 3 |
| `jobs-list` | `GET /api/jobs` | 0.25 | 3 |

Past soft, the log gets a `⏱️ over budget` line; past hard, a `🚨 budget breach` line. Settings > Performance scales every class at once with `request_budget_scale` ([performance](../performance/performance.md)). To change a class, set it in `request_budgets` in `config/webapp_config.json`, for example `{"board": [1.0, 3.0]}`; the other classes keep their defaults, an entry that is not `[soft_s, hard_s]` with `0 < soft_s <= hard_s` is ignored with a warning, and a save applies live.

`GET /api/request-stats` (`?window_s=300`) reads the same counters: requests in flight now, the highest in-flight count in the window, the verdicts per class since boot, the budgets in force, the age of the last git-status scan, and under `pools` each thread pool's `limit` (the Settings > Performance size in force), `ceiling` (its most threads) and the calls `running` on it and `waiting` for it now. It reads counters and a cache and starts no work.

## Benchmark

`.\.venv\Scripts\python.exe -m scripts.bench_requests` times the Board, the session list, a transcript open, a live transcript tick and git status against a running webapp (`--base http://127.0.0.1:8465` by default, `-n` samples each) and reports p50, p95 and max, the median queue and worker time the server reported, and the highest in-flight count during the run. It sends GETs only, one at a time. Send writes into a session, so it is measured only with `--send-session <sid>` on a throwaway session. Each run is saved as JSON under `webapp/bench/`, so a run before and a run after a change compare directly. A webapp that predates `/api/request-stats` reports the in-flight figure as unknown.

## How the page polls

One open page asks for each read once at a time. The polls in `app/webapp/static/shared/poll.js` schedule the next tick when the last read has settled, so a slow server stretches the gap instead of stacking requests, and a caller that asks while a read is still out (a tab tap, a poll tick, a return to the foreground) shares it. A hidden tab or a locked phone arms no tick; coming back reads each shape once, then resumes the normal spacing. The session list and the Board poll every 5 s, the open Chat transcript every 3 s, and the `/context` ring and the plan picker only while the session view that shows them is open. `tests/e2e/shell/test_poll_single_flight.py` holds each read open at the route and checks that no second one starts.

## Health snapshot

`.\.venv\Scripts\python.exe scripts/launcher.py health` writes `webapp/health/health-<date>-<time>.txt`: the webapp, session-host and tray processes, available memory, the top CPU processes over one second, the running agent processes, the lane marks and session rows, requests in flight and verdicts per class, the git-status cache age, each thread pool's limit and the calls running and waiting on it, and the last 20 lines of the slow-request log, redacted like the diagnostics file. It changes nothing: no process is signalled and no scan is started. A part it cannot establish (the webapp down, no psutil) reads `unknown (<why>)`, never an idle or zero figure.
