# CPU per session

The Sessions card shows how much of the machine each working session is using, so a heavy lane is visible before the whole PC slows down.

## What the figure is

A session's **lane** is its process tree. The figure is the lane's share of the machine's total CPU: 16 cores with 4 fully busy reads 25, and 100 is the whole machine. local-llm-hub-lite does the attribution (`GET /admin/api/machines/lanes`, one row per launcher session id); the launcher only smooths it, in `src/monitoring/lane_load.py`.

The launcher averages the samples of the last 10 seconds. The ring turns "hot" above 25 and cools only below 20, so a lane at the line does not flicker.

## Where it shows

- **A working row** has a ring in place of its spinner, with the number inside. A hot ring's arc is orange and thicker. Hovering says the share, the cores and the memory; a tap or click opens the lane's processes.
- **The session view** shows a grey CPU ring beside the context ring, on phone and desktop. The context ring's sheet lists CPU and memory after the context figure, and its tooltip says them.

## Unknown

A missing reading is never drawn as 0: the row keeps its ordinary mark and the sheet says Unknown. A detached session has no ring either. A reading is missing when no hub is found, the hub is unreachable or its sample is not `ok`, and when the hub address is not loopback, since a hub elsewhere measures another machine.

## Processes

The hub lists no processes, so the sheet reads them on this PC (`GET /api/claude-code/sessions/{sid}/load`): the session's Copilot processes and everything under them, with name, CPU share, private memory and pid. No path or command line leaves the server.
