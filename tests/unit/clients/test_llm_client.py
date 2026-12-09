"""The local-llm-hub chat loopback client (`src.clients.llm`, issue #210).

Thin ``requests`` wrapper (via ``_loopback_http``) over the hub's OpenAI-shape
``/v1/chat/completions`` plus pure URL / payload / extraction helpers — so we
stub the shared pooled ``_loopback_http.SESSION.request`` (issue #605) for
the round-trip and assert the error mapping, and exercise the builders
directly.
"""

from __future__ import annotations

import logging

import pytest

from src.clients import _loopback_http
from src.clients import llm as llm_client

HUB = "http://127.0.0.1:8000"


@pytest.fixture(autouse=True)
def _fresh_hub_state():
    """Each test starts with no cached model list and no remembered warning."""
    llm_client._models_cache.clear()
    llm_client._noted.clear()
    yield
    llm_client._models_cache.clear()
    llm_client._noted.clear()


class _Hub:
    """A fake hub on the pooled session: ``/v1/models`` lists ``models``, the chat routes answer ``chat``."""

    def __init__(self, monkeypatch, models, chat=None):
        self.models, self.chat, self.calls = models, chat or _Resp(200, _completion("ok")), []
        monkeypatch.setattr(_loopback_http.SESSION, "request", self._request)

    def _request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if url.endswith("/v1/models"):
            return self.models if isinstance(self.models, _Resp) else _Resp(200, {"data": self.models})
        return self.chat

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


def _row(name, backend="openai"):
    return {"id": name, "object": "model", "backend": backend}


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


