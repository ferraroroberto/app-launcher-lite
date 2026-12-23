"""app.tray.tray — the Tailscale debug breadcrumb reaches its log."""

from __future__ import annotations

from app.tray import tray as tray_mod


def test_ts_debug_writes_a_stamped_line(monkeypatch, tmp_path):
    log = tmp_path / "tailscale.log"
    monkeypatch.setattr(tray_mod, "TS_DEBUG_LOG", log)

    tray_mod._ts_debug("lookup said nothing")

    assert log.read_text(encoding="utf-8").endswith(" lookup said nothing\n")
