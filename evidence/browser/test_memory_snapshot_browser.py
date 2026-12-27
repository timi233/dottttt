"""Real Desktop client + rendered Web memory controls, with synthetic model capture.

Run: CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_memory_snapshot_browser.py
Uses only disposable data and literal 127.0.0.1. No native Tk or real model claim.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import json
import os
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_store import memory_create_id, memory_match
from assistant_api import SYSTEM
from assistant_desktop import AssistantAPI as DesktopClient, BASE, thread_path
from server import ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[2]
MODEL = "memory-snapshot-synthetic"
NOTES = BASE + "/memory"
MODEL_PATH = "/v1/chat/completions"
TITLE_A, TITLE_B = "合成记忆测试甲", "合成记忆测试乙"
OLD = "PA-SYN-MEM-A11：周报先用三列表格。"
EDITED = "PA-SYN-MEM-B27：周报改用两段短文。"
KEEP = "PA-SYN-MEM-C64：保留前导零。"
A1, A2 = "ALPHA-QUESTION-1 这个合成用例如何开始？", "ALPHA-QUESTION-2 继续这个合成话题。"
B1, B2 = "BETA-QUESTION-1 另一个合成话题是什么？", "BETA-QUESTION-2 这个话题的下一句。"
REPLIES = dict(zip((A1, B1, B2, A2), ("合成回答甲一", "合成回答乙一", "合成回答乙二", "合成回答甲二")))
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]{1,5})/  \[local-model\]\r?$", re.M)


@contextmanager
def recording_model():
    first_arrived, release = Event(), Event()
    wire, lock = [], Lock()

    def captured():
        with lock:
            return tuple(wire)

    class Capture(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            current = payload["messages"][-1]["content"]
            if current.startswith("{"):
                current = json.loads(current)["user_message"]
            with lock:
                wire.append((self.path, payload))
            paused = current == A1
            if paused:
                first_arrived.set()
            success = (self.path == MODEL_PATH and current in REPLIES
                       and (not paused or release.wait(20)))
            body = ({"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": REPLIES[current]}}]} if success else {})
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(200 if success else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    with ThreadingHTTPServer(("127.0.0.1", 0), Capture) as server:
        runner = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        runner.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{MODEL_PATH}", first_arrived, release, captured
        finally:
            release.set()
            server.shutdown()
            runner.join(5)
            assert not runner.is_alive(), "capture failed to exit"


@contextmanager
def application(workspace, model_url, generation):
    """Launch the real server CLI as a separate process for every lifetime."""
    db = workspace / "assistant.sqlite"
    log = workspace / f"application-{generation}.log"
    with log.open("wb") as output:
        child = subprocess.Popen([
            sys.executable, "-B", "-u", str(ROOT / "server.py"), "--db", str(db),
            "--port", "0", "--model", MODEL, "--model-url", model_url,
        ], stdout=output, stderr=subprocess.STDOUT, cwd=workspace, env={
            **os.environ, "HOME": str(workspace), "USERPROFILE": str(workspace),
            "PYTHONUTF8": "1",
        })
        try:
            deadline = monotonic() + 20
            while monotonic() < deadline:
                match = READY.search(log.read_bytes())
                if child.poll() is not None:
                    raise AssertionError(f"server lifetime {generation} failed to start: exit {child.returncode}")
                if match:
                    yield int(match[1])
                    return
                sleep(.025)
            raise AssertionError(f"server lifetime {generation} never became ready")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


@contextmanager
def memory_page(browser, port):
    origin = f"http://127.0.0.1:{port}"
    ui = browser.new_context(viewport={"width": 1440, "height": 900})
    violations, errors, writes = [], [], []

    def guard(route):
        if route.request.url.startswith(origin + "/"):
            route.continue_()
        else:
            violations.append(True)
            route.abort()

    ui.route("**/*", guard)
    page = ui.new_page()
    page.on("pageerror", lambda _error: errors.append(True))
    page.on("request", lambda r: writes.append(r.post_data_json) if r.method == "POST"
            and r.url in (origin + NOTES, origin + NOTES + "/once") else None)
    try:
        response = page.goto(origin + "/assistant")
        assert response.status == 200
        expect(page.locator("#mode")).to_have_text("本机模型")
        page.locator("summary").filter(has_text="长期记忆").click()
        yield page, writes
        assert not violations and not errors, "unexpected browser egress or JavaScript error"
    finally:
        ui.close()


def memory_rows(page, texts):
    expect(page.locator("#memCount")).to_have_text(f"({len(texts)})")
    expect(page.locator("#memory li > p")).to_have_text(texts)


def select_and_send(page, title, text):
    page.get_by_role("button", name=title, exact=True).click()
    expect(page.locator("#chatTitle")).to_have_text(title)
    page.locator("#prompt").fill(text)
    page.locator("#send").click()
    expect(page.locator("#messages")).to_contain_text(REPLIES[text], timeout=8000)
    expect(page.locator("#prompt")).to_have_value("")


def answer_on_desktop(client, thread_id, text):
    return client.chat_post(thread_path(thread_id) + "/turns", {"id": str(uuid4()), "text": text})


def change_memory(page, note, *, edit=None, cancel=False):
    seen = []

    def dialog_handler(dialog):
        seen.append((dialog.type, dialog.default_value))
        if cancel:
            dialog.dismiss()
        elif edit is not None:
            dialog.accept(edit)
        else:
            dialog.accept()

    page.once("dialog", dialog_handler)
    button = "编辑记忆" if edit is not None else "删除记忆"
    page.locator("#memory li").filter(has_text=note).get_by_role("button", name=button).click()
    assert seen == ([("prompt", note)] if edit is not None else [("confirm", "")])


def model_call(record, notes, original, *remainder):
    path, request = record
    assert path == MODEL_PATH and request["model"] == MODEL and request["stream"] is False
    system, first, *following = request["messages"]
    assert system == {"role": "system", "content": SYSTEM} and first["role"] == "user"
    assert json.loads(first["content"]) == {"user_saved_reference_notes": notes, "user_message": original}
    assert following == [{"role": role, "content": text} for role, text in remainder]


def no_actions(client):
    view = client.request(BASE)
    assert not any(view[name] for name in ("actions", "drafts", "reminders", "followups", "alerts"))


def verify(browser, workspace, model_url, first_arrived, release, capture):
    with application(workspace, model_url, 1) as port, memory_page(browser, port) as (page, writes):
        native = DesktopClient(port)
        a = native.request(BASE + "/threads", {"title": TITLE_A})["id"]
        b = native.request(BASE + "/threads", {"title": TITLE_B})["id"]
        keep = native.request(NOTES, {"text": KEEP})
        page.reload()
        expect(page.locator("#mode")).to_have_text("本机模型")
        page.locator("summary").filter(has_text="长期记忆").click()
        memory_rows(page, [KEEP])

        page.locator("#memText").fill(OLD)
        page.get_by_role("button", name="保存记忆", exact=True).click()
        memory_rows(page, [OLD, KEEP])
        expect(page.locator("#notice")).to_have_text("记忆已保存。")
        old, retained = native.request(BASE)["memory"]
        assert old["text"] == OLD and retained == keep

        with ThreadPoolExecutor(max_workers=1) as pool:
            inflight = pool.submit(answer_on_desktop, native, a, A1)
            try:
                assert first_arrived.wait(8), "desktop request never reached the model"
                [initial] = capture()
                model_call(initial, [OLD, KEEP], A1)
                change_memory(page, OLD, edit=EDITED)
                memory_rows(page, [EDITED, KEEP])
                expect(page.locator("#notice")).to_have_text("记忆已更新。")
                edited = {**old, "text": EDITED}
                assert native.request(BASE)["memory"] == [edited, keep]
                assert not inflight.done() and capture() == (initial,), "the first request must still be held"
            finally:
                release.set()
            ready = inflight.result(timeout=8)
            assert ready["turn"]["state"] == "complete" and ready["messages"][-1]["text"] == REPLIES[A1]
        creation, change = writes
        assert set(creation) == {"text","request_id","creation_epoch"} and creation["text"] == OLD
        assert memory_create_id(creation["creation_epoch"],creation["request_id"]) == old["id"]
        assert change == {"id": old["id"], "text": EDITED,"if_match": memory_match(old["id"], OLD),
                          "epoch": creation["creation_epoch"]}

        select_and_send(page, TITLE_B, B1)
        first, second = capture()
        model_call(first, [OLD, KEEP], A1)
        model_call(second, [EDITED, KEEP], B1)
        no_actions(native)

    with application(workspace, model_url, 2) as port, memory_page(browser, port) as (page, writes):
        native = DesktopClient(port)
        epoch = native.request(BASE)["memory_create_epoch"]
        assert page.evaluate("state.memory_create_epoch") == epoch
        memory_rows(page, [EDITED, KEEP])
        assert native.request(BASE)["memory"] == [edited, keep] and len(capture()) == 2
        change_memory(page, EDITED, cancel=True)
        memory_rows(page, [EDITED, KEEP])
        assert writes == [] and native.request(BASE)["memory"] == [edited, keep]

        change_memory(page, EDITED)
        memory_rows(page, [KEEP])
        expect(page.locator("#notice")).to_have_text("记忆已删除。")
        assert writes == [{"id": old["id"], "delete": True, "if_match": memory_match(old["id"], EDITED), "epoch": epoch}]
        assert native.request(BASE)["memory"] == [keep]
        select_and_send(page, TITLE_B, B2)
        assert len(capture()) == 3
        model_call(capture()[-1], [KEEP], B1, ("assistant", REPLIES[B1]), ("user", B2))
        no_actions(native)

    with application(workspace, model_url, 3) as port, memory_page(browser, port) as (page, writes):
        native = DesktopClient(port)
        memory_rows(page, [KEEP])
        assert writes == [] and native.request(BASE)["memory"] == [keep] and len(capture()) == 3
        ready = answer_on_desktop(native, a, A2)
        assert ready["turn"]["state"] == "complete"
        assert len(capture()) == 4
        model_call(capture()[-1], [KEEP], A1, ("assistant", REPLIES[A1]), ("user", A2))
        for thread, texts in ((a, [A1, A2]), (b, [B1, B2])):
            rows = native.request(thread_path(thread))["messages"]
            assert [(row["role"], row["text"]) for row in rows] == [
                pair for text in texts for pair in (("user", text), ("assistant", REPLIES[text]))
            ]
        no_actions(native)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-memory-browser-") as tmp, recording_model() as model, sync_playwright() as pw:
        expect.set_options(timeout=6000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            verify(browser, Path(tmp), *model)
            print(f"PASS: Chromium {browser.version}; three application lifetimes, four exact requests; "
                  "edit during flight, delete cancel/confirm, post-delete omission and thread isolation.")
        finally:
            browser.close()
