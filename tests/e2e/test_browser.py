"""Exercise the React chat workspace with Chrome and isolated service fixtures."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import pytest
from playwright.sync_api import sync_playwright, expect

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_survey_restores_an_inactive_draft_without_sending_feedback_to_chat(tmp_path):
    token = "survey-token-fixture" * 3
    h = build_harness(tmp_path)
    calls = []
    h.model = SimpleNamespace(respond=lambda *args: calls.append(args) or {"content": "Answer ready."})
    with serve(create_app(h, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page(viewport={"width":390, "height":844})
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("Fix a bug")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            card = page.get_by_role("region", name="Session feedback")
            card.get_by_role("button", name="Bad").click()
            card.get_by_label("Feedback reason").select_option("verify")
            card.get_by_label("Optional feedback").fill("discard-me")
            card.get_by_text("Save rating").click()
            expect(card).to_contain_text("Recorded bad")
            expect(card).to_contain_text("Run offline Docker checks")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.reload()
            expect(card).to_contain_text("Recorded bad")
            card.get_by_role("button", name="Reject").click()
            expect(card).to_contain_text("rejected")
            expect(page.locator("#conversation")).not_to_contain_text("discard-me")
            assert len(calls) == 1
        finally:
            browser.close()
            h.store.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_chat_shares_one_file_and_shows_its_read_tool(tmp_path):
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true}')
    source = tmp_path / "source file.py"
    source.write_text("example_value = 37")
    token = "chat-file-browser-fixture" * 2
    harness = build_harness(tmp_path, config)
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill(f'/repo "{source}"')
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("Shared file for read-only browsing")
            page.get_by_role("button", name="Session details", exact=True).click()
            expect(page.get_by_role("dialog")).to_contain_text("repo__read")
            page.get_by_role("button", name="Close", exact=True).click()
            draft.fill("/tool repo__read {}")
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("example_value = 37")
        finally:
            browser.close()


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
            for control in ("Send", "Start voice", "Attach images", "Voice settings"):
                box = page.get_by_role("button", name=control).bounding_box()
                assert box and box["x"] >= 0 and box["x"] + box["width"] <= 390, control
            assert page.evaluate("[...document.querySelectorAll('.app-shell, .composer, .statusbar')]"
                                 ".every(e => e.scrollWidth <= e.clientWidth)")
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


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_agent_transcript_thinking_usage_and_mode_switch(tmp_path):
    """Live thinking, tool steps, the context meter and "yes, and accept edits" work end to end in the browser."""
    from time import sleep as pause
    from uuid import uuid4
    config = tmp_path / "config.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("value = 'old'\n")
    harness = build_harness(tmp_path / "data", config)
    script = [("repo__read", {"path": "app.py"}), ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}),
              ("repo__edit", {"path": "app.py", "old_text": "new", "new_text": "newer"})]

    class Model:
        def respond(self, messages, tools, on_text=None, on_progress=None):
            if on_progress:
                for chunk in ("Reading the file first.\n", "Then the value changes.\n"):
                    on_progress({"thinking": chunk})
                    pause(0.6)
            usage = {"prompt_tokens": 1200, "completion_tokens": 80, "cost": 0.0003}
            if not script:
                return {"content": "Changed the value.", "usage": usage}
            name, arguments = script.pop(0)
            return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(arguments)}}], "usage": usage}

    harness.model = Model()
    token = "browser-test-credential-" * 2
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"], headless=True)
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 900})
            page.goto(base)
            page.get_by_role("button", name="Connect to service").click()
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            page.get_by_role("button", name="New session", exact=True).click()
            expect(page.locator("#state")).to_contain_text("ready")
            page.get_by_label("Message", exact=True).fill(f'/repo "{project}"')
            page.get_by_role("button", name="Send", exact=True).click()
            expect(page.locator("#state")).to_contain_text("done")
            page.get_by_label("Message", exact=True).fill("change the value")
            page.get_by_role("button", name="Send", exact=True).click()
            expect(page.locator(".thinking.active")).to_contain_text("Thinking", timeout=10000)
            expect(page.locator(".working")).to_contain_text("esc to interrupt")
            page.screenshot(path=str(tmp_path / "thinking.png"))
            expect(page.locator("#proposal")).to_contain_text("new", timeout=15000)
            expect(page.locator(".tool-step").first).to_contain_text("Read")
            expect(page.locator(".context-meter").first).to_be_visible()
            page.screenshot(path=str(tmp_path / "approval.png"))
            page.get_by_role("button", name="Yes, and accept edits from now on").click()
            expect(page.locator("#state")).to_contain_text("done", timeout=20000)
            expect(page.get_by_label("Permission mode")).to_have_value("accept-edits")
            expect(page.locator(".turn-summary")).to_contain_text("model calls")
            expect(page.locator(".usage-footer")).to_contain_text("tokens")
            page.screenshot(path=str(tmp_path / "done.png"))
            assert (project / "app.py").read_text() == "value = 'newer'\n"
            page.get_by_label("Permission mode").select_option("plan")
            expect(page.get_by_label("Permission mode")).to_have_value("plan")
            page.get_by_role("button", name="Session details", exact=True).click()
            memory = page.locator(".memory-panel")
            expect(memory).to_contain_text("Compactions")
            expect(memory).to_contain_text("Saved preferences")
        finally:
            browser.close()
    if target := os.environ.get("NOVEX_SCREENSHOTS"):
        import shutil
        for name in ("thinking.png", "approval.png", "done.png"):
            shutil.copy(tmp_path / name, Path(target) / name)


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_the_browser_stays_signed_in_across_reloads_and_opens_terminal_links(tmp_path):
    import httpx
    token = "browser-sign-in-credential" * 2
    harness = build_harness(tmp_path)
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            page.get_by_role("button", name="Connect to service").click()
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            account = page.get_by_role("button", name="Workspace connection")
            expect(account).to_be_visible()
            # The page keeps no token; a reload is signed in by the HttpOnly cookie alone.
            assert token not in page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage) + document.cookie")
            page.reload()
            expect(account).to_be_visible()
            account.click()
            page.get_by_role("button", name="Sign out", exact=True).click()
            page.reload()
            expect(page.get_by_role("button", name="Connect to service")).to_be_visible()
            # A terminal link signs the browser in once and opens the requested chat.
            headers = {"Authorization": "Bearer " + token}
            sid = httpx.post(base + "/sessions", json={"command_id": "s", "timezone": "UTC"}, headers=headers).json()["id"]
            link = httpx.post(base + "/auth/link", json={"session": sid}, headers=headers).json()["path"]
            # A link preview loads the page first; the person's own click still signs in.
            assert httpx.get(base + link).status_code == 200
            page.goto(base + link)
            page.get_by_role("button", name="Sign in").click()
            expect(account).to_be_visible()
            assert page.url.endswith("/?session=" + sid)
            fresh = browser.new_page()
            fresh.goto(base + link)
            expect(fresh.get_by_role("alert")).to_contain_text("expired")
            # A signed-out browser, like a phone, shows the notice inside the sign-in dialog that covers the page.
            phone = browser.new_context().new_page()
            phone.goto(base + link)
            notice = phone.get_by_role("dialog").get_by_role("alert")
            expect(notice).to_contain_text("expired")
            expect(notice).to_contain_text("five minutes")
            phone.get_by_label("Service token").fill(token)
            phone.get_by_role("button", name="Connect", exact=True).click()
            expect(phone.get_by_role("dialog")).to_have_count(0)
            expect(phone.get_by_role("alert")).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_a_message_sent_while_the_saved_sign_in_loads_is_delivered_without_a_token_prompt(tmp_path):
    import threading
    import httpx
    token = "early-enter-credential" * 2
    harness = build_harness(tmp_path)
    harness.model = SimpleNamespace(respond=lambda *args: {"content": "Early reply"})
    # Tool discovery asks every MCP server and can take seconds; hold it until the reply is checked.
    release = threading.Event()
    listing = harness.tools
    harness.tools = lambda *args, **kwargs: (release.wait(20), listing(*args, **kwargs))[1]
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            cookie = httpx.post(base + "/auth/login", json={"token": token}, headers={"Origin": base}).cookies["novex_session"]
            context = browser.new_context()
            context.add_cookies([{"name": "novex_session", "value": cookie, "url": base}])
            page = context.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("Hello while loading")
            draft.press("Enter")
            # The saved sign-in is used: no token prompt, and the reply arrives before tools finish loading.
            expect(page.locator("#conversation")).to_contain_text("Early reply")
            expect(page.get_by_role("dialog")).to_have_count(0)
            release.set()
            page.get_by_role("button", name="Session details", exact=True).click()
            expect(page.get_by_role("dialog")).to_contain_text("Connected tools")
        finally:
            release.set()
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_the_task_step_lists_each_helper_with_its_role_and_result(tmp_path):
    from tests.integration.test_delegation import Counting, Lead, Registry
    from voice_agent.application.harness.subagent_manager import DelegatingRegistry
    token = "helpers-fixture" * 3
    harness = build_harness(tmp_path)
    harness.model = Lead(Counting(tokens=40), [{"objective": "audit login", "role": "security"}, "check prices"])
    harness.registry = DelegatingRegistry(Registry(), harness.model, reads=2,
                                          roles={"security": {"instructions": "Injection first."}})
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("Split this work")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            # The worker publishes helper results and the lead's answer in separate journal updates.
            conversation = page.locator("#conversation")
            expect(conversation).to_contain_text("2 of 2 helpers answered", timeout=15000)
            helpers = page.get_by_label("Helpers")
            expect(helpers.locator("li")).to_have_count(2)
            expect(helpers).to_contain_text("security")
            expect(helpers).to_contain_text("audit login")
            expect(helpers).to_contain_text("check prices")
            expect(helpers).to_contain_text("2 reads")
            expect(conversation).to_contain_text("Combined.", timeout=10000)
            if os.environ.get("HARNESS_TEST_SCREENSHOT"):
                page.screenshot(path=os.environ["HARNESS_TEST_SCREENSHOT"], full_page=True)
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_helper_proposals_wait_on_the_approval_card_and_skip_moves_to_the_next(tmp_path):
    from tests.integration.test_delegation import AREAS, CHANGES, Proposer
    from voice_agent.application.harness.subagent_manager import DelegatingRegistry
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true,'
                      '"verify":{"image":"python:3.12-slim","commands":{"test":"pytest -q"},"network":true}}')
    project = tmp_path / "project"
    (project / "web").mkdir(parents=True)
    (project / "api").mkdir()
    (project / "web" / "app.js").write_text("const title = 'Old';\n")
    (project / "api" / "server.py").write_text("PORT = 80\n")
    token = "helper-proposals" * 3
    harness = build_harness(tmp_path / "data", config)
    harness.model = Proposer(AREAS, CHANGES)
    harness.registry = DelegatingRegistry(harness.registry, harness.model, reads=3)
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill(f'/repo "{project}"')
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("Shared folder")
            draft.fill("Fix the title and the port")
            draft.press("Enter")
            card = page.get_by_role("group", name="Approval request")
            expect(card).to_contain_text("Proposed by helper 1")
            expect(card).to_contain_text("web/app.js")
            expect(page.get_by_label("Helpers")).to_contain_text("2 changes proposed")
            if os.environ.get("HARNESS_TEST_SCREENSHOT"):
                page.screenshot(path=os.environ["HARNESS_TEST_SCREENSHOT"], full_page=True)
            card.get_by_role("button", name="Skip this one").click()
            expect(card).to_contain_text("web/notes.md")
            card.get_by_role("button", name="No, tell Novex what to do").click()
            expect(card).to_have_count(0)
            assert (project / "web" / "app.js").read_text() == "const title = 'Old';\n"
            assert not (project / "web" / "notes.md").exists()
            draft.fill('/tool repo__verify {"check":"test"}')
            draft.press("Enter")
            expect(card).to_contain_text("Verify in Docker")
            expect(card).to_contain_text("pytest -q")
            expect(card).to_contain_text("network on")
            expect(card).to_contain_text("python:3.12-slim")
            expect(card).not_to_contain_text("Runs on your computer")
            card.get_by_role("button", name="Skip this one").click()
            expect(card).to_have_count(0)
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_operator_reconciles_an_interrupted_edit_in_the_dashboard(tmp_path):
    from tests.integration.test_permission_modes import Scripted, editing_harness, turn

    h, sid, root = editing_harness(tmp_path, Scripted())
    turn(h, sid, '/tool repo__edit {"path":"app.py","old_text":"old","new_text":"new"}')
    assert h.dispatch_one()
    state = h.decide("local", sid, "approve", h.get("local", sid)["revision"], "approved")
    state["status"] = "executing"
    assert h.store.advance("local", state, state["sequence"], "tool_started")
    h.store.recover()
    token = "recovery-browser-fixture" * 2
    with serve(create_app(h, {"local": token}, worker=False)) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base + "/?session=" + sid)
            page.get_by_role("textbox", name="Message", exact=True).fill("review")
            page.get_by_role("textbox", name="Message", exact=True).press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            button = page.get_by_role("button", name="I checked the outcome. Continue without retrying")
            button.click(timeout=12000)
            expect(button).to_have_count(0)
            assert h.get("local", sid)["status"] == "done" and "old" in (root / "app.py").read_text()
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_routing_picker_limits_the_session_through_the_shared_command_path(tmp_path):
    token = "routing-token-fixture" * 3
    h = build_harness(tmp_path)
    h.model = SimpleNamespace(respond=lambda *args: {"content": "Answer ready."})
    with serve(create_app(h, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("hello")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("Answer ready.")
            picker = page.get_by_label("Model routing")
            picker.select_option("local")
            expect(picker).to_have_value("local")
            sid, = [s["id"] for s in h.sessions("local")]
            assert h.get("local", sid)["routing"] == "local"
            page.reload()
            expect(page.get_by_label("Model routing")).to_have_value("local")
            page.get_by_label("Model routing").select_option("off")
            expect(page.get_by_label("Model routing")).to_have_value("off")
            assert "routing" not in h.get("local", sid)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        finally:
            browser.close()
            h.store.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_a_screenshot_stays_under_the_step_that_took_it_as_the_chat_continues(tmp_path):
    """Images sit with their tool step in the timeline, not pinned below the newest messages."""
    from tests.unit.test_agent_evaluation import PNG
    from voice_agent.application.ports import Tool
    shot = Tool("browser__browser_take_screenshot", "Screenshot", {"type": "object", "properties": {}}, "read", "b-shot")
    harness = build_harness(tmp_path)
    harness.registry = SimpleNamespace(discover=lambda: {shot.name: shot},
                                       invoke=lambda tool, arguments: {"content": ["Took a screenshot"],
                                                                       "artifacts": [{"name": "page.png", "base64": PNG}]})

    replies = [{"tool_calls": [{"id": "shot1", "type": "function", "function": {"name": shot.name, "arguments": "{}"}}]},
               {"content": "First answer."}, {"content": "Second answer."}]

    class Model:
        def respond(self, messages, tools, *args, **kwargs):
            return replies.pop(0)

    harness.model = Model()
    token = "artifact-placement-fixture" * 2
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("take a screenshot")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            draft.press("Enter")
            conversation = page.locator("#conversation")
            expect(conversation).to_contain_text("First answer.", timeout=15000)
            expect(page.locator(".artifact-image")).to_have_count(1, timeout=10000)
            draft.fill("thanks, anything else?")
            draft.press("Enter")
            expect(conversation).to_contain_text("Second answer.", timeout=15000)
            order = page.evaluate("""() => {
                const image = document.querySelector('.artifact-image');
                const step = document.querySelector('.tool-step');
                const later = [...document.querySelectorAll('.user-message')].at(-1);
                const before = (a, b) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
                return {afterStep: before(step, image), beforeNextMessage: before(image, later)};
            }""")
            assert order == {"afterStep": True, "beforeNextMessage": True}
            expect(page.locator(".artifact-image")).to_have_count(1)
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_an_attached_image_is_previewed_sent_with_the_message_and_stays_under_it(tmp_path):
    import base64
    token = "image-attach-fixture" * 3
    harness = build_harness(tmp_path)
    seen = []

    def respond(messages, *args, **kwargs):
        seen.append(sum(1 for m in messages if isinstance(m.get("content"), list)
                        for p in m["content"] if p.get("type") == "image_url"))
        return {"content": f"Reply {len(seen)}."}

    harness.model = SimpleNamespace(respond=respond)
    # A real 1x1 PNG, so the browser can decode the preview.
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
    (tmp_path / "bug.png").write_bytes(png)
    (tmp_path / "notes.gif").write_bytes(b"GIF89a")
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            page = browser.new_page()
            page.goto(base)
            draft = page.get_by_role("textbox", name="Message", exact=True)
            draft.fill("What is wrong here?")
            draft.press("Enter")
            page.get_by_label("Service token").fill(token)
            page.get_by_role("button", name="Connect", exact=True).click()
            expect(page.get_by_role("dialog")).to_have_count(0)
            picker = page.locator("#compose input[type=file]")
            picker.set_input_files(str(tmp_path / "notes.gif"))
            expect(page.get_by_label("Attached images")).to_have_count(0)
            picker.set_input_files(str(tmp_path / "bug.png"))
            preview = page.get_by_label("Attached images").get_by_role("img", name="bug.png")
            expect(preview).to_be_visible()
            expect(draft).to_have_value("What is wrong here?")
            page.get_by_role("button", name="Send").click()
            expect(page.locator("#conversation")).to_contain_text("Reply 1.")
            expect(page.get_by_label("Attached images")).to_have_count(0)
            sent = page.locator("#conversation .sent-images img")
            expect(sent).to_have_count(1)
            draft.fill("Thanks")
            draft.press("Enter")
            expect(page.locator("#conversation")).to_contain_text("Reply 2.")
            expect(sent).to_have_count(1)
            assert page.evaluate("document.querySelector('#conversation .sent-images img').naturalWidth") == 1
            assert seen == [1, 0], "the model saw the picture with its own request only"
        finally:
            browser.close()
            harness.store.close()


FAKE_SPEECH = """
window.__heard = [];
window.SpeechRecognition = class {
  start() {
    const said = window.__heard.length ? window.__heard.shift() : "";
    setTimeout(() => said ? this.onresult?.({results: [[{transcript: said}]]}) : this.onerror?.({error: "no-speech"}), 30);
  }
  abort() {}
};
Object.defineProperty(window, "speechSynthesis", {configurable: true,
  value: {cancel() {}, speak(line) { window.__spoken = (window.__spoken || []).concat(line.text); setTimeout(() => line.onend?.(), 10); }}});
