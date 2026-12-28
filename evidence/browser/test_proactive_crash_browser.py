"""A real Workbench process crash, restored task alerts, and a lost read receipt.

Run: CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_proactive_crash_browser.py
Only disposable loopback hosts and fixed synthetic model replies. No files uploaded.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI as DesktopClient, BASE
from desktop import ClientError
from server import ThreadingHTTPServer


ROOT = Path(__file__).resolve().parents[2]
MODEL = "proactive-crash-synthetic"
MODEL_PATH = "/v1/chat/completions"
ALERTS = BASE + "/alerts"
FIRST = "合成纯文本任务：运行中的进程被中断"
SECOND = "合成纯文本任务：旧启动中排队，不能自动发送"
THIRD = "合成纯文本任务：重启后新提交的任务"
RESULT = "合成模型的固定结果：仅用于核对通知链接。"
LATE = "合成的迟到回复：不能给中断任务生成成功通知。"
RECENT_TASK_LIMIT = 100
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]+?)/  \[local-model\]\r?$", re.M)


@contextmanager
def model_capture():
    # SECOND must never be observed by the provider, even during restart.
    started = {FIRST: Event(), THIRD: Event()}
    release = {FIRST: Event(), THIRD: Event()}
    late_attempt = Event()
    received, lock = [], Lock()

    def calls():
        with lock:
            return tuple(received)

    class Capture(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = json.loads(request["messages"][-1]["content"])
            task = content.get("任务")
            # Record an unknown shape categorically: no arbitrary body output.
            known = (self.path == MODEL_PATH and request["model"] == MODEL and request["stream"] is False
                     and set(content) == {"任务", "附件"} and content["附件"] == [] and task in started)
            with lock:
                received.append(task if known else "unexpected")
            if known:
                started[task].set()
            success = known and release[task].wait(25)
            text = LATE if task == FIRST else RESULT
            body = ({"choices": [{"finish_reason": "stop", "message": {"content": text}}]} if success else {})
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(200 if success else 503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)
            except OSError:
                pass  # Expected when the killed process has already lost its socket.
            finally:
                if task == FIRST and success:
                    late_attempt.set()

    with ThreadingHTTPServer(("127.0.0.1", 0), Capture) as server:
        runner = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        runner.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{MODEL_PATH}", started, release, late_attempt, calls
        finally:
            for gate in release.values():
                gate.set()
            server.shutdown()
            runner.join(5)
            assert not runner.is_alive(), "synthetic provider did not stop"


def _startup_detail(logfile, dbfile, child):
    # Keep the existing gate. Read a bounded prefix for categorical failure
    # evidence only; do not print paths, ports, URLs, errors or child output.
    try:
        with logfile.open("rb") as reader:
            output = reader.read(4097)
        prefix = output[:4096]
        if READY.search(prefix):
            status = "ready_marker_at_failure"
        elif b"Local Assistant:" in prefix:
            status = "unmatched_banner"
        elif b"Traceback (most recent call last):" in prefix or "启动失败：".encode("utf-8") in prefix:
            status = "startup_error"
        else:
            status = "other_output" if prefix else "empty"
        log_state = f"{status}, log_bytes={min(len(output), 4096)}" + ("+" if len(output) > 4096 else "")
    except OSError:
        log_state = "log_unreadable"
    try:
        dbfile.stat()
        db_state = "present"
    except FileNotFoundError:
        db_state = "absent"
    except OSError:
        db_state = "unknown"
    code = child.poll()
    process = "alive" if code is None else f"exit_code={code}"
    return f"{process}; {log_state}; dbfile={db_state}"


@contextmanager
def application(folder, model_url, generation):
    # Every launch is the unmodified production CLI in a real child OS process.
    logfile = folder / f"instance-{generation}.log"
    dbfile = folder / "assistant.sqlite"
    with logfile.open("wb") as stream:
        child = subprocess.Popen([
            sys.executable, "-B", "-u", str(ROOT / "server.py"), "--db", str(dbfile),
            "--port", "0", "--model", MODEL, "--model-url", model_url,
        ], stdout=stream, stderr=subprocess.STDOUT, cwd=folder,
            env={**os.environ, "HOME": str(folder), "USERPROFILE": str(folder), "PYTHONUTF8": "1"})
        try:
            start = monotonic()
            end = start + 20
            polls, last_read, max_gap, max_read = 0, start, 0.0, 0.0
            while (now := monotonic()) < end:
                max_gap = max(max_gap, now - last_read)
                match = READY.search(logfile.read_bytes())
                last_read = monotonic()
                max_read = max(max_read, last_read - now)
                polls += 1
                if child.poll() is not None:
                    raise AssertionError(f"server lifetime {generation} exited before readiness "
                                         f"({_startup_detail(logfile, dbfile, child)})")
                if match:
                    yield int(match[1]), child
                    return
                sleep(.025)
            # Distinguish slow fixture polling/file reads from a marker found
            # only after the deadline. In no case can diagnostics admit a launch.
            max_gap = max(max_gap, now - last_read)
            last_ms = round((last_read - start) * 1000) if polls else "none"
            timing = (f"polls={polls}, last_read_end_ms={last_ms}, max_no_read_ms={round(max_gap * 1000)}, "
                      f"max_read_ms={round(max_read * 1000)}, deadline_overshoot_ms={round((now - end) * 1000)}")
            raise AssertionError(f"server lifetime {generation} did not reach readiness "
                                 f"({_startup_detail(logfile, dbfile, child)}; {timing})")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


@contextmanager
def browser_tab(browser, port):
    origin = f"http://127.0.0.1:{port}"
    context = browser.new_context(viewport={"width": 1365, "height": 900})
    violations, errors = [], []

    def only_origin(route):
        if not route.request.url.startswith(origin + "/"):
            violations.append(True)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", only_origin)
    context.on("weberror", lambda _error: errors.append(True))
    page = context.new_page()
    try:
        yield page, origin
        assert not violations and not errors, "unexpected browser page request or JavaScript error"
    finally:
        context.close()


def create_pure_text(page, label):
    expect(page.locator("#textMode")).to_be_visible()
    page.locator("#textOnly").check()
    page.locator("#prompt").fill(label)
    started, observed = monotonic(), []
    endpoint = page.url.rstrip("/") + "/api/tasks"

    def record(stage, request):
        if request.url == endpoint and request.method in ("POST", "GET") and len(observed) < 24:
            observed.append(f"{round((monotonic()-started)*1000)}ms:{request.method}:{stage}")

    # Only fixed phases and elapsed times. Do not read any body, URL, task ID,
    # prompt or connection at failure, and don't add a request or retry.
    listeners = {
        "request": lambda req: record("requested", req),
        "response": lambda res: record(f"headers-{res.status}", res.request),
        "requestfinished": lambda req: record("finished", req),
        "requestfailed": lambda req: record("failed", req),
    }
    for event, callback in listeners.items():
        page.on(event, callback)
    try:
        page.locator("#create").click()
        expect(page.locator("#instruction")).to_have_text(label)
        expect(page.locator("#counts")).to_have_text("纯文本任务（无附件）")
    except Exception as exc:
        exc.add_note(f"Workbench pure-text create browser phases: {observed}")
        raise
    finally:
        for event, callback in listeners.items():
            page.remove_listener(event, callback)


def alert_rows(client):
    return client.request(BASE)["alerts"]


def assert_cards(rows, outcomes):
    assert len(rows) == len(outcomes)
    assert {(row["id"], row["task_id"], row["outcome"], row["state"]) for row in rows} == {
        ("task:" + key, key, outcome, "unread") for key, outcome in outcomes
    }


def wait_terminal(client, key, expected):
    until = monotonic() + 8
    while monotonic() < until:
        row = client.task(key)
        if row["state"] in ("complete", "failed"):
            assert row["state"] == expected
            return row
        sleep(.025)
    raise AssertionError("synthetic task did not reach the expected terminal state")


def alert_link(page, label, task, completed, *, unread_task_ids):
    card = page.locator("#alerts li").filter(has_text=label)
    expect(card).to_have_count(1)
    prefix = "任务结果已就绪" if completed else "任务未完成"
    caption = card.locator("p:not(.task-notice-cue):not(.task-notice-full)")
    expect(caption).to_have_text(f"{prefix} · {label}")
    same_head = {key for key in unread_task_ids if key[:8] == task[:8]}
    assert task in same_head
    cue = task if len(same_head) > 1 else task[:8]
    expect(card.locator("p.task-notice-cue")).to_have_text("任务 " + cue)
    expect(card.locator("p.task-notice-full")).to_have_text("完整编号：" + task)
    link = card.get_by_role("link", name="查看结果（新标签页）" if completed else "查看任务（新标签页）", exact=True)
    expect(link).to_have_attribute("href", "/#task=" + task)
    return card, link


@contextmanager
def open_notice_task(page, link, expected_url):
    current = page.url
    link.focus()
    deadline = monotonic() + 5
    with page.expect_popup(timeout=5000) as created:
        page.keyboard.press("Enter")
    task_page = created.value
    try:
        # Popup creation can precede the target document's execution context.
        # Wait for this exact task's real document, not its initial empty document.
        remaining = (deadline - monotonic()) * 1000
        assert remaining > 0, "task popup did not load within the 5-second budget"
        task_page.wait_for_url(expected_url, wait_until="domcontentloaded", timeout=remaining)
        assert task_page.url == expected_url
        assert task_page.evaluate("window.opener === null")
        assert page.url == current
        yield task_page
    finally:
        task_page.close()
    expect(link).to_be_focused()


def select_draft_thread(page, thread):
    selector = page.locator(f"#threads button[data-thread-id='{thread}']")
    selector.click()
    expect(selector).to_have_attribute("aria-current", "true")
    expect(page.locator("#prompt")).to_be_focused()


def download_result(page):
    with page.expect_download() as event:
        page.locator("#downloadResult").click()
    download = event.value
    assert download.suggested_filename == "workbench-result.md"
    return download.path().read_bytes()


def push_result_out_of_recent_list(client, excluded):
    # Leave 100 newer tasks deliberately collecting: create them through the
    # real application API without files, processing, alerts or direct SQL.
    created = set()
    for index in range(RECENT_TASK_LIMIT):
        task = client.create(f"合成任务列表边界：未提交附件 {index + 1:03}", 1)
        assert task["state"] == "collecting" and task["ready"] == 0
        created.add(task["batch_id"])
    assert len(created) == RECENT_TASK_LIMIT
    assert created.isdisjoint(excluded)
    assert {task["batch_id"] for task in client.tasks()} == created
    return created


def check_old_result(page, origin, task_id, markdown):
    assert page.url == origin + "/#task=" + task_id
    expect(page.locator("#instruction")).to_have_text(THIRD)
    expect(page.locator("#state")).to_have_text("已完成")
    expect(page.locator("#result")).to_have_text(RESULT)
    active = page.locator('#list button[aria-current="true"]')
    expect(active).to_have_count(1)
    expect(active).to_contain_text(THIRD)
    assert download_result(page) == markdown, "old task link did not lead to the original export bytes"


def verify(browser, folder, model_url, started, release, late_attempt, calls):
    with application(folder, model_url, 1) as (port, child):
        native = DesktopClient(port)
        with browser_tab(browser, port) as (page, origin):
            page.goto(origin + "/")
            create_pure_text(page, FIRST)
            assert started[FIRST].wait(7) and calls() == (FIRST,)
            page.locator("#new").click()
            create_pure_text(page, SECOND)
            keys = {row["instruction"]: row["batch_id"] for row in native.tasks()}
            assert set(keys) == {FIRST, SECOND}
            interrupted, queued = keys[FIRST], keys[SECOND]
            assert native.task(interrupted)["state"] == "running"
            assert native.task(queued)["state"] == "queued"
            page.goto(origin + "/assistant")
            expect(page.locator("#alertCount")).to_have_text("(0)")
            expect(page.locator("#alerts")).to_contain_text("暂无未读通知。")
            assert alert_rows(native) == []
        # All browser clients are closed and the model hasn't replied.
        assert child.poll() is None and calls() == (FIRST,)
        child.kill()
        assert child.wait(6) != 0

    with application(folder, model_url, 2) as (port, _child):
        native = DesktopClient(port)
        failed = wait_terminal(native, interrupted, "failed")
        refused = wait_terminal(native, queued, "failed")
        old_alerts = {(interrupted, "failed"), (queued, "failed")}
        assert failed["result"] is None and "上次服务中断" in failed["error"]
        assert refused["result"] is None and "未发送给模型" in refused["error"]
        assert calls() == (FIRST,), "a previous-boot queued task must not reach the provider"
        assert_cards(alert_rows(native), old_alerts)
        # The old provider attempts to write after the original process died.
        release[FIRST].set()
        assert late_attempt.wait(4)
        assert native.task(interrupted) == failed and native.task(queued) == refused
        assert_cards(alert_rows(native), old_alerts)

        # A real click creates a fresh task in the new service lifetime. Close
        # every tab before releasing that provider's reply to cover background
        # completion without treating a previous-boot queue as a grant.
        with browser_tab(browser, port) as (page, origin):
            page.goto(origin + "/")
            create_pure_text(page, THIRD)
            keys = {row["instruction"]: row["batch_id"] for row in native.tasks()}
            assert set(keys) == {FIRST, SECOND, THIRD}
            fresh = keys[THIRD]
            assert started[THIRD].wait(7) and calls() == (FIRST, THIRD)
            assert native.task(fresh)["state"] == "running"
            assert_cards(alert_rows(native), old_alerts)
        release[THIRD].set()
        complete = wait_terminal(native, fresh, "complete")
        assert complete["result"] == {"mode": "local-model", "text": RESULT, "files": []}
        assert calls() == (FIRST, THIRD)
        new_alerts = old_alerts | {(fresh, "complete")}
        assert_cards(alert_rows(native), new_alerts)

        # These drafts are UI-only; opening an alert must leave both the
        # current editor and another conversation's parked draft intact.
        first, second = [native.request(BASE + "/threads", {"title": "合成通知草稿 " + name})["id"]
                         for name in ("甲", "乙")]
        with browser_tab(browser, port) as (page, origin):
            writes = []
            page.context.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
            page.goto(origin + "/assistant")
            expect(page.locator("#alertCount")).to_have_text("(3)")
            prompt = page.locator("#prompt")
            select_draft_thread(page, first)
            prompt.fill("甲会话尚未发送")
            select_draft_thread(page, second)
            prompt.fill("乙会话尚未发送")
            for label, key, error in ((FIRST, interrupted, "上次服务中断"), (SECOND, queued, "未发送给模型")):
                _, failure_link = alert_link(page, label, key, False, unread_task_ids={interrupted, queued, fresh})
                with open_notice_task(page, failure_link, origin + "/#task=" + key) as task_page:
                    expect(task_page.locator("#instruction")).to_have_text(label)
                    expect(task_page.locator("#state")).to_have_text("失败")
                    expect(task_page.locator("#hint")).to_contain_text(error)
                    expect(task_page.locator("#result")).to_be_hidden()
                    expect(task_page.locator("#downloadResult")).to_be_hidden()

            _, result_link = alert_link(page, THIRD, fresh, True, unread_task_ids={interrupted, queued, fresh})
            with open_notice_task(page, result_link, origin + "/#task=" + fresh) as task_page:
                expect(task_page.locator("#instruction")).to_have_text(THIRD)
                expect(task_page.locator("#state")).to_have_text("已完成")
                expect(task_page.locator("#result")).to_have_text(RESULT)
                markdown = download_result(task_page)
            export = markdown.decode("utf-8")
            assert export.count(RESULT) == 1 and "本机模型结果" in export
            assert "无附件：这是一项纯文本任务。" in export and LATE not in export
            expect(prompt).to_have_value("乙会话尚未发送")
            select_draft_thread(page, first)
            expect(prompt).to_have_value("甲会话尚未发送")
            select_draft_thread(page, second)
            expect(prompt).to_have_value("乙会话尚未发送")
            assert not writes
            assert_cards(alert_rows(native), new_alerts)

            failure, _ = alert_link(page, FIRST, interrupted, False, unread_task_ids={interrupted, queued, fresh})
            read = {"id": "task:" + interrupted, "dismiss": True,
                    "epoch": native.request(BASE)["memory_create_epoch"]}
            committed = []

            def lose_response(route):
                assert route.request.method == "POST" and route.request.post_data_json == read
                # Execute the actual production mutation; drop only its
                # browser-facing response after observing the real receipt.
                receipt = route.fetch(timeout=6000, max_redirects=0)
                committed.append(receipt.status == 200 and receipt.json() == {"ok": True})
                route.abort("aborted")

            page.route(origin + ALERTS, lose_response)
            failure.get_by_role("button", name="标为已读", exact=True).click()
            expect(page.locator("#notice")).to_have_text("已读操作未确认。这条通知已不在未读列表中。")
            # Reconcile via GET only. Never show a false mutation receipt.
            expect(page.locator("#alertCount")).to_have_text("(2)", timeout=4000)
            expect(failure).to_have_count(0)
            assert committed == [True]
            assert_cards(alert_rows(native), {(queued, "failed"), (fresh, "complete")})
            try:
                native.request(ALERTS, read)
            except ClientError as error:
                assert str(error) == "记录不存在或状态已改变"
            else:
                raise AssertionError("duplicate acknowledgement must not report a second mutation")
            assert_cards(alert_rows(native), {(queued, "failed"), (fresh, "complete")})

        newer = push_result_out_of_recent_list(native, {interrupted, queued, fresh})
        assert_cards(alert_rows(native), {(queued, "failed"), (fresh, "complete")})
        assert calls() == (FIRST, THIRD)

    with application(folder, model_url, 3) as (port, _child), browser_tab(browser, port) as (page, origin):
        native = DesktopClient(port)
        page.set_viewport_size({"width": 390, "height": 760})
        page.goto(origin + "/assistant")
        expect(page.locator("#alertCount")).to_have_text("(2)")
        expect(page.locator("#alerts")).not_to_contain_text(FIRST)
        alert_link(page, SECOND, queued, False, unread_task_ids={queued, fresh})
        _, old_result = alert_link(page, THIRD, fresh, True, unread_task_ids={queued, fresh})
        assert_cards(alert_rows(native), {(queued, "failed"), (fresh, "complete")})
        assert native.task(interrupted) == failed and native.task(queued) == refused
        assert native.task(fresh) == complete
        assert {row["batch_id"] for row in native.tasks()} == newer

        # Click the persistent notification, not a memorized task ID or a list
        # row. The browser must resolve that one missing record through HTTP.
        expect(page.locator("#send")).to_be_enabled()
        page.locator("#prompt").fill("重启后新写的草稿")
        writes = []
        page.context.on("request", lambda req: writes.append(req.method) if req.method != "GET" else None)
        with page.context.expect_event("response", predicate=lambda r: r.request.method == "GET"
                                       and r.url == origin + native.path(fresh)) as loaded:
            with open_notice_task(page, old_result, origin + "/#task=" + fresh) as task_page:
                check_old_result(task_page, origin, fresh, markdown)
                assert loaded.value.status == 200 and loaded.value.json() == complete
        expect(page.locator("#prompt")).to_have_value("重启后新写的草稿")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not writes
        assert_cards(alert_rows(native), {(queued, "failed"), (fresh, "complete")})

        card, _ = alert_link(page, THIRD, fresh, True, unread_task_ids={queued, fresh})
        read = {"id": "task:" + fresh, "dismiss": True,
                "epoch": native.request(BASE)["memory_create_epoch"]}
        with page.expect_response(lambda r: r.request.method == "POST" and r.url == origin + ALERTS) as ack:
            card.get_by_role("button", name="标为已读", exact=True).click()
        assert ack.value.request.post_data_json == read
        assert ack.value.status == 200 and ack.value.json() == {"ok": True}
        assert writes == ["POST"]
        expect(page.locator("#alertCount")).to_have_text("(1)")
        expect(page.locator("#alerts")).not_to_contain_text(THIRD)
        assert native.task(fresh) == complete
        assert calls() == (FIRST, THIRD), "reopening or reading must not rerun a task"

    with application(folder, model_url, 4) as (port, _child), browser_tab(browser, port) as (page, origin):
        native = DesktopClient(port)
        page.goto(origin + "/assistant")
        expect(page.locator("#alertCount")).to_have_text("(1)")
        expect(page.locator("#alerts")).not_to_contain_text(FIRST)
        expect(page.locator("#alerts")).not_to_contain_text(THIRD)
        assert_cards(alert_rows(native), {(queued, "failed")})
        # Mark-read does not remove the result or revoke its existing link.
        # This does not imply the recent list now has a task-history search.
        page.goto(origin + "/#task=" + fresh)
        check_old_result(page, origin, fresh, markdown)
        assert calls() == (FIRST, THIRD)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-proactive-crash-") as tmp, model_capture() as model, sync_playwright() as pw:
        expect.set_options(timeout=8000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            verify(browser, Path(tmp), *model)
            print(f"PASS: Chromium {browser.version}; real crash, one interrupted failure and one withheld queue, "
                  "zero provider calls for the old queued task, one fresh completion and download, "
                  "lost mark-read response, duplicate denied, exact older result beyond the recent 100, "
                  "separate result tabs preserved unsent drafts; byte-identical download after explicit mark-read and restart.")
        finally:
            browser.close()
