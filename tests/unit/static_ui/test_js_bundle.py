"""The ES-module bundle: built once per source state, every served URL stamped, its chunks preloaded."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.webapp import server as server_mod
from app.webapp.module_preload import expand_preloads
from app.webapp.routers.misc import _bundle_closure
from src.static_bundles import js_bundle
from src.static_bundles.js_bundle import (
    BUNDLE_DIR,
    BundleError,
    JsBundle,
    build_js_bundle,
    bundle_key,
    link_js_bundle,
)
from src.static_versioning import compute_asset_hashes, fleet_hash_of

_FLEET = "0123abcd"
# The conftest stub replaces the loader for every test; the healthz test needs the real one.
_REAL_LOAD_JS_BUNDLE = server_mod._load_js_bundle


def _tree(tmp_path: Path) -> Path:
    static = tmp_path / "static"
    (static / "views").mkdir(parents=True)
    (static / "main.js").write_text(
        "import { a } from './a.js';\nimport('./views/lazy.js').then((m) => m.run(a));\n", encoding="utf-8")
    (static / "a.js").write_text("export const a = import.meta.url;\n", encoding="utf-8")
    (static / "views" / "lazy.js").write_text(
        "import { a } from '../a.js';\nexport function run(x) { return [a, x]; }\n", encoding="utf-8")
    return static


def _fake_esbuild(calls: list):
    """Writes what esbuild writes for ``_tree``: an entry, a shared chunk, a lazy chunk, a map, a metafile."""

    def run(static_dir: Path, out_dir: Path) -> None:
        calls.append(out_dir)
        out_dir.mkdir(parents=True)
        (out_dir / "main.js").write_text(
            'import {\n  a\n} from "./chunk-AAAA.js";\nimport("./lazy-BBBB.js");\n'
            "//# sourceMappingURL=main.js.map\n", encoding="utf-8")
        (out_dir / "chunk-AAAA.js").write_text("var a = import.meta.url;\nexport { a };\n", encoding="utf-8")
        (out_dir / "lazy-BBBB.js").write_text('import "./chunk-AAAA.js";\n', encoding="utf-8")
        rel = Path("..") / ".." / static_dir.name / "main.js"
        (out_dir / "main.js.map").write_text(
            json.dumps({"version": 3, "sources": [rel.as_posix()], "mappings": ""}), encoding="utf-8")
        out = "../cache/x"
        static_import = {"kind": "import-statement", "path": f"{out}/chunk-AAAA.js"}
        (out_dir / "meta.json").write_text(json.dumps({"outputs": {
            f"{out}/main.js": {"entryPoint": "main.js", "imports": [
                static_import, {"kind": "dynamic-import", "path": f"{out}/lazy-BBBB.js"}]},
            f"{out}/lazy-BBBB.js": {"entryPoint": "views/lazy.js", "imports": [static_import]},
            f"{out}/chunk-AAAA.js": {"imports": []},
            f"{out}/main.js.map": {"imports": []},
        }}), encoding="utf-8")

    return run


def _build(tmp_path: Path, calls: Optional[list] = None) -> JsBundle:
    return build_js_bundle(_tree(tmp_path), tmp_path / "cache", _FLEET, run=_fake_esbuild(calls if calls is not None else []))


def test_link_js_bundle_points_the_entry_script_at_the_bundle() -> None:
    shell = '<script src="/static/vendor/x.js"></script>\n<script type="module" src="/static/main.js?v=12345678"></script>\n'
    assert link_js_bundle(shell) == (
        '<script src="/static/vendor/x.js"></script>\n<script type="module" src="/static/js-bundle/main.js"></script>\n')


def test_a_changed_module_busts_the_cache(tmp_path: Path) -> None:
    """Any module edit moves the fleet hash, so the bundle's URL stamp and its cache key both move."""
    static = _tree(tmp_path)
    before = fleet_hash_of(compute_asset_hashes(static))
    (static / "views" / "lazy.js").write_text("export function run() { return 1; }\n", encoding="utf-8")
    after = fleet_hash_of(compute_asset_hashes(static))
    assert bundle_key(after) != bundle_key(before)


