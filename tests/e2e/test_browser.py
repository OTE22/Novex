"""Exercise the React chat workspace with Chrome and isolated service fixtures."""
import json
import os
from types import SimpleNamespace
import pytest
from playwright.sync_api import sync_playwright, expect

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_mobile_draft_keyboard_and_conversation_search(tmp_path):
    token = "mobile-chat-fixture" * 3
    harness = build_harness(tmp_path)
    harness.model = SimpleNamespace(respond=lambda *args: {
        "content": "## Agenda\n\n```text\nReview goals\n```\n\n![diagram](/private-image)"
    })
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(base)
            expect(page.get_by_role("heading", name="How can I help?")).to_be_visible()
            expect(page.get_by_role("button", name="Open sidebar")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Make a plan").click()
            draft = page.get_by_role("textbox", name="Message", exact=True)
            expect(draft).to_have_value("Help me plan ")
            draft.fill("Plan a meeting")
            draft.press("Shift+Enter")
            draft.press("End")
            draft.press("x")
            expect(draft).to_have_value("Plan a meeting\nx")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            expect(draft).to_have_value("Plan a meeting\nx")
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("Plan a meeting")
            expect(draft).to_have_value("")
            sid = page.evaluate("new URL(location.href).searchParams.get('session')")
            assert harness.get("local", sid)["history"][0]["content"] == "Plan a meeting\nx"
            expect(page.get_by_role("heading", name="Agenda")).to_be_visible()
            expect(page.locator("#conversation pre code")).to_have_text("Review goals\n")
            expect(page.get_by_role("link", name="diagram")).to_have_attribute("href", "/private-image")
            expect(page.locator("#conversation img")).to_have_count(0)
            page.keyboard.press("Control+k")
            page.get_by_label("Search conversations").fill("meeting")
            page.get_by_role("dialog").get_by_role("button", name="Plan a meeting").click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            assert page.evaluate("localStorage.length + sessionStorage.length") == 0
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_dashboard_opens_session_from_terminal_link(tmp_path):
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"providers": {"test": {"base_url": "http://localhost:1/v1",
        "token_env": "NOVEX_BROWSER_FIXTURE_KEY", "models": ["team/chat"]}}}))
    harness = build_harness(tmp_path, config)
    target = harness.start("local", "UTC", "target")["id"]
    harness.manage("local", target, "rename", "Selected conversation", 0, "rename")
    harness.turn("local", target, "chosen from the terminal", 1, "turn")
    harness.start("local", "UTC", "more-recent")
    token = "x" * 32
    with serve(create_app(harness, {"local": token}, worker=False)) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"], headless=True)
        try:
            page = browser.new_page()
            page.goto(base + "/?session=" + target)
            expect(page).to_have_title("Novex workspace")
            expect(page.locator("#agentName")).to_have_text("Novex")
            page.get_by_role("button", name="Connect to service").click()
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("button", name="Selected conversation")).to_be_visible()
            expect(page.locator("#state")).to_contain_text("queued")
            page.get_by_role("button", name="Runtime configuration").click()
            page.get_by_label("Model provider").select_option("test")
            key = page.get_by_label("Provider API key")
            expect(key).to_have_attribute("type", "password")
            key.fill("browser-fixture-key")
            page.get_by_role("button", name="Save key").click()
            expect(page.locator("#modelNotice")).to_have_text("1 model")
            page.get_by_label("Primary model").fill("test/team/chat")
            page.get_by_role("button", name="Use model").click()
            expect(page.locator("#modelNotice")).to_have_text("Active model: test/team/chat")
            page.get_by_role("button", name="Close", exact=True).click()
            state = harness.get("local",target)
            harness.decide("local",target,"cancel",state["revision"],"cancel")
            harness.manage("local",target,"delete","",state["revision"],"delete")
            expect(page.locator("#state")).to_contain_text("Session removed")
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="set HARNESS_TEST_CHROME to a Chrome executable")
def test_control_center_approval_and_live_sync(tmp_path, provider):
    url, calls = provider
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"servers":{"notes":{"url":url,"tools":{"add_note":"confirm"}}}}))
    harness = build_harness(tmp_path,config)
    token = "browser-test-credential-" * 2
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"], headless=True)
        try:
            page = browser.new_page()
            page.goto(base)
            page.get_by_role("button", name="Connect to service").click()
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            page.get_by_role("button", name="New session",exact=True).click()
            expect(page.locator("#state")).to_contain_text("ready")
            page.get_by_label("Message", exact=True).fill('/tool notes__add_note {"text":"hello"}')
            page.get_by_role("button", name="Send",exact=True).click()
            expect(page.locator("#proposal")).to_contain_text("hello",timeout=10000)
            page.get_by_role("button",name="Approve action").click()
            expect(page.locator("#state")).to_contain_text("done",timeout=10000)
            page.get_by_role("button", name="Session details").click()
            expect(page.locator("#activity")).to_contain_text("tool_completed")
            page.get_by_role("button",name="Replay session").click()
            expect(page.locator("#scrub")).to_be_visible()
            expect(page.locator("#state")).to_contain_text("ready")
            page.get_by_role("button",name="Return to live").click()
            expect(page.locator("#state")).to_contain_text("done")
            assert calls == [("write","hello")]
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_browser_webrtc_microphone_reaches_shared_session(tmp_path, monkeypatch):
    import asyncio
    pytest.importorskip("aiortc")
    from voice_agent.infrastructure.stt.deepgram import DeepgramSTT

    async def fixture_transcribe(self, transport, language, rate):
        frame = await asyncio.wait_for(transport.receive_bytes(), timeout=10)
        assert language == "en" and rate == 16000 and len(frame) == 2048
        await transport.send_json({"kind": "partial", "text": "Browser microphone"})
        await transport.send_json({"kind": "final", "text": "Browser microphone received"})
        while True:
            await transport.receive_bytes()

    monkeypatch.setenv("DEEPGRAM_API_KEY", "local-speech-fixture")
    monkeypatch.setenv("VOICE_AGENT_WEBRTC", "1")
    monkeypatch.setattr(DeepgramSTT, "transcribe", fixture_transcribe)
    token = "local-browser-test-credential" * 2
    harness = build_harness(tmp_path)
    sid = harness.start("local", "UTC", "create")["id"]
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"], headless=True,
            args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
        try:
            page = browser.new_page(permissions=["microphone"])
            page.goto(base)
            page.get_by_role("button", name="Connect to service").click()
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.locator("#state")).to_contain_text("ready")
            page.get_by_role("button", name="Voice settings").click()
            page.get_by_label("WebRTC", exact=True).check()
            page.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("button", name="Start voice").click()
            expect(page.locator("#conversation")).to_contain_text("Browser microphone received", timeout=25000)
            assert harness.get("local", sid)["history"][0]["content"] == "Browser microphone received"
        finally:
            browser.close()
