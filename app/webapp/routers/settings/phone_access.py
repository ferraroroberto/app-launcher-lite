"""Settings > Phone access: the address and QR code a second device opens.

``GET /api/phone-access`` is read when the sheet opens. The code and the URLs
carry no token: a phone signs in with the password.
"""

from __future__ import annotations

import io
from typing import Any, Dict, Optional

import segno
from fastapi import APIRouter, Request

from app.webapp.route_pools import OUTBOUND, run_on
from app.webapp.serve_modes import HTTP_BOUND, http_bind_state
from src import password, remote_access
from src.app_config import AppConfig, webapp_port
from src.app_links import app_url, port_addresses, probe_scheme
from src.webapp_config import WebappConfig

router = APIRouter()


def _qr_svg(url: str) -> str:
    """``url`` as a black-on-white QR code with its quiet zone, in SVG."""
    out = io.BytesIO()
    segno.make(url, error="m").save(out, kind="svg", scale=4, border=4, dark="black", light="white")
    return out.getvalue().decode("utf-8")


def _listener_port(request: Request, app_config: AppConfig) -> int:
    """The webapp's main port; in Both mode the request may be on the plain-HTTP one."""
    port = int(request.scope["server"][1])
    state, http_port = http_bind_state()
    return webapp_port(app_config.webapp) if state == HTTP_BOUND and port == http_port else port


def _payload(app_config: AppConfig, cfg: WebappConfig, port: int, page_scheme: str) -> Dict[str, Any]:
    """Blocking: reads the adapters, resolves names and probes this webapp's own port."""
    found = remote_access.refresh(app_config.tailnet_host, cfg.webauthn_rp_id)
    scheme = probe_scheme(port) or page_scheme
    bound = port_addresses(port)
    this_pc_only = bool(bound) and all(a.startswith("127.") or a == "::1" for a in bound)

    def url(host: Optional[str]) -> Optional[str]:
        return None if this_pc_only else app_url(host, scheme, port)

    address_url = url(found.address)
    return {
        "address": found.address,
        "url": address_url,
        "qr_svg": _qr_svg(address_url) if address_url else None,
        "other_addresses": list(found.others),
        "adapters_read": found.adapters_read,
        "hostnames": [
            {"name": h.name, "source": h.source, "verdict": h.verdict,
             "resolved": list(h.resolved), "url": url(h.name)}
            for h in found.hostnames
        ],
        "this_pc_only": this_pc_only,
        "token_set": bool(cfg.auth_token),
        "password_set": password.is_configured(legacy=cfg.auth_password),
        # A private address that is not Tailscale's opens the terminal only when allowed.
        "terminal_closed": bool(
            found.address and not found.address.startswith("100.")
            and not cfg.terminal_allow_private_lan and not cfg.tailnet_allowlist
        ),
    }


@router.get("/api/phone-access")
async def get_phone_access(request: Request) -> Dict[str, Any]:
    app_config: AppConfig = request.app.state.app_config
    cfg: WebappConfig = request.app.state.webapp_config
    return await run_on(
        OUTBOUND, _payload, app_config, cfg, _listener_port(request, app_config), request.url.scheme,
    )