"""


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_CHROME"), reason="requires headless Chrome")
def test_a_phone_approves_by_tap_sees_changes_made_elsewhere_and_approves_by_voice_only_after_yes(tmp_path):
    import time
    from uuid import uuid4
    from tests.integration.test_permission_modes import Scripted, editing_harness
    model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}),
                     ("repo__edit", {"path": "app.py", "old_text": "new", "new_text": "newer"}),
                     ("repo__edit", {"path": "app.py", "old_text": "newer", "new_text": "newest"}))
    harness, sid, project = editing_harness(tmp_path, model)
    token = "phone-approval-fixture" * 2

    def wait_for(check):
        for _ in range(200):
            state = harness.get("local", sid)
            if check(state):
                return state
            time.sleep(0.05)
        raise AssertionError(harness.get("local", sid)["status"])

    harness.turn("local", sid, "rename", harness.get("local", sid)["revision"], uuid4().hex)
    with serve(create_app(harness, {"local": token})) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["HARNESS_TEST_CHROME"])
        try:
            first = wait_for(lambda s: s["status"] == "awaiting_approval")
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.add_init_script(FAKE_SPEECH)
            page = context.new_page()
            assert page.request.post(base + "/auth/login", data={"token": token},
                                     headers={"Origin": base}).ok
            page.goto(base + "/?session=" + sid + "&approve=1")
            screen = page.get_by_role("dialog", name="Phone approval")
            expect(screen).to_contain_text("Novex needs your approval")
            expect(screen).to_contain_text("version " + str(first["revision"]))
            expect(screen).to_contain_text("app.py")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if os.environ.get("HARNESS_TEST_SCREENSHOT"):
                page.screenshot(path=os.environ["HARNESS_TEST_SCREENSHOT"])
            # A tap approves; the next proposal is shown without a warning.
            screen.get_by_role("button", name="Approve action").click()
            expect(screen).to_contain_text("+ newer")
            expect(screen.get_by_role("alert")).to_have_count(0)
            wait_for(lambda s: s["status"] == "awaiting_approval" and s["revision"] > first["revision"])
            assert (project / "app.py").read_text() == "value = 'new'\n"
            # Answered elsewhere (the terminal): the phone flags the newer proposal before anything more.
            second = harness.get("local", sid)
            harness.decide("local", sid, "approve", second["revision"], uuid4().hex)
            expect(screen.get_by_role("alert")).to_contain_text("The change was updated. Review it again.")
            expect(screen).to_contain_text("+ newest")
            screen.get_by_role("button", name="OK", exact=True).click()
            # Voice: "approve" is read back; silence instead of "yes" sends nothing.
            third = wait_for(lambda s: s["status"] == "awaiting_approval" and s["revision"] > second["revision"])
            page.evaluate("window.__heard.push('Approve.', '')")
            screen.get_by_role("button", name="Answer by voice").click()
            expect(screen.get_by_role("status")).to_contain_text("Not confirmed. Nothing was sent.")
            spoken = page.evaluate("window.__spoken")
            assert spoken == ["Approve Update to app.py, version " + str(third["revision"]) + "? Say yes to confirm."]
            assert harness.get("local", sid)["revision"] == third["revision"]
            page.evaluate("window.__heard.push('approve', 'Yes')")
            screen.get_by_role("button", name="Answer by voice").click()
            expect(screen).to_contain_text("Nothing is waiting")
            wait_for(lambda s: s["status"] == "done")
            assert (project / "app.py").read_text() == "value = 'newest'\n"
            screen.get_by_role("button", name="Open the chat").click()
            expect(screen).to_have_count(0)
            assert "approve=" not in page.url
            # The account panel offers notifications for this device.
            page.get_by_role("button", name="Open sidebar").click()
            page.get_by_role("button", name="Workspace connection").click()
            expect(page.get_by_role("region", name="Approval notifications")).to_contain_text("seconds")
        finally:
            browser.close()
