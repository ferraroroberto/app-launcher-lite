"""Settings > Data structure, walked inside the Settings sheets test: the rows,
the vendored sheet inside the app's own sheet styles, its list and diagram, and
Copy Mermaid. The viewer's behaviour is proven in project-scaffolding; this
proves the app's wiring leaves it whole. ``/api/schema`` is mocked."""

from __future__ import annotations

import json
import re

from playwright.sync_api import Page, expect

from tests.e2e._surface import surface


def _column(name: str, pk: int = 0) -> dict:
    return {"name": name, "type": "INTEGER", "pk": pk, "not_null": False, "generated": False}


_DATABASES = [
    {"id": "jobs", "label": "Job runs", "state": "ok", "reason": None,
     "tables": [
         {"name": "jobs", "kind": "table", "indexes": [], "columns": [_column("id", 1)]},
         {"name": "runs", "kind": "table", "indexes": [], "columns": [_column("id", 1), _column("job_id")]},
     ],
     "links": [{"from": "runs", "columns": ["job_id"], "to": "jobs", "to_columns": ["id"], "kind": "inferred",
                "one": False, "optional": True, "known": True}]},
    {"id": "usage", "label": "Usage log", "state": "unknown", "reason": "missing", "tables": None, "links": None},
]

# The plain-http page: the clipboard API refuses, so the copy goes through a
# selected textarea. Recorded on the copy event, which says what was taken.
_NO_CLIPBOARD_API = """() => {
  navigator.clipboard.writeText = () => Promise.reject(new Error('not a secure context'));
  document.addEventListener('copy', () => { window.__copied = document.activeElement.value || ''; });
}"""


def mock_schema(page: Page) -> list:
    """Answer ``/api/schema``; the returned list holds each ask's auth header."""
    asked: list = []

    def _schema(route):
        asked.append(route.request.headers.get("authorization", ""))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"databases": _DATABASES}))

    page.route(re.compile(r".*/api/schema$"), _schema)
    return asked


def _inside_the_screen(page: Page, selector: str) -> None:
    box, size = page.locator(selector).bounding_box(), page.viewport_size
    assert box and size
    assert box["x"] >= 0 and box["x"] + box["width"] <= size["width"], (selector, box, size)
    assert box["y"] >= 0 and box["y"] + box["height"] <= size["height"], (selector, box, size)


def walk_data_structure(page: Page, asked: list) -> None:
    rows = page.locator("#dataStructure .data-structure-row")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("2 tables")
    expect(rows.last).to_contain_text("Unknown")
    assert asked and all(value.startswith("Bearer ") for value in asked)

    rows.first.click()
    sheet = page.locator(".data-structure-sheet")
    expect(sheet).to_contain_text("runs")
    page.evaluate(_NO_CLIPBOARD_API)
    sheet.locator(".schema-copy").click()
    page.wait_for_function("() => (window.__copied || '').startsWith('erDiagram')")
    sheet.locator('[data-view="diagram"]').click()
    expect(sheet.locator(".schema-box")).to_have_count(2)
    surface(page, "settings.data-structure")
    for part in (".data-structure-sheet", ".data-structure-sheet .detail-card", ".data-structure-sheet .schema-done"):
        _inside_the_screen(page, part)
    # The card fills the sheet: no strip of the page shows under its Done.
    assert page.evaluate(
        "(d => Math.abs(d.getBoundingClientRect().bottom - d.firstElementChild.getBoundingClientRect().bottom))"
        "(document.querySelector('.data-structure-sheet'))"
    ) <= 1
    assert page.evaluate("(b => b.scrollWidth <= b.clientWidth)(document.querySelector('.schema-body'))")

    sheet.locator('.schema-box[data-table="runs"]').click()
    expect(sheet.locator(".schema-title")).to_have_text("runs")
    expect(sheet.locator(".schema-link")).to_contain_text("Inferred from the column name")
    sheet.locator(".schema-done").click()
    expect(sheet).to_be_hidden()

    rows.last.click()
    expect(sheet).to_contain_text("does not exist yet, or was moved")
    expect(sheet.locator(".schema-retry")).to_be_visible()
    sheet.locator(".schema-close").click()
    expect(sheet).to_be_hidden()
