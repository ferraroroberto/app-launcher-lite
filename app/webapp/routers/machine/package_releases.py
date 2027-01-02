"""The package releases on a second git host: whether each is there, and sending the ones that are not.

``GET  /api/package-sync-releases``            -> ``{configured, remote, why, checkout, source, checkout_detected,
                                                  second_detected, error, checked_at, releases: [{package,
                                                  version, tag, state, why, latest,
                                                  repairable}], run}``; ``state`` is ``in-sync``,
                                                  ``missing-tag``, ``missing-files``, ``different-commit`` or
                                                  ``unknown``. A check is kept ten minutes; ``?refresh=1`` reads
                                                  both hosts again. ``run`` counts the running (or last) publish;
                                                  its ``items`` hold each release's steps, with their times and
                                                  reasons (``src.progress.step_tracker``)
``GET  /api/package-sync-releases/setup``      -> what Settings offers: the checkout, its remotes and glab's
                                                  sign-in (``src.package_sync.release_setup``)
``POST /api/package-sync/publish-releases``    -> checks again, then pushes each missing tag and publishes the
                                                  files of each package's latest release, or of the ``tags``
                                                  the body names; 409 while an update or another publish runs.
                                                  With ``repair`` the named ``tags`` are repaired: the one
                                                  package version listed without digests is deleted and its
                                                  files sent again; 409 while the publisher sends no digests

The GET is token-gated; the POST is passkey-gated with the other ``/api/package-sync/`` writes
(``src/middleware/routes.py``), because it pushes with this computer's git and ``glab`` sign-in.
"""

from __future__ import annotations

import logging
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.webapp.route_pools import OUTBOUND, PACKAGE_SYNC, run_on
from app.webapp.routers.machine import package_sync
from src.package_sync import (
    release_setup,
    release_target,
    second_host,
    second_host_publish,
)
from src.package_sync.listing import rows
from src.progress.run_tracker import idle_run
from src.webapp_config import WebappConfig

logger = logging.getLogger(__name__)
router = APIRouter()

# The publish in flight, held so it is not collected while its thread works.
_FLIGHT: Set["Future[Any]"] = set()
_UNREAD: Dict[str, Any] = {"releases": [], "error": None, "checked_at": None}


def _check(cfg: WebappConfig, target: second_host.Target) -> Dict[str, Any]:
    return second_host.check(target, rows(cfg.projects_dir, cfg.projects_ignore), cfg.gitlab_host)


class PublishBody(BaseModel):
    tags: List[str] = []  # older releases the owner picked; empty sends the latest ones
    repair: bool = False  # replace the named releases' digest-less package versions


def _publish(cfg: WebappConfig, target: second_host.Target, body: PublishBody) -> None:
    second_host_publish.publish(target, rows(cfg.projects_dir, cfg.projects_ignore), cfg.gitlab_host,
                                second_host_publish.RUN, body.tags, repair=body.repair)


def _snapshot() -> Dict[str, Any]:
    return second_host_publish.RUN.snapshot() or idle_run()


@router.get("/api/package-sync-releases")
async def package_releases(request: Request, refresh: bool = False) -> Dict[str, Any]:
    """Each release's state on the second host; ``configured`` is false, with ``why``, while one is not known."""
    cfg: WebappConfig = request.app.state.webapp_config
    found = await run_on(OUTBOUND, release_target.detect, cfg)
    target = second_host.target_of(found)
    which = {"why": found.why, "checkout": found.checkout, "source": found.source,
             "checkout_detected": found.checkout_detected, "second_detected": found.second_detected}
    if target is None:
        return {"configured": False, "remote": "", **which, **_UNREAD, "run": _snapshot()}
    body = None if refresh else second_host.kept(target)
    if body is None:
        # A publish changes the answer as it goes and checks again at its end.
        body = _UNREAD if second_host_publish.running() else await run_on(OUTBOUND, _check, cfg, target)
    return {"configured": True, "remote": target.remote, **which, **body, "run": _snapshot()}


@router.get("/api/package-sync-releases/setup")
async def package_release_setup(request: Request) -> Dict[str, Any]:
    """The second host's settings with what they can be picked from, and whether glab is signed in."""
    return await run_on(OUTBOUND, release_setup.setup, request.app.state.webapp_config)


@router.post("/api/package-sync/publish-releases")
async def publish_releases(request: Request, body: Optional[PublishBody] = None) -> Dict[str, Any]:
    """Send the second host the release tags and files it lacks, on a thread of its own."""
    asked = body or PublishBody()
    if asked.repair and not asked.tags:
        raise HTTPException(status_code=422, detail="a repair names the releases it replaces")
    cfg: WebappConfig = request.app.state.webapp_config
    target = second_host.target_of(await run_on(OUTBOUND, release_target.detect, cfg))
    if target is None:
        raise HTTPException(status_code=409, detail="no second git host is set or detected")
    problem = await run_on(OUTBOUND, second_host.config_problem, target)
    if not problem and asked.repair:
        problem = await run_on(OUTBOUND, second_host_publish.repair_problem, target)
    if problem:
        raise HTTPException(status_code=409, detail=problem)
    if second_host_publish.running():
        raise HTTPException(status_code=409, detail=package_sync.PUBLISHING)
    if package_sync.running():
        raise HTTPException(status_code=409, detail=package_sync.BUSY)
    second_host_publish.RUN.begin()

    def _done(future: "Future[Any]") -> None:
        _FLIGHT.discard(future)
        if future.exception() is not None:
            logger.error("❌ packages: the publish stopped (%s)", future.exception())
            second_host_publish.RUN.finish(f"{type(future.exception()).__name__}: {future.exception()}")

    future = PACKAGE_SYNC.submit(_publish, cfg, target, asked)
    _FLIGHT.add(future)
    future.add_done_callback(_done)
    logger.info("ℹ️ packages: %s on %s from %s", "repairing releases" if asked.repair else "publishing the missing releases", target.remote, Path(target.checkout).name)
    return _snapshot()
