"""Browser end-to-end flow against the running offline demo (`python scripts/dev.py test-e2e`).

add source -> watch progress -> inspect a passage -> ask in the customer chat -> see evidence ->
switch the fixture to v2 -> refresh -> updated answer and version -> outage refresh keeps serving.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright

BASE = os.environ.get("E2E_BASE_URL", "http://web:8080")
STATE_DIR = Path(os.environ.get("FIXTURE_STATE_DIR", "/fixture-state"))
SOURCE_NAME = "Northbridge Dental (e2e)"
IMPORT_TIMEOUT_MS = 180_000


def api(path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(
        f"{BASE}/api/v1{path}",
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def set_scenario(name: str) -> None:
    (STATE_DIR / "scenario").write_text(name, encoding="utf-8")


def server_mode() -> str:
    _, status = api("/system/status")
    return status["mode"]


def expect_facts(locator, *facts: str) -> None:
    """Live answers are worded by the model; check the facts rather than exact quoted lines."""
    for fact in facts:
        expect(locator).to_contain_text(fact, timeout=30_000)


@pytest.fixture(scope="module")
def browser() -> Browser:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture(scope="module", autouse=True)
def clean_demo_state():
    """Start from v1 content and no sources for the demo agent (deleted sources become history)."""
    set_scenario("v1")
    _, agents = api("/agents")
    agent_id = agents["items"][0]["id"]
    _, sources = api(f"/agents/{agent_id}/sources?limit=200")
    for source in sources["items"]:
        api(f"/sources/{source['id']}", method="DELETE")
    yield
    set_scenario("v1")


def ask(page: Page, question: str) -> None:
    before = page.get_by_test_id("assistant-answer").count()
    page.get_by_label("Message", exact=True).fill(question)
    page.get_by_role("button", name="Send").click()
    expect(page.get_by_test_id("assistant-answer")).to_have_count(before + 1, timeout=30_000)


def source_card(page: Page):
    return page.get_by_test_id("source-row").filter(has_text=SOURCE_NAME)


def wait_for_status(page: Page, text: str) -> None:
    expect(source_card(page)).to_contain_text(text, timeout=IMPORT_TIMEOUT_MS)


@pytest.mark.e2e
def test_offline_demo_flow(browser: Browser):
    admin = browser.new_page(viewport={"width": 1280, "height": 1000})
    errors: list[str] = []
    admin.on("pageerror", lambda exc: errors.append(str(exc)))

    # 1. Add Knowledge Sources and observe genuine progress.
    admin.goto(f"{BASE}/admin/sources")
    expect(admin.get_by_role("heading", name="Add Knowledge Sources")).to_be_visible()
    admin.get_by_label("Source name").fill(SOURCE_NAME)
    admin.get_by_label("Website URL").fill("http://clinic.fixture.test/")
    admin.get_by_label("Excluded path prefixes").fill("/blog")
    admin.get_by_role("button", name="Add source").click()
    expect(admin.get_by_text("Import started")).to_be_visible()
    expect(source_card(admin)).to_contain_text(re.compile(r"Importing|Ready"), timeout=30_000)
    wait_for_status(admin, "Ready with warnings")
    expect(source_card(admin)).to_contain_text("imported")

    # 2. Inspect a page and its passages.
    source_card(admin).get_by_role("link", name="Inspect").click()
    expect(admin.get_by_test_id("pages-table")).to_contain_text("EXCLUDED_PATH")
    admin.get_by_role("link", name="Opening hours").first.click()
    expect(admin.get_by_test_id("chunk").first).to_contain_text("Embedding text (with prefix)")
    expect(admin.get_by_text("Northbridge Dental (e2e) > Opening hours > Central branch").first).to_be_visible()

    # 3. Customer chat: separate experience, labelled when offline, answer with evidence.
    mode = server_mode()
    chat = browser.new_page(viewport={"width": 1100, "height": 1000})
    chat.goto(f"{BASE}/chat")
    if mode == "mock":
        expect(chat.get_by_test_id("mock-banner")).to_have_text(
            "Offline demo — scripted/extractive responses; no OpenAI calls."
        )
    else:
        expect(chat.get_by_label("Message", exact=True)).to_be_enabled()
        expect(chat.get_by_test_id("mock-banner")).to_have_count(0)
    expect(chat.get_by_text("Knowledge Sources")).to_have_count(0)  # no admin navigation
    ask(chat, "When does Central close on Friday?")
    answer = chat.get_by_test_id("assistant-answer").last
    expect_facts(answer, "08:00–20:00" if mode == "mock" else "20:00")
    citation = answer.get_by_test_id("citation").first
    expect(citation.get_by_role("link", name="Opening hours")).to_have_attribute("href", "http://clinic.fixture.test/hours")
    expect(citation).to_contain_text("From website version 1")

    # 4. Refresh with changed website content (v2): updated hours and version.
    set_scenario("v2")
    admin.goto(f"{BASE}/admin/sources")
    source_card(admin).get_by_role("button", name="Refresh").click()
    expect(source_card(admin)).to_contain_text("Active version: v2", timeout=IMPORT_TIMEOUT_MS)
    wait_for_status(admin, "Ready with warnings")
    ask(chat, "What are the Central branch's Saturday hours?")
    updated = chat.get_by_test_id("assistant-answer").last
    expect_facts(updated, "10:00", "14:00")
    expect(updated.get_by_test_id("citation").first).to_contain_text("From website version 2")

    # 5. A failing refresh keeps serving the previous version, and says so.
    set_scenario("outage")
    source_card(admin).get_by_role("button", name="Refresh").click()
    wait_for_status(admin, "Serving version 2; latest refresh failed")
    ask(chat, "What are the Central branch's Saturday hours?")
    expect_facts(chat.get_by_test_id("assistant-answer").last, "10:00", "14:00")

    # 6. Trace view is admin-only and shows the evidence.
    admin.goto(f"{BASE}/admin/traces")
    admin.get_by_role("link", name="Trace", exact=True).first.click()
    expect(admin.get_by_text("Knowledge snapshot")).to_be_visible()
    assert errors == []
