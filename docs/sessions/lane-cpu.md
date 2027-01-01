# CPU per session

The Sessions card shows how much of the machine each session is using, and who else is using it, so a heavy lane is visible before the whole PC slows down.

## What the figure is

A session's **lane** is its process tree. The figure is the lane's share of the machine's total CPU: 16 cores with 4 fully busy reads 25, and 100 is the whole machine. local-llm-hub-lite does the attribution (`GET /admin/api/machines/lanes`, one row per launcher session id); the launcher only smooths it, in `src/monitoring/lane_load.py`.

The launcher averages the samples of the last 10 seconds. A reading is marked `hot` above 25 and cools only below 20; the launcher draws no hot state.

## Where it shows

- **A session row** has a plain percentage before its status mark. Hovering says the share, the cores and the memory; a tap or click opens the lane's processes.
- **The CPU fold**, under the rows and above Waiting to start, is folded until tapped. Its summary is the whole machine's figure; open, it has one bar split by owner and a row each for Lanes, Jobs, Apps, Other and Idle. These are the hub's `machine` and `owners` totals from its latest sample, sent as `cpu` on `GET /api/system/load`, the page header's own reading, so the header and the fold always show one sample. Shares are whole numbers that add up to the total shown. Other is the hub's `other`, `unknown` and `unseen` together.
- **The session view** shows the row's plain percentage, a dash when unknown, on every session: beside the context ring, and on a phone at the right end of the title's row. A tap or click opens the lane's processes. The context ring's sheet lists CPU and memory.

## Unknown

A missing reading is never drawn as 0: the row shows a dash and the sheet says Unknown. The CPU fold says unknown when any of the hub's totals is missing, and when the header's read fails. A hub too old to report `machine` and `owners` reads unknown; nothing is worked out here. A reading is also missing when no hub is found, the hub is unreachable or its sample is not `ok`, and when the hub address is not loopback, since a hub elsewhere measures another machine.

## Processes

The hub lists no processes, so the sheet reads them on this PC (`GET /api/claude-code/sessions/{sid}/load`): the session's Copilot processes and everything under them, with name, CPU share, private memory and pid. No path or command line leaves the server.
