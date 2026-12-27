"""The disposable session-host a design-surface capture runs against.

The host drops an exited session on a 30 s timer, so a stopped one stays listed
for a time that varies from run to run and two captures of one commit show
different session lists. Here every listing drops the exited ones first.
"""

from __future__ import annotations

import sys
from typing import Any, List

from app.cli.main import main
from app.webapp.session_host import server


def drop_exited_on_list(manager: Any) -> None:
    """Make ``manager.list()`` reap before it answers."""
    listing = manager.list

    def reaped_list() -> List[Any]:
        manager.reap_dead()
        return listing()

    manager.list = reaped_list


if __name__ == "__main__":
    drop_exited_on_list(server.manager)
    sys.exit(main(["session-host", *sys.argv[1:]]))