def test_every_chunk_import_carries_the_stamp_and_maps_name_the_served_sources(tmp_path: Path) -> None:
    files = _build(tmp_path).files
    main = files["main.js"][0].decode()
    assert f'from "./chunk-AAAA.js?v={_FLEET}"' in main
    assert f'import("./lazy-BBBB.js?v={_FLEET}")' in main
    # A bare import is a load too: unstamped, the chunk would load twice under two URLs.
    assert files["lazy-BBBB.js"][0].decode() == f'import "./chunk-AAAA.js?v={_FLEET}";\n'
    assert json.loads(files["main.js.map"][0])["sources"] == ["/static/main.js"]
    assert "meta.json" not in files


def test_the_chunk_graph_preloads_what_each_entry_needs(tmp_path: Path) -> None:
    """A lazy view's markers name its chunk and the shared chunks, never another entry's."""
    bundle = _build(tmp_path)
    assert bundle.closure("main.js") == ["main.js", "chunk-AAAA.js"]
    assert bundle.closure("./views/lazy.js") == ["lazy-BBBB.js", "chunk-AAAA.js"]
    assert bundle.closure("a.js") == []
    shell = "<template>\n  <!-- @modulepreload views/lazy.js -main.js -->\n</template>"
    assert expand_preloads(shell, tmp_path, _bundle_closure(bundle)) == (
        f'<template>\n  <link rel="modulepreload" href="/static/{BUNDLE_DIR}/lazy-BBBB.js">\n</template>')


def test_a_restart_on_the_same_sources_reads_the_cache(tmp_path: Path) -> None:
    calls = []
    first = _build(tmp_path, calls)
    assert build_js_bundle(tmp_path / "static", tmp_path / "cache", _FLEET, run=_fake_esbuild(calls)) == first
    assert len(calls) == 1
    build_js_bundle(tmp_path / "static", tmp_path / "cache", "feedf00d", run=_fake_esbuild(calls))
    assert len(calls) == 2


def test_a_cache_without_its_metafile_is_rebuilt(tmp_path: Path) -> None:
    calls = []
    first = _build(tmp_path, calls)
    (tmp_path / "cache" / bundle_key(_FLEET) / "meta.json").unlink()
    assert build_js_bundle(tmp_path / "static", tmp_path / "cache", _FLEET, run=_fake_esbuild(calls)) == first
    assert len(calls) == 2


def test_the_sweep_keeps_exactly_the_current_and_the_previous_build(tmp_path: Path) -> None:
    static, cache = _tree(tmp_path), tmp_path / "cache"

    def build(fleet: str, at: int) -> None:
        build_js_bundle(static, cache, fleet, run=_fake_esbuild([]))
        # Explicit times: builds this close together can share a clock tick.
        os.utime(cache / bundle_key(fleet) / ".complete", (at, at))

    def kept() -> set:
        return {p.name for p in cache.iterdir()}

    build("aaaaaaaa", 1000)
    build("bbbbbbbb", 2000)
    assert kept() == {bundle_key("aaaaaaaa"), bundle_key("bbbbbbbb")}
    # Going back to a kept build makes it the newest, so the other one is "previous".
    build("aaaaaaaa", 3000)
    other = cache / f"{bundle_key('dddddddd')}.tmp-1-x"
    other.mkdir()
    build("cccccccc", 4000)
    assert kept() == {bundle_key("aaaaaaaa"), bundle_key("cccccccc"), other.name}

    stamp, previous = js_bundle.read_previous_js_bundle(static, cache, "cccccccc")
    assert stamp == "aaaaaaaa"
    # Stamped as its own build: an open page's modules stay single instances.
    assert b'"./chunk-AAAA.js?v=aaaaaaaa"' in previous.files["lazy-BBBB.js"][0]


def test_a_previous_build_that_does_not_name_its_hash_is_not_served(tmp_path: Path) -> None:
    static, cache = _tree(tmp_path), tmp_path / "cache"
    assert js_bundle.read_previous_js_bundle(static, cache, _FLEET) is None
    build_js_bundle(static, cache, "feedf00d", run=_fake_esbuild([]))
    (cache / bundle_key("feedf00d") / ".complete").write_text(bundle_key("feedf00d"), encoding="utf-8")
    assert js_bundle.read_previous_js_bundle(static, cache, _FLEET) is None