def _completion(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_chat_url_builds_path():
    assert (
        llm_client.chat_url("http://127.0.0.1:8000/")
        == "http://127.0.0.1:8000/v1/chat/completions"
    )


def test_payload_uses_haiku_and_the_callers_prompt():
    p = llm_client.build_summary_payload("a long reply", "name the cause")
    assert p["model"] == "claude-haiku-4-5"
    assert p["stream"] is False
    assert p["messages"][0]["role"] == "system"
    assert p["messages"][0]["content"] == "name the cause"
    assert p["messages"][1] == {"role": "user", "content": "a long reply"}


def test_summarize_returns_trimmed_content(monkeypatch):
    captured = {}

    def fake_request(method, url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["verify"] = kwargs.get("verify")
        return _Resp(200, _completion("  Ship it. Decide: merge now?  "))

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    out = llm_client.summarize("http://127.0.0.1:8000", "a long reply", "why", feature="t")
    assert out == "Ship it. Decide: merge now?"
    assert captured["url"] == "http://127.0.0.1:8000/v1/chat/completions"
    assert captured["json"]["messages"][1]["content"] == "a long reply"
    # Plain HTTP loopback — the hub serves no TLS, so verify stays True.
    assert captured["verify"] is True


def test_summarize_handles_list_content(monkeypatch):
    monkeypatch.setattr(
        _loopback_http.SESSION, "request",
        lambda *a, **k: _Resp(200, _completion(
            [{"type": "text", "text": "Gist here."}]
        )),
    )
    assert llm_client.summarize("http://127.0.0.1:8000", "x", "why", feature="t") == "Gist here."


def test_summarize_empty_completion_raises_502(monkeypatch):
    monkeypatch.setattr(
        _loopback_http.SESSION, "request",
        lambda *a, **k: _Resp(200, _completion("   ")),
    )
    with pytest.raises(llm_client.LlmError) as exc:
        llm_client.summarize("http://127.0.0.1:8000", "x", "why", feature="t")
    assert exc.value.status == 502


def test_summarize_connection_failure_raises_503(monkeypatch):
    def fake_request(method, url, **kwargs):
        raise _loopback_http.requests.RequestException("connection refused")

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    with pytest.raises(llm_client.LlmError) as exc:
        llm_client.summarize("http://127.0.0.1:8000", "x", "why", feature="t")
    assert exc.value.status == 503


def test_every_chat_call_names_app_and_feature(monkeypatch):
    hub = _Hub(monkeypatch, [_row("claude-haiku-4-5")])
    llm_client.summarize(HUB, "x", "why", feature="failure-summary")
    assert hub.posts()[0][2]["headers"] == {"X-Client-Id": "app-launcher-lite/failure-summary"}
    models, = [c for c in hub.calls if c[1].endswith("/v1/models")]
    assert models[2]["headers"] == {"X-Client-Id": "app-launcher-lite/failure-summary"}


def test_image_call_names_app_and_feature(monkeypatch):
    hub = _Hub(monkeypatch, [_row("claude_sonnet")],
               chat=_Resp(200, {"content": [{"type": "text", "text": "seen"}]}))
    out = llm_client.ask_with_images(HUB, "claude_sonnet", "sys", "q", ["AAAA"], feature="proof-judge",
                                     max_tokens=10, timeout=5)
    assert out == "seen"
    assert hub.posts()[0][2]["headers"] == {"X-Client-Id": "app-launcher-lite/proof-judge"}
    assert hub.posts()[0][2]["json"]["model"] == "claude_sonnet"


def test_haiku_served_is_sent_unchanged(monkeypatch):
    hub = _Hub(monkeypatch, [_row("qwen35_4b"), _row("claude-haiku-4-5")])
    llm_client.summarize(HUB, "x", "why", feature="t")
    assert hub.posts()[0][2]["json"]["model"] == "claude-haiku-4-5"


def test_without_haiku_the_first_served_chat_model_is_used(monkeypatch):
    hub = _Hub(monkeypatch, [_row("whisper", "whisper"), _row("qwen35_4b"), _row("qwen35_4b_nothink")])
    llm_client.summarize(HUB, "x", "why", feature="t")
    assert hub.posts()[0][2]["json"]["model"] == "qwen35_4b"


def test_configured_model_wins_when_served(monkeypatch):
    hub = _Hub(monkeypatch, [_row("claude-haiku-4-5"), _row("qwen35_4b")])
    llm_client.summarize(HUB, "x", "why", feature="t", model=" qwen35_4b ")
    assert hub.posts()[0][2]["json"]["model"] == "qwen35_4b"


def test_configured_model_not_served_skips_without_a_request(monkeypatch, caplog):
    hub = _Hub(monkeypatch, [_row("qwen35_4b")])
    with caplog.at_level(logging.DEBUG, logger=llm_client.logger.name):
        with pytest.raises(llm_client.LlmSkipped, match="gone-model"):
            llm_client.summarize(HUB, "x", "why", feature="team-mirror", model="gone-model")
    assert hub.posts() == []
    assert "team-mirror" in caplog.text


def test_only_speech_models_served_skips(monkeypatch):
    hub = _Hub(monkeypatch, [_row("whisper", "whisper")])
    with pytest.raises(llm_client.LlmSkipped):
        llm_client.summarize(HUB, "x", "why", feature="t")
    assert hub.posts() == []


def test_image_call_never_swaps_in_a_text_model(monkeypatch):
    hub = _Hub(monkeypatch, [_row("qwen35_4b")])
    with pytest.raises(llm_client.LlmSkipped):
        llm_client.ask_with_images(HUB, "claude_sonnet", "sys", "q", ["AAAA"], feature="proof-judge",
                                   max_tokens=10, timeout=5)
    assert hub.posts() == []


def test_a_skip_warns_once_per_feature(monkeypatch, caplog):
    _Hub(monkeypatch, [_row("whisper", "whisper")])
    with caplog.at_level(logging.DEBUG, logger=llm_client.logger.name):
        for _ in range(3):
            with pytest.raises(llm_client.LlmSkipped):
                llm_client.summarize(HUB, "x", "why", feature="failure-summary")
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "failure-summary" in warnings[0].getMessage()


def test_an_unusable_model_list_sends_the_call_as_before(monkeypatch):
    hub = _Hub(monkeypatch, _Resp(404, {"detail": "nope"}))
    llm_client.summarize(HUB, "x", "why", feature="t")
    assert hub.posts()[0][2]["json"]["model"] == "claude-haiku-4-5"
    llm_client._models_cache.clear()
    hub = _Hub(monkeypatch, [])
    llm_client.summarize(HUB, "x", "why", feature="t")
    assert hub.posts()[0][2]["json"]["model"] == "claude-haiku-4-5"


def test_the_model_list_is_read_once_inside_its_window(monkeypatch):
    hub = _Hub(monkeypatch, [_row("claude-haiku-4-5")])
    for _ in range(3):
        llm_client.summarize(HUB, "x", "why", feature="t")
    assert len([c for c in hub.calls if c[1].endswith("/v1/models")]) == 1


def test_a_refusal_from_the_hub_is_logged_once_per_feature_with_its_reason(monkeypatch, caplog):
    _Hub(monkeypatch, [_row("claude-haiku-4-5")], chat=_Resp(400, {"detail": "unknown model 'x'"}))
    with caplog.at_level(logging.DEBUG, logger=llm_client.logger.name):
        for _ in range(3):
            with pytest.raises(llm_client.LlmError) as exc:
                llm_client.summarize(HUB, "x", "why", feature="team-mirror")
            assert exc.value.status == 400
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "team-mirror" in warnings[0].getMessage() and "unknown model 'x'" in warnings[0].getMessage()


def test_unreachable_hub_on_the_model_list_is_a_503(monkeypatch):
    def refuse(method, url, **kwargs):
        raise _loopback_http.requests.RequestException("refused")

    monkeypatch.setattr(_loopback_http.SESSION, "request", refuse)
    with pytest.raises(llm_client.LlmError) as exc:
        llm_client.summarize(HUB, "x", "why", feature="t")
    assert exc.value.status == 503
