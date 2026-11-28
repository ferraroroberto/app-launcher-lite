"""A stand-in ``glab`` at the ``subprocess.run`` seam, for the sign-in and runner tests.

``git`` and every other command pass through to the real ``subprocess.run``.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any, Callable, Dict, List, Optional

# Shaped like a GitLab token, and invented.
TOKEN = "glpat-" + "fake0000token0000"

NOT_SIGNED_IN = "x gitlab.example.test has not been authenticated with glab; run `glab auth login`."


class FakeGlab:
    """Records each ``glab`` call; ``answer(args)`` returns ``(exit code, stdout, stderr)``."""

    def __init__(self, monkeypatch, answer: Optional[Callable[[List[str]], tuple]] = None) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.answer = answer or (lambda args: (0, json.dumps({"username": "someone"}), ""))
        self._real = subprocess.run
        for var in ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN", "GLAB_CONFIG_DIR",
                    "GITLAB_HOST", "LAUNCHER_GLAB_CMD"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setattr(subprocess, "run", self._run)

    def _run(self, argv, **kwargs):
        if argv[0] != "glab":
            return self._real(argv, **kwargs)
        self.calls.append({"args": list(argv[1:]), **kwargs})
        code, out, err = self.answer(list(argv[1:]))
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr=err)