def test_a_failed_build_leaves_no_cache(tmp_path: Path) -> None:
    def broken(static_dir: Path, out_dir: Path) -> None:
        out_dir.mkdir(parents=True)
        raise BundleError("esbuild exited 1")

    with pytest.raises(BundleError):
        build_js_bundle(_tree(tmp_path), tmp_path / "cache", _FLEET, run=broken)
    assert list((tmp_path / "cache").iterdir()) == []
    assert build_js_bundle(tmp_path, tmp_path / "none", _FLEET, run=broken) is None  # no entry


def _app_with_loader(monkeypatch: pytest.MonkeyPatch, build: Callable[..., Optional[JsBundle]],
                     previous: Optional[Tuple[str, JsBundle]] = None
                     ) -> Tuple[FastAPI, Dict[str, str], threading.Thread]:
    """A bare app whose bundle loader runs ``build`` in place of esbuild; returns its build thread."""
    monkeypatch.setattr(server_mod, "build_js_bundle", build)
    monkeypatch.setattr(server_mod, "read_previous_js_bundle", lambda *args: previous)
    app = FastAPI()
    app.state.asset_fleet_hash = _FLEET
    app.state.js_bundle = None
    hashes = {"main.js": _FLEET}
    thread = server_mod._load_js_bundle(app, hashes)
    assert thread is not None
    return app, hashes, thread


def test_a_failed_bundle_leaves_the_separate_modules_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_node(*args: object) -> None:
        raise BundleError("npx not found on PATH")

    app, hashes, thread = _app_with_loader(monkeypatch, no_node)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert app.state.js_bundle is None
    assert list(hashes) == ["main.js"]
    assert TestClient(app).get(f"/static/{BUNDLE_DIR}/main.js").status_code == 404


def test_a_crashing_bundle_build_does_not_escape_its_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    def crash(*args: object) -> None:
        raise RuntimeError("boom")

    app, _, thread = _app_with_loader(monkeypatch, crash)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert app.state.js_bundle is None


def test_the_server_serves_the_bundle_once_the_warm_up_finishes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = _build(tmp_path)
    app, hashes, thread = _app_with_loader(monkeypatch, lambda *args: bundle)
    thread.join(timeout=5)
    assert app.state.js_bundle is bundle
    assert hashes[f"{BUNDLE_DIR}/chunk-AAAA.js"] == _FLEET
    client = TestClient(app)
    resp = client.get(f"/static/{BUNDLE_DIR}/main.js")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/javascript")
    assert "immutable" in resp.headers["cache-control"]
    assert client.get(f"/static/{BUNDLE_DIR}/nope.js").status_code == 404


