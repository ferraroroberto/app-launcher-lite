"""``app.webapp.serve`` for the disposable webapp, keeping idle connections open.

The suite's clients pool their connections (``fixtures.pages.loopback``, and
Playwright's own agent behind ``route.fetch()``). Hypercorn closes a
connection idle for 5 s, and a request sent as it closes is lost:
``RemoteDisconnected`` from ``requests``, ``socket hang up`` from Playwright.
The page polls the sessions list every 5 s too, so a ``route.fetch()`` of it
reuses its connection right at that deadline. No flag sets the timeout and
``serve`` is vendored byte-for-byte, so it is set on the config it builds.
"""

from __future__ import annotations

import sys
from typing import Any, Optional

from app.webapp import serve

# Longer than any idle gap inside one gate run, so the server never closes a
# connection a client still holds.
KEEP_ALIVE_S = 3600.0


def main(argv: Optional[list[str]] = None) -> int:
    build = serve.build_config

    def build_keeping_alive(*args: Any, **kwargs: Any) -> Any:
        cfg = build(*args, **kwargs)
        cfg.keep_alive_timeout = KEEP_ALIVE_S
        return cfg

    serve.build_config = build_keeping_alive
    return serve.main(argv)


if __name__ == "__main__":
    sys.exit(main())
