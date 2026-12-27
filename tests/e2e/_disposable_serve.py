"""``app.webapp.serve`` for the disposable webapp, with its own connection lifetime.

The suite's clients pool their connections (``fixtures.pages.loopback``, and
Playwright's own agent behind ``route.fetch()``). Hypercorn closes a
connection idle for 5 s, and a request sent as it closes is lost:
``RemoteDisconnected`` from ``requests``, ``socket hang up`` from Playwright.
The page polls the sessions list every 5 s too, so a ``route.fetch()`` of it
reuses its connection right at that deadline. No flag sets the timeout and
``serve`` is vendored byte-for-byte, so it is set on the config it builds.

Hypercorn also holds a connection its client has closed until that timer fires,
and each one is an open file. Over plain HTTP/1.1 the browser closes hundreds in
a suite, past the 256 an SSH shell on a Mac allows: the server then answers 500
and drops every later connection. So the timer ends with the client's close.

It also reads this PC through ``_invented_machine``, so no screen shows the
real one's ports or load.
"""

from __future__ import annotations

import sys
from typing import Any, Optional

from hypercorn.asyncio.tcp_server import TCPServer

from app.webapp import serve
from tests.e2e import _invented_machine

# Longer than any idle gap inside one gate run, so the server never closes a
# connection a client still holds.
KEEP_ALIVE_S = 3600.0


def release_closed_connections() -> None:
    """Close a connection as soon as its client has, whatever the idle timeout."""
    read = TCPServer._read_data

    async def read_then_release(self: TCPServer) -> None:
        await read(self)
        await self.idle_task.stop()

    TCPServer._read_data = read_then_release


def main(argv: Optional[list[str]] = None) -> int:
    build = serve.build_config

    def build_keeping_alive(*args: Any, **kwargs: Any) -> Any:
        cfg = build(*args, **kwargs)
        cfg.keep_alive_timeout = KEEP_ALIVE_S
        return cfg

    serve.build_config = build_keeping_alive
    release_closed_connections()
    _invented_machine.install()
    return serve.main(argv)


if __name__ == "__main__":
    sys.exit(main())
