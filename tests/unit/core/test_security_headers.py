"""Every HTTP response carries the browser-hardening headers, a refusal included."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from starlette.testclient import TestClient

from app.webapp import server
from src.middleware.security_headers import SECURITY_HEADERS, SecurityHeadersMiddleware


def test_the_webapp_sends_the_headers_on_a_page_and_on_a_refusal():
    # The default client is not the PC, so with no credential the API answers 401.
    client = TestClient(server.app)
    for response in (client.get("/"), client.get("/api/config")):
        for name, value in SECURITY_HEADERS:
            assert response.headers[name] == value


def test_a_header_a_route_sets_itself_wins():
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/frame")
    def frame() -> PlainTextResponse:
        return PlainTextResponse("ok", headers={"X-Frame-Options": "DENY"})

    response = TestClient(app).get("/frame")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
