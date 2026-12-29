"""A sub-agent opens in place of the main chat: loaded only then, followed on the chat's own read, and left with
the main chat exactly as it was. Every transcript here is synthetic."""

from __future__ import annotations

import json as _json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Page, expect

from tests.e2e import _fake_clock
from tests.e2e.chat._support import _SID, _boot, _open_chat, _tick, _tool, _turn
from tests.e2e.fixtures.waits import OVERLAY_OPEN_MS, stable_eval

pytestmark = pytest.mark.smoke

_LISTED = [
    {"id": "agent-1", "call_id": "call-1", "name": "reader-one", "agent": "explore", "mode": "sync",
     "description": "Read one", "status": "running", "started_at": None, "ended_at": None},
    {"id": "agent-2", "call_id": "call-2", "name": "reader-two", "agent": "explore", "mode": "background",
     "description": "", "status": "done", "started_at": None, "ended_at": None},
]


class _SubAgents:
    """The sub-agent half of the server: the open read, and what rides the chat's live read."""

    def __init__(self, page: Page, tr) -> None:
        self.reads: list[str] = []
        self.entries = [_turn("user", "List what one.py defines.", 5010),
                        {**_tool("view", "one.py", "", 5020), "result": None}]
        self.agent = {**_LISTED[0], "model": "model-x", "effort": "low", "context_percent": 0, "ai_credits": 0.004}
        self.rev = 5030
        tr.extra = self._ride
        page.route(re.compile(r".*/sessions/" + _SID + r"/subagents(\?.*)?$"), self._open)

    def _part(self, after: int) -> dict:
        tail = next((e["offset"] for e in self.entries if e["kind"] == "tool_call" and e["result"] is None), self.rev)
        return {"agent": self.agent, "entries": [e for e in self.entries if e["offset"] >= after],
                "after": after, "tail": tail, "rev": self.rev, "partial": False}

    def _open(self, route) -> None:
        self.reads.append(route.request.url)
        asked = parse_qs(urlsplit(route.request.url).query).get("agent")
        body = {"available": True, "tool_errors": "reported", **self._part(0)} if asked else {
            "available": True, "subagents": _LISTED}
        if asked == ["agent-2"]:
            body["agent"] = _LISTED[1]
        route.fulfill(status=200, content_type="application/json", body=_json.dumps(body))

    def _ride(self, url: str) -> dict:
        q = parse_qs(urlsplit(url).query)
        if "agent" not in q or int(q["agent_rev"][0]) == self.rev:
            return {"subagents": _LISTED}
        return {"subagents": _LISTED, "subagent": self._part(int(q["agent_after"][0]))}


def _launch(call_id: str, name: str, offset: int) -> dict:
    return {**_tool("task", name, "ok", offset), "launch": {"call_id": call_id, "name": name}}


@pytest.mark.iphone
def test_a_subagent_opens_in_place_and_back_restores_the_main_chat(authed_page: Page, base_url: str) -> None:
    page = authed_page
    tr = _boot(page, base_url)
    for i in range(12):
        tr.append(_turn("user", f"question {i} " + "words " * 40, 300 + i * 20),
                  _turn("assistant", f"answer {i} " + "words " * 60, 310 + i * 20))
        if i == 5:
            tr.append(_launch("call-1", "reader-one", 415), _launch("call-2", "reader-two", 416))
    sub = _SubAgents(page, tr)
    _open_chat(page)
    line = page.get_by_role("button", name="Open sub-agent reader-one")
    expect(line).to_be_visible(timeout=OVERLAY_OPEN_MS)
    _tick(page, tr)
    # Nothing of any sub-agent is read, or asked for, before one is opened.
    assert sub.reads == [] and "agent=" not in "".join(tr.calls)

    line.scroll_into_view_if_needed()
    main_top = stable_eval(page.locator("#transcriptBody"), "el => el.scrollTop")
    assert main_top > 0
    page.locator("#chatComposeBar .composer-input").fill("half a thought")
    line.click()
    view = page.locator('[data-surface="terminal.subagent-view"]')
    expect(view.locator(".tr-prompt-item, .transcript-list > li").first).to_contain_text("List what one.py defines.")
    assert len(sub.reads) == 1 and page.locator("dialog[open]").count() == 0
    for hidden in ("#transcriptList", "#chatComposeBar", "#sessionMode"):
        expect(page.locator(hidden)).to_be_hidden()
    expect(view.locator(".terminal-title-text")).to_have_text("reader-one")
    expect(view.locator(".terminal-model")).to_have_text("model-x")
    # Rounded to nothing is not nothing; a figure the log lacks is not drawn at all.
    expect(view.locator(".context-ring")).to_have_text("<1% · <0.01 AIC")
    expect(view.locator(".subagent-facts")).to_have_text("low effort")
    # The header line stands off the first prompt by the gap the blocks below have between them.
    gaps = stable_eval(view.locator(".transcript-body"), """el => {
        const box = (n) => n.getBoundingClientRect();
        const items = el.querySelectorAll('.transcript-list > li');
        return [box(items[0]).top - box(el.querySelector('.subagent-head')).bottom,
                box(items[1]).top - box(items[0]).bottom];
    }""")
    assert gaps[0] == pytest.approx(12, abs=0.6) and gaps[1] == pytest.approx(gaps[0], abs=0.6)

    # The running step finishes and a reply lands on the chat's own read: no request of the view's own.
    view.evaluate("el => { el.querySelector('.transcript-list > li')._kept = 1; }")
    sub.entries[1] = _tool("view", "one.py", "1. one = 1", 5020)
    sub.entries.append(_turn("assistant", "one.py defines one.", 5040))
    sub.agent = {**sub.agent, "status": "done", "tool_calls": 1, "tokens": 9557, "duration_ms": 4434}
    sub.rev = 5050
    _tick(page, tr)
    expect(view.locator(".tr-reply")).to_have_text(re.compile("one.py defines one."))
    expect(view.locator(".tr-run")).to_have_count(1)
    expect(view.locator(".subagent-facts")).to_have_text("low effort · 1 tool call · 9,557 tokens · ran 0:04")
    assert view.evaluate("el => el.querySelector('.transcript-list > li')._kept") == 1
    assert len(sub.reads) == 1

    view.get_by_role("button", name="Sub-agent actions").click()
    names = page.locator(".terminal-menu [role=menuitem]").all_inner_texts()
    assert [n.strip() for n in names][:6] == [
        "Download snapshot", "Changed files", "Show repo diff", "Links", "Sub-agents", "Hide steps"]
    page.get_by_role("menuitem", name="Show sub-agents").click()
    page.locator("#subagentsBody").get_by_role("button", name="reader-two").click()
    expect(view.locator(".terminal-title-text")).to_have_text("reader-two")
    # This one's log carries no model, context or credits: no chip, no ring.
    expect(view.locator(".terminal-model")).to_be_hidden()
    expect(view.locator(".context-ring")).to_be_hidden()

    view.get_by_role("button", name="Back to the main agent").click()
    expect(view).to_have_count(0)
    expect(line).to_be_visible()
    assert stable_eval(page.locator("#transcriptBody"), "el => el.scrollTop") == pytest.approx(main_top, abs=1)
    expect(page.locator("#chatComposeBar .composer-input")).to_have_value("half a thought")
    _fake_clock.advance(page, 1)
    seen = len(tr.calls)
    _tick(page, tr)
    assert "agent=" not in "".join(tr.calls[seen:])