def test_the_previous_build_is_served_under_its_own_stamp_even_while_building(
        monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    old = JsBundle({"old-CCCC.js": (b"old", "text/javascript")}, {}, {})

    def slow(*args: object) -> JsBundle:
        release.wait(timeout=10)
        return JsBundle({"main.js": (b"new", "text/javascript")}, {"main.js": "main.js"}, {})

    app, _, thread = _app_with_loader(monkeypatch, slow, previous=("feedf00d", old))
    client = TestClient(app)
    base = f"/static/{BUNDLE_DIR}"
    try:
        deadline = time.monotonic() + 5
        while app.state.js_bundle_previous is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert client.get(f"{base}/old-CCCC.js?v=feedf00d").content == b"old"
    finally:
        release.set()
    thread.join(timeout=5)
    assert client.get(f"{base}/old-CCCC.js?v=feedf00d").content == b"old"
    assert client.get(f"{base}/main.js?v={_FLEET}").content == b"new"
    assert client.get(f"{base}/old-CCCC.js?v=deadbeef").status_code == 404


def test_a_request_before_the_build_lands_gets_404_then_the_bundle(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route exists from the start and reads the bundle live, so a request that arrives first is safe."""
    bundle = _build(tmp_path)
    release = threading.Event()

    def slow(*args: object) -> JsBundle:
        release.wait(timeout=10)
        return bundle

    app, _, thread = _app_with_loader(monkeypatch, slow)
    client = TestClient(app)
    try:
        assert client.get(f"/static/{BUNDLE_DIR}/main.js").status_code == 404
        assert app.state.js_bundle is None
    finally:
        release.set()
    thread.join(timeout=5)
    assert client.get(f"/static/{BUNDLE_DIR}/main.js").status_code == 200


def test_healthz_answers_before_a_slow_bundle_build_finishes(
        webapp_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``create_app()`` returns without waiting on the build; the page is the separate-module one until it lands."""
    bundle = _build(tmp_path)
    release = threading.Event()

    def slow(*args: object) -> JsBundle:
        release.wait(timeout=10)
        return bundle

    monkeypatch.setattr(server_mod, "_load_js_bundle", _REAL_LOAD_JS_BUNDLE)
    monkeypatch.setattr(server_mod, "build_js_bundle", slow)
    monkeypatch.setattr(server_mod, "read_previous_js_bundle", lambda *args: None)
    started = time.perf_counter()
    app = server_mod.create_app()
    client = TestClient(app)
    try:
        assert time.perf_counter() - started < 5
        assert client.get("/healthz").status_code == 200
        assert app.state.js_bundle is None
        page = client.get("/")
        assert page.status_code == 200 and f"/static/{BUNDLE_DIR}/main.js" not in page.text
    finally:
        release.set()
    app.state.js_bundle_thread.join(timeout=5)
    assert app.state.js_bundle is bundle
    assert f"/static/{BUNDLE_DIR}/main.js" in client.get("/").text


def test_a_bundle_cache_hit_adds_no_startup_latency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even a warm cache is read off the start path: the loader returns before the build function does."""
    release = threading.Event()
    bundle = _build(tmp_path)

    def cached(*args: object) -> JsBundle:
        release.wait(timeout=10)
        return bundle

    started = time.perf_counter()
    _, _, thread = _app_with_loader(monkeypatch, cached)
    try:
        assert time.perf_counter() - started < 1
        assert thread.is_alive()
    finally:
        release.set()
    thread.join(timeout=5)


@pytest.mark.skipif(shutil.which("npx") is None, reason="Node.js is not installed")
def test_the_pinned_esbuild_bundles_a_lazy_view_as_its_own_chunk(tmp_path: Path) -> None:
    """The real bundler, with the server's flags: a lazy chunk, maps, a chunk graph, nothing unstamped."""
    bundle = build_js_bundle(_tree(tmp_path), tmp_path / "cache", _FLEET)
    names = sorted(bundle.files)
    assert "main.js" in names and "main.js.map" in names
    lazy = bundle.entries["views/lazy.js"]
    assert lazy in names and lazy != "main.js"
    assert lazy not in bundle.closure("main.js")
    for name, (body, _) in bundle.files.items():
        if name.endswith(".js"):
            for other in names:
                assert f'"./{other}"' not in body.decode(), f"{name} imports {other} unstamped"


def test_concurrent_builds_on_one_cache_root_leave_a_whole_bundle(tmp_path: Path) -> None:
    """App instances in one process build on their own threads; none may wreck another's build."""
    static = _tree(tmp_path)
    for round_no in range(20):
        cache, errors, start = tmp_path / f"cache-{round_no}", [], threading.Barrier(4)
        slow = _fake_esbuild([])

        def run(static_dir: Path, out_dir: Path) -> None:
            slow(static_dir, out_dir)
            # Hold the output a moment so the other builds overlap this one's.
            threading.Event().wait(0.01)

        def build() -> None:
            start.wait(timeout=10)
            try:
                build_js_bundle(static, cache, _FLEET, run=run)
            except Exception as exc:  # noqa: BLE001 - collected and asserted below
                errors.append(exc)

        threads = [threading.Thread(target=build) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert errors == []
        assert (cache / bundle_key(_FLEET) / "main.js").is_file()


def test_a_cache_folder_marked_complete_without_its_entry_is_rebuilt(tmp_path: Path) -> None:
    static, cache, calls = _tree(tmp_path), tmp_path / "cache", []
    broken = cache / bundle_key(_FLEET)
    broken.mkdir(parents=True)
    (broken / ".complete").write_text(bundle_key(_FLEET), encoding="utf-8")
    (broken / "chunk-AAAA.js").write_text("export {};\n", encoding="utf-8")
    served = build_js_bundle(static, cache, _FLEET, run=_fake_esbuild(calls))
    assert len(calls) == 1
    assert "main.js" in served.files
