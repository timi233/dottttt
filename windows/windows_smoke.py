"""Windows acceptance for an actually built installer. Dedicated temporary profile only."""
import argparse
from base64 import b64encode
from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

PROPOSAL_TEXT = "核对本机合成验收记录"
UNRELATED_THREAD = "Synthetic-local-reminder"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evidence.desktop import installed_chat_batch, installed_chronology
from evidence.office import installed_xlsx
from windows import installed_checklist_clipboard as _checklist
from windows.installed_local_model import (
    MODEL,
    PHASES,
    QUEUED_FILE,
    QUEUED_INSTRUCTION,
    QUEUED_SOURCE,
    STAGE_PHASE,
    task_manifest,
)
from windows.mobile_bundle import verify_phone_package


def until(fn, why, timeout=25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.08)
    raise RuntimeError("Timed out: " + why)


def api(port, path="/api/assistant"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        c.request("GET", path)
        r = c.getresponse()
        return json.loads(r.read()) if r.status == 200 else None
    finally:
        c.close()



def verify_ordinary_phone_routes_absent(port):
    """Only the ordinary EXE's already-owned loopback port, with no credential."""
    for method, route in (
        ("GET", "/mobile/pair/"),
        ("GET", "/mobile/chat/"),
        ("POST", "/api/mobile/pair/claim"),
        ("POST", "/api/mobile/pair/confirm"),
        ("POST", "/api/mobile/enrolled/chat/bootstrap"),
        ("POST", "/api/mobile/enrolled/chat/send"),
        ("POST", "/api/mobile/enrolled/chat/reply"),
    ):
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as client:
            if method == "GET":
                client.request(method, route)
            else:
                client.request(method, route, body=b"{}", headers={"Content-Type": "application/json"})
            # A mounted authorization handler might return 401/403; this gate
            # requires these paths to be unmounted, not merely unauthenticated.
            assert client.getresponse().status == 404, "ordinary EXE exposed a phone route: " + route
    print("Ordinary installed desktop: phone pages and enrolled endpoints are unmounted on its own loopback.")


def window(pid, title, *, window_class=None):
    u = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    u.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    u.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    u.IsWindowVisible.argtypes = (wintypes.HWND,)
    u.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    found = []
    @callback_type
    def visit(hwnd, unused):
        owner = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and u.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, name, len(name))
            if name.value == title:
                if window_class is not None:
                    u.GetClassNameW(hwnd, name, len(name))
                    if name.value != window_class:
                        return True
                found.append(hwnd)
                return False
        return True
    u.EnumWindows(visit, 0)
    return found[0] if found else None


def _installed_work_area_state(frame, work, monitor):
    def sane(rect):
        left, top, right, bottom = rect
        return left < right and top < bottom

    def contains(outer, inner):
        return all((outer[0] <= inner[0], outer[1] <= inner[1],
                    inner[2] <= outer[2], inner[3] <= outer[3]))

    if not all(sane(rect) for rect in (frame, work, monitor)) or not contains(monitor, work):
        return "geometry_not_proved"
    return "contained" if contains(work, frame) else "outside_work_area"


def observe_installed_work_area(proc):
    """Read only the first actual EXE's frame and its monitor in physical coordinates."""
    unknown = "geometry_not_proved"
    if sys.platform != "win32" or proc.poll() is not None:
        return unknown
    target = window(proc.pid, "Dottttt · 个人助手")
    if not target:
        return unknown

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    def edges(rect):
        return rect.left, rect.top, rect.right, rect.bottom

    try:
        native = ctypes.WinDLL("user32")
        dpi = native.SetThreadDpiAwarenessContext
        dpi.argtypes, dpi.restype = (wintypes.HANDLE,), wintypes.HANDLE
        native.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        native.GetWindowRect.restype = wintypes.BOOL
        native.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        native.MonitorFromWindow.restype = wintypes.HMONITOR
        native.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        native.GetMonitorInfoW.restype = wintypes.BOOL
        old = dpi(wintypes.HANDLE(-4))  # PMv2 for this observer thread only.
        if not old:
            return unknown
        try:
            rect = wintypes.RECT()
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            monitor = native.MonitorFromWindow(target, 0)  # NULL if off all monitors.
            if not monitor or not native.GetWindowRect(target, ctypes.byref(rect)) \
                    or not native.GetMonitorInfoW(monitor, ctypes.byref(info)):
                return unknown
            result = _installed_work_area_state(edges(rect), edges(info.work), edges(info.monitor))
        finally:
            if not dpi(old):
                raise RuntimeError("could not restore the geometry observer DPI context")
    except (OSError, AttributeError):
        return unknown
    if proc.poll() is not None or window(proc.pid, "Dottttt · 个人助手") != target:
        return unknown
    return result


def close_owned_window(pid, title):
    hwnd = until(lambda: window(pid, title), title)
    u = ctypes.windll.user32
    u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    if not u.PostMessageW(hwnd, 0x0010, 0, 0):  # WM_CLOSE: trigger actual window protocol
        raise OSError("Could not close test-owned window")


def submit_from_tk(port, marker, db):
    import tkinter as tk
    from uuid import uuid4
    from assistant_store import AssistantStore
    from assistant_desktop import AssistantAPI
    from windows_launcher import InstalledWindow
    root = tk.Tk()
    try:
        app = InstalledWindow(root, AssistantAPI(port))
        def pump():
            root.update()
            return root.winfo_viewable() and "已连接" in app.connection.get() or (
                root.winfo_viewable() and "离线模式" in app.connection.get())
        until(pump, "native client connected")
        app.compose.insert("1.0", marker)
        app.send_button.invoke()  # normal UI action: goes through real HTTP, not a model mock
        def displayed():
            root.update()
            return marker in app.history.get("1.0", "end") and "send" not in app.active
        until(displayed, "native transcript rendered")
        # Separate synthetic thread keeps the original desktop-to-Web transcript intact.
        draft_thread = app.api.request("/api/assistant/threads", {"title": UNRELATED_THREAD})["id"]
        app.activate(draft_thread)
        app.proposal_timezone.set("+08:00")
        app.compose.insert("1.0", "十分钟后提醒我" + PROPOSAL_TEXT)
        app.send_button.invoke()
        def has_preview():
            root.update()
            if not app.proposal_frame.winfo_viewable() or PROPOSAL_TEXT not in app.proposal_text.get():
                return False
            if app.proposal_approve.instate(["disabled"]):
                return False
            # Click once, only when the actual target row and control are ready.
            selected = app.threads.curselection()
            return (app.chat_id == draft_thread and len(selected) == 1
                    and app.thread_rows[selected[0]].get("id") == draft_thread)
        until(has_preview, "native local action preview ready for the exact conversation")
        assert not api(port)["reminders"], "preview created a reminder without confirmation"
        app.proposal_approve.invoke()
        def has_receipt():
            root.update()
            found = [r for r in api(port)["reminders"] if r["text"] == PROPOSAL_TEXT]
            return len(found) == 1 and "decide-proposal" not in app.active
        until(has_receipt, "native confirmation created exactly one local reminder")
        # Simulate interruption immediately after the user message was saved.
        # Write only to this test runner's synthetic, disposable application DB.
        local = AssistantStore(db)
        try:
            resume_thread = local.new_thread("Synthetic-native-resume")["id"]
            resume_op = str(uuid4())
            saved = "合成测试：一条中断后继续的原话"
            local.begin_turn(resume_thread, resume_op, saved)
        finally:
            local.close()
        app.activate(resume_thread)
        def has_retry():
            root.update()
            return app.retry_button.winfo_viewable() and not app.retry_button.instate(["disabled"])
        until(has_retry, "native unfinished reply is recoverable")
        app.retry_button.invoke()
        def native_resumed():
            root.update()
            turns = api(port, "/api/assistant/threads/"+resume_thread)["messages"]
            return (len(turns) == 2 and turns[0]["text"] == saved and turns[1]["role"] == "assistant"
                    and "retry-turn" not in app.active)
        until(native_resumed, "native retry kept one source and wrote one offline response")
        app.open_files()
        root.update()
        assert app.files_window.winfo_viewable(), "native attachments window didn't open"
    finally:
        root.destroy()


WORKBENCH_TASK = "Windows synthetic attachment handoff"
WORKBENCH_FILES = (
    ("dispatch.txt", "Synthetic dispatch code HARBOR-731.\n"),
    ("stock.csv", "name,count\nbackup,37\n"),
    ("approval.md", "# Synthetic approval\nStatus: HOLD.\n"),
)


@dataclass(frozen=True)
class AttachmentReceipt:
    task_id: str
    result: dict
    alert: dict
    export: bytes


def task_alerts(port, task_id):
    return [row for row in api(port)["alerts"] if row.get("task_id") == task_id]


def download_attachment_result(page):
    with page.expect_download() as downloaded:
        page.locator("#downloadResult").click()
    artifact = downloaded.value
    assert artifact.suggested_filename == "workbench-result.md"
    return artifact.path().read_bytes()


def replay_attachment(page, task_id, file, fixture):
    # Retry the browser's exact stored event ID with the original bytes. Using
    # the picker again would allocate a NEW ID and is not a valid replay.
    name, body = fixture
    assert file["filename"] == name and file["sha256"] == sha256(body.encode("utf-8")).hexdigest()
    payload = {"event_id": file["event_id"], "filename": name,
               "data": b64encode(body.encode("utf-8")).decode("ascii")}
    status = page.evaluate("""async ({task, payload}) => (await fetch('/api/tasks/'+task+'/files', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
    })).status""", {"task": task_id, "payload": payload})
    assert status == 200, f"same-event attachment replay status {status}"


def complete_last_attachment(page, port, task_id, pick_files, click_upload):
    """Measure the final upload and the user's terminal display separately, without replay."""
    from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, expect

    origin = f"http://127.0.0.1:{port}"
    endpoint = "/api/tasks/" + task_id
    route = origin + endpoint + "/files"
    task_list = origin + "/api/tasks"
    posts = polls = 0
    selected = upload_status = poll_status = None
    started = time.monotonic_ns()
    observed = dict.fromkeys(("post", "headers", "finished", "failed"))
    stage = "arm_receipt"

    def offset():
        return (time.monotonic_ns() - started) // 1_000_000

    def count(request):
        nonlocal posts, polls, selected
        if request.method == "POST" and request.url == route:
            posts += 1
            if posts == 1:
                selected = request
                observed["post"] = offset()
        elif request.method == "GET" and request.url == task_list:
            polls += 1

    def observe(response):
        nonlocal upload_status, poll_status
        if selected is not None and response.request is selected:
            if observed["headers"] is None:
                observed["headers"] = offset()
                upload_status = response.status
        elif response.request.method == "GET" and response.url == task_list:
            poll_status = response.status

    def finished(request):
        if request is selected and observed["finished"] is None:
            observed["finished"] = offset()

    def failed(request):
        if request is selected and observed["failed"] is None:
            observed["failed"] = offset()

    listeners = (("request", count), ("response", observe),
                 ("requestfinished", finished), ("requestfailed", failed))
    for event, callback in listeners:
        page.on(event, callback)
    try:
        # Passive observers only; the original picker and click each run once.
        with page.expect_response(lambda r: r.request.method == "POST" and r.url == route,
                                  timeout=5000) as uploaded:
            stage = "picker"
            pick_files()
            stage = "click"
            click_upload()
            stage = "receipt_wait"
        response = uploaded.value
        stage = "receipt_status"
        assert response.status == 200
        stage = "render"
        expect(page.locator("#state")).to_have_text("已完成")
        stage = "post_count"
        assert posts == 1
    except (AssertionError, Error) as exc:
        # Callback delivery times (not wire/worker times). Freeze before either
        # post-failure read: driving the page can dispatch delayed callbacks.
        category = ("timeout" if isinstance(exc, PlaywrightTimeout) else
                    "assertion" if isinstance(exc, AssertionError) else "playwright_error")
        gate_exit = offset()
        sample = (f"stage={stage}; error={category}; posts={posts}/{upload_status}; "
                  f"polls={polls}/{poll_status}; callback_ms=" +
                  ",".join(f"{key}:{value}" for key, value in observed.items()) +
                  f"; gate_exit_ms={gate_exit}")
        # One bounded, exact task read only AFTER the assertion failed. The worker
        # can advance between these samples, so they do not establish causality.
        states = {"collecting", "queued", "running", "complete", "failed"}
        try:
            row = api(port, endpoint)
        except (OSError, ValueError, http.client.HTTPException):
            row = None
        bound = isinstance(row, dict) and row.get("batch_id") == task_id and row.get("expected") == 3
        stored = row["state"] if bound and isinstance(row.get("state"), str) and row["state"] in states else "unknown"
        ready = row["ready"] if bound and type(row.get("ready")) is int and 0 <= row["ready"] <= 3 else None
        try:
            display = {"收集中": "collecting", "已排队": "queued", "处理中": "running",
                       "已完成": "complete", "失败": "failed"}.get(
                page.locator("#state").text_content(timeout=300), "unknown")
        except Error:
            display = "unknown"
        raise AssertionError(f"final attachment {sample}; after_deadline_store={stored}/{ready}; "
                             f"after_deadline_display={display}") from None
    finally:
        for event, callback in listeners:
            page.remove_listener(event, callback)


def attachment_browser_flow(page, port, first, task_id=None):
    """Use the packaged Edge workflow across two actual installations."""
    from playwright.sync_api import expect

    def pick_files(fixtures):
        page.locator("#picker").set_input_files([
            {"name": name, "mimeType": "text/plain", "buffer": body.encode("utf-8")}
            for name, body in fixtures
        ])

    def click_upload():
        page.locator("#upload").click()

    home = f"http://127.0.0.1:{port}/"
    page.goto(home if first else home + "#task=" + task_id)
    if first:
        page.locator("#prompt").fill(WORKBENCH_TASK)
        page.locator("#count").fill("3")
        page.locator("#create").click()
        expect(page.locator("#instruction")).to_have_text(WORKBENCH_TASK)
        pick_files(WORKBENCH_FILES[:2])
        click_upload()
        expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
        expect(page.locator("#state")).to_have_text("收集中")
        tasks = [row for row in api(port, "/api/tasks")["tasks"] if row["instruction"] == WORKBENCH_TASK]
        assert len(tasks) == 1 and tasks[0]["result"] is None
        task_id = tasks[0]["batch_id"]
        assert not task_alerts(port, task_id)
        return task_id

    expect(page.locator("#instruction")).to_have_text(WORKBENCH_TASK)
    expect(page.locator("#counts")).to_have_text("已就绪 2 / 3")
    expect(page.locator("#state")).to_have_text("收集中")
    endpoint = "/api/tasks/" + task_id
    collecting = api(port, endpoint)
    assert collecting["state"] == "collecting" and collecting["result"] is None and not task_alerts(port, task_id)
    replay_attachment(page, task_id, collecting["files"][0], WORKBENCH_FILES[0])
    assert api(port, endpoint) == collecting and not task_alerts(port, task_id), "replay consumed a third file slot"
    complete_last_attachment(page, port, task_id, lambda: pick_files(WORKBENCH_FILES[2:]), click_upload)
    expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
    alerts = task_alerts(port, task_id)
    assert len(alerts) == 1 and alerts[0]["state"] == "unread" and alerts[0]["outcome"] == "complete"
    task = api(port, endpoint)
    manifest = [{"filename": name, "sha256": sha256(body.encode("utf-8")).hexdigest()}
                for name, body in WORKBENCH_FILES]
    assert task["result"]["files"] == manifest and task["result"]["mode"] == "offline"
    replay_attachment(page, task_id, task["files"][2], WORKBENCH_FILES[2])
    assert api(port, endpoint) == task and task_alerts(port, task_id) == alerts
    assert len([row for row in api(port, "/api/tasks")["tasks"] if row["instruction"] == WORKBENCH_TASK]) == 1
    expect(page.locator("#sourcePreview")).to_be_hidden()
    page.locator("#hashes summary").click()
    for name, body in WORKBENCH_FILES:
        page.get_by_role("button", name="查看原文：" + name, exact=True).click()
        expect(page.locator("#sourceName")).to_have_text(name)
        expect(page.locator("#sourceBody")).to_be_visible()
        assert page.locator("#sourceBody").text_content() == body
        page.locator("#sourceClose").click()
    exported = download_attachment_result(page)
    content = exported.decode("utf-8")
    for entry in manifest:
        assert entry["filename"] in content and entry["sha256"] in content
    page.reload()
    expect(page.locator("#state")).to_have_text("已完成")
    assert task_alerts(port, task_id) == alerts
    return AttachmentReceipt(task_id, task["result"], alerts[0], exported)


def continued_attachment_flow(page, port, evidence, *, dismiss):
    """Retain the one unread identity across restart, then its durable dismissal."""
    from playwright.sync_api import expect

    task_id = evidence.task_id
    home = f"http://127.0.0.1:{port}"
    target = "/#task=" + task_id
    card = page.locator("#alerts li").filter(has=page.locator(f'a[href="{target}"]'))
    page.goto(home + "/assistant")
    expect(page.locator("#mode")).to_have_text("离线模式")
    if dismiss:
        expect(card).to_have_count(1)
        assert task_alerts(port, task_id) == [evidence.alert], "first restart changed the unread receipt"
        with page.expect_response(lambda r: r.url == home + "/api/assistant/alerts"
                                  and r.request.method == "POST") as marked:
            card.get_by_role("button", name="标为已读", exact=True).click()
        response = marked.value
        assert response.request.post_data_json == {"id": evidence.alert["id"], "dismiss": True,
                                                   "epoch": api(port, "/api/assistant")["memory_create_epoch"]}
        assert response.ok and response.json().get("ok") is True
    expect(card).to_have_count(0)
    assert not task_alerts(port, task_id), "a read notice was resurrected"
    page.goto(home + target)
    expect(page.locator("#state")).to_have_text("已完成")
    expect(page.locator("#counts")).to_have_text("已就绪 3 / 3")
    assert api(port, "/api/tasks/" + task_id)["result"] == evidence.result
    assert download_attachment_result(page) == evidence.export, "export bytes changed on restart"


def mobile_attachment_browser_flow(browser, port, task_id):
    """Check touch layout and handoff without opening the service to any network."""
    from playwright.sync_api import Error, expect

    home = f"http://127.0.0.1:{port}"
    target = f"/#task={task_id}"
    preview_url = f"{home}/api/tasks/{task_id}/sources/0"
    name, body = WORKBENCH_FILES[0]
    unread = task_alerts(port, task_id)
    assert len(unread) == 1 and unread[0]["state"] == "unread" and unread[0]["outcome"] == "complete"

    def touch_target(locator):
        expect(locator).to_be_visible()
        box = locator.bounding_box()
        assert box is not None and min(box["width"], box["height"]) >= 44, (
            f"{width}px viewport: {locator} should offer a 44 by 44 CSS px touch target: {box}"
        )

    def no_horizontal_overflow(page):
        layout_width, scroll_width = page.evaluate(
            "() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]"
        )
        assert layout_width == width and scroll_width <= width, (
            f"{width}px viewport: unexpected layout/scroll widths {layout_width}/{scroll_width}"
        )

    def verify_tapped_source(page, source, width):
        def is_target(request):
            return request.method == "POST" and request.url == preview_url

        sent, failed = [], []
        page.on("request", lambda request: sent.append(request) if is_target(request) else None)
        page.on("requestfailed", lambda request: failed.append(request.failure) if is_target(request) else None)
        stage, status = "target POST response not received", None
        try:
            # Wait for the exact network operation, not a second preset sleep.
            with page.expect_response(lambda response: is_target(response.request), timeout=5000) as event:
                source.tap()
            response = event.value
            status = response.status
            stage = "source POST status"
            assert status == 200
            stage = "source response did not contain the exact original"
            assert response.json() == {"text": body}
            stage = "verified original was not rendered"
            expect(page.locator("#sourceName")).to_have_text(name)
            expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
            expect(page.locator("#sourceBody")).to_be_visible()
            assert page.locator("#sourceBody").text_content() == body
            stage = "duplicate source POST"
            assert len(sent) == 1
        except (AssertionError, Error, ValueError):
            # No file names, text, URLs, task IDs, cookies, or arbitrary error
            # strings in CI. Separate transport refusal from a UI state reset.
            try:
                headers = sent[-1].all_headers() if sent else {}
            except Error:
                headers = {}
            origin = headers.get("origin")
            origin_state = ("expected" if origin == home else "opaque" if origin == "null" else
                            "missing" if origin is None else "different")
            site = headers.get("sec-fetch-site")
            site_state = (site if site in ("same-origin", "same-site", "cross-site", "none")
                          else "missing" if site is None else "other")
            try:
                view = page.evaluate("""() => {
                  const byId = id => document.getElementById(id);
                  const status = byId('sourceStatus')?.textContent;
                  const labels = {
                    '正在核对本机原文…': 'checking',
                    '已核对原始字节的 SHA-256。': 'verified',
                    '无法核对或读取这份附件，未显示原文。': 'denied'
                  };
                  return {detailsOpen: byId('hashes')?.open === true,
                          previewOpen: byId('sourcePreview')?.hidden === false,
                          bodyVisibleFlag: byId('sourceBody')?.hidden === false,
                          state: Object.hasOwn(labels, status) ? labels[status] : status ? 'other' : 'empty'};
                }""")
            except Error:
                view = {"state": "unavailable"}
            errors = tuple(code if code in ("net::ERR_ABORTED", "net::ERR_CONNECTION_RESET",
                                             "net::ERR_CONNECTION_REFUSED", "net::ERR_TIMED_OUT")
                           else "other" for code in failed[:3])
            raise AssertionError(
                f"{width}px preview failed ({stage}); POSTs={len(sent)}, status={status}, "
                f"origin={origin_state}, fetch_site={site_state}, network={errors}, view={view}"
            ) from None

    for width in (320, 390, 430):
        context = browser.new_context(
            viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True
        )
        try:
            errors, writes = [], []
            context.on("weberror", lambda error: errors.append(str(error.error)))
            context.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
            page = context.new_page()
            page.goto(home + "/assistant")
            nav = page.locator(".inline-nav a")
            expect(nav).to_have_count(3)
            for link in nav.all():
                touch_target(link)
            touch_target(page.locator("#send"))
            expect(page.locator("#send")).to_be_enabled()
            draft = f"Synthetic unsent installation draft {width}"
            page.locator("#prompt").fill(draft)
            no_horizontal_overflow(page)
            page.locator('.inline-nav a[href="#desk"]').tap()
            expect(page).to_have_url(home + "/assistant#desk")

            notification = page.locator(f'#alerts a[href="{target}"]')
            expect(notification).to_have_count(1)
            expect(notification).to_have_accessible_name("查看结果（新标签页）")
            touch_target(notification)
            with page.expect_popup(timeout=5000) as opened:
                notification.tap()
            result_page = opened.value
            expect(result_page).to_have_url(home + target)
            assert result_page.evaluate("window.opener === null")
            assert not writes and task_alerts(port, task_id) == unread
            expect(result_page.locator("#instruction")).to_have_text(WORKBENCH_TASK)
            expect(result_page.locator("#state")).to_have_text("已完成")
            expect(result_page.locator("#counts")).to_have_text("已就绪 3 / 3")
            no_horizontal_overflow(result_page)

            for selector in ("#downloadResult", "#hashes summary", "#mobileAssistantLink"):
                touch_target(result_page.locator(selector))
            result_page.locator("#hashes summary").tap()
            expect(result_page.locator("#hashes")).to_have_js_property("open", True)
            source = result_page.get_by_role("button", name="查看原文：" + name, exact=True)
            touch_target(source)
            verify_tapped_source(result_page, source, width)
            no_horizontal_overflow(result_page)
            close_source = result_page.locator("#sourceClose")
            touch_target(close_source)
            close_source.tap()
            expect(result_page.locator("#sourcePreview")).to_be_hidden()
            result_page.locator("#mobileAssistantLink").tap()
            expect(result_page).to_have_url(home + "/assistant")
            expect(result_page.locator("#prompt")).to_be_visible()
            no_horizontal_overflow(result_page)
            expect(page).to_have_url(home + "/assistant#desk")
            expect(page.locator("#prompt")).to_have_value(draft)
            assert writes == [preview_url] and task_alerts(port, task_id) == unread
            assert not errors, errors
        finally:
            context.close()


def browser_task_link(page, port, marker, task_id, *, verify_after_restart=False):
    """Link the completed fixture through packaged UI once, then verify across a service exit."""
    from playwright.sync_api import expect

    home = f"http://127.0.0.1:{port}"
    target = f"/#task={task_id}"
    titles = {row["title"]: row["id"] for row in api(port)["threads"]}
    selected, unrelated = titles[marker], titles[UNRELATED_THREAD]
    link_path = f"/api/assistant/threads/{selected}/task-links"

    def assert_relationships(expected):
        assert [row["task_id"] for row in api(port, link_path)["tasks"]] == expected
        assert api(port, f"/api/assistant/threads/{unrelated}/task-links")["tasks"] == []

    posts = []
    page.on("request", lambda request: posts.append(request.url)
            if request.method == "POST" and request.url.endswith("/task-links") else None)
    if verify_after_restart:
        page.goto(home + "/assistant")
        page.locator("#threads").get_by_role("button", name=marker, exact=True).click()
        assert_relationships([task_id])
    else:
        assert_relationships([])
        button = page.locator("#attachToChat")
        expect(button).to_have_attribute("href", f"/assistant#attach={task_id}")
        button.click()
        expect(page.locator("#taskAttachPreview")).to_have_text("待关联：" + WORKBENCH_TASK)
        page.locator("#threads").get_by_role("button", name=marker, exact=True).click()
        expect(page.locator("#taskAttachThread")).to_contain_text(marker)
        expect(page.locator("#taskAttachConfirm")).to_be_enabled()
        assert posts == [], "association request sent without explicit confirmation"
        assert_relationships([])
        page.locator("#taskAttachConfirm").click()
        expect(page.locator("#taskAttachTray")).to_be_hidden()
        assert_relationships([task_id])

    links = page.locator("#linkedTaskList a")
    expect(links).to_have_count(1)
    expect(links).to_have_attribute("href", target)
    page.locator("#threads").get_by_role("button", name=UNRELATED_THREAD, exact=True).click()
    expect(page.locator("#linkedTaskTray")).to_be_hidden()
    expect(links).to_have_count(0)
    assert posts == ([] if verify_after_restart else [home + link_path])


def resume_chat_browser_flow(port, pending):
    """Fresh installed Edge window explicitly submits only the remaining source."""
    from playwright.sync_api import expect, sync_playwright

    home = f"http://127.0.0.1:{port}"
    upload_url = home + pending.task + "/files"
    name, body = installed_chat_batch.FILES[2]
    original = body.encode("utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            errors, writes = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda req: writes.append(req) if req.method == "POST" else None)
            page.goto(home + "/assistant")
            page.locator(f'#threads [data-thread-id="{pending.other}"]').click()
            expect(page.locator("#linkedTaskList [data-continue-batch]")).to_have_count(0)
            page.locator(f'#threads [data-thread-id="{pending.thread}"]').click()
            page.locator(f'#linkedTaskList [data-continue-batch="{pending.task_id}"]').click()
            expect(page.locator("#chatResumeFiles")).to_be_visible()
            submit = page.locator("#chatResumeSubmit")
            expect(submit).to_be_disabled()
            with page.expect_file_chooser() as choose:
                page.locator("#chatResumeAdd").click()
            choose.value.set_files([{"name": name, "mimeType": "text/plain", "buffer": original}])
            expect(submit).to_be_enabled()
            assert writes == [], "reselecting a file sent it before the user continued"
            with page.expect_response(lambda r: r.url == upload_url and r.request.method == "POST") as sent:
                submit.click()
            assert sent.value.ok
            expect(page.locator("#chatResumeFiles")).to_be_hidden()
            assert [(req.url, req.post_data_json) for req in writes] == [(upload_url, {
                "event_id": pending.request_id + ":2", "filename": name,
                "data": b64encode(original).decode("ascii"),
            })], "resume should neither register a task nor upload earlier sources"
            assert not errors, errors
        finally:
            browser.close()


def browser_flow(port, marker, phase, evidence=None):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            if phase == "collect":
                page.goto(f"http://127.0.0.1:{port}/assistant")
                page.locator("#threads button").filter(has_text=marker).click()
                page.locator("#messages").get_by_text(marker, exact=True).wait_for()
                page.locator("#prompt").fill("synthetic-web-follow-up")
                page.locator("#send").click()
                page.locator("#messages").get_by_text("synthetic-web-follow-up", exact=True).wait_for()
                result = attachment_browser_flow(page, port, True)
            elif phase == "complete":
                result = attachment_browser_flow(page, port, False, evidence)
                browser_task_link(page, port, marker, result.task_id)
                mobile_attachment_browser_flow(browser, port, result.task_id)
            elif phase in ("dismiss", "verify-dismissed"):
                browser_task_link(page, port, marker, evidence.task_id, verify_after_restart=True)
                continued_attachment_flow(page, port, evidence, dismiss=phase == "dismiss")
                result = evidence
                if phase == "verify-dismissed":
                    # Reuse the final Edge and the ordinary installed EXE, not test_server.live.
                    from evidence.browser.word_identity_flow import exercise_same_name_identity
                    exercise_same_name_identity(page, port)
                    print("Installed Edge: same-name Word substitution withheld; genuine paragraph verified.")
            else:
                raise AssertionError("unknown Windows fixture lifetime")
            assert not errors, errors
            return result
        finally:
            browser.close()


def startup_dialog_control(pid, title, message):
    """Return only a ready, unambiguous MessageBoxW and its actual OK control."""
    u = ctypes.windll.user32
    hwnd = window(pid, title, window_class="#32770")
    if not hwnd:
        return None, "no matching visible #32770"

    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u.EnumChildWindows.argtypes = (wintypes.HWND, callback_type, wintypes.LPARAM)
    u.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    u.GetWindow.restype = wintypes.HWND
    u.GetParent.argtypes = (wintypes.HWND,)
    u.GetParent.restype = wintypes.HWND
    u.IsWindowEnabled.argtypes = (wintypes.HWND,)
    u.GetDlgCtrlID.argtypes = (wintypes.HWND,)
    u.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    u.GetWindowLongW.restype = wintypes.LONG
    u.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                     wintypes.LPARAM, wintypes.UINT, wintypes.UINT,
                                     ctypes.POINTER(ctypes.c_size_t))
    u.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def owned(handle):
        owner = wintypes.DWORD()
        return bool(u.GetWindowThreadProcessId(handle, ctypes.byref(owner)) and
                    owner.value == pid)

    def control_text(handle, capacity):
        # GetWindowTextW cannot read child control text in a different process.
        value = ctypes.create_unicode_buffer(capacity)
        size = ctypes.c_size_t()
        if u.SendMessageTimeoutW(handle, 0x000D, len(value), ctypes.addressof(value),
                                 0x0002, 250, ctypes.byref(size)):  # WM_GETTEXT
            return value.value
        return None

    # Tk uses a withdrawn temporary root. Any native owner must still be ours.
    owner = u.GetWindow(hwnd, 4)  # GW_OWNER
    if owner and not owned(owner):
        return None, "matching dialog has an unexpected owner"

    children = []

    @callback_type
    def visit(child, unused):
        if owned(child) and u.GetParent(child) == hwnd and u.IsWindowVisible(child):
            children.append(child)
        return True

    u.EnumChildWindows(hwnd, visit, 0)
    found_body = False
    buttons = []
    classes = []
    for child in children:
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(child, name, len(name))
        control_id = u.GetDlgCtrlID(child)
        classes.append((name.value, control_id))
        if name.value.casefold() == "static":
            found_body |= control_text(child, max(512, len(message) + 2)) == message
        elif name.value.casefold() == "button":
            buttons.append((child, control_id))
    state = f"matching dialog: exact body={found_body}, controls={classes!r}"
    if not found_body or len(buttons) != 1:
        return None, state

    ok, control_id = buttons[0]
    # The MessageBoxW *result* IDOK is not its control ID: Windows Server
    # 2025 presents the sole OK button as IDCANCEL (2), also used for Esc.
    # Verify the actual label and Win32 pushbutton style before acknowledging.
    caption = control_text(ok, 64)
    confirms = caption is not None and caption.replace("&", "").strip().casefold() in (
        "ok", "确定", "確定")
    style = u.GetWindowLongW(ok, -16)  # GWL_STYLE
    pushbutton = bool(style & 0x40000000) and (style & 0x000F) in (0, 1)
    if not (control_id in (1, 2) and confirms and pushbutton and u.IsWindowEnabled(ok)):
        return None, state + f", sole button: confirms={confirms}, pushbutton={pushbutton}"
    return (hwnd, ok, control_id), state


def startup_error_dialog(app, env, port, title, message, *, while_visible=None):
    """Use only the newly started synthetic test process and its own modal."""
    p = subprocess.Popen([str(app), "--port", str(port)], env=env)
    state = "dialog not yet observed"

    def ready():
        nonlocal state
        if p.poll() is not None:
            raise AssertionError(f"startup process exited ({p.returncode}) before showing {title!r}")
        result, state = startup_dialog_control(p.pid, title, message)
        return result

    try:
        try:
            until(ready, title)
        except RuntimeError as exc:
            raise AssertionError(f"startup error dialog was not ready for {title!r}: {state}") from exc
        if while_visible is not None:
            while_visible()
        # Re-identify just before posting; never send keys, change focus, or click
        # by coordinates. WM_COMMAND carries the selected control ID + HWND.
        target = ready()
        assert target, f"startup error dialog changed before acknowledgement: {state}"
        hwnd, ok, control_id = target
        u = ctypes.windll.user32
        u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        if not u.PostMessageW(hwnd, 0x0111, control_id, ok):  # WM_COMMAND / BN_CLICKED
            raise OSError("could not acknowledge test-owned startup dialog")
        assert p.wait(timeout=20) == 1, "startup failure was reported as success"
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=15)


def exercise_installed_truncated_primary(app, env, tmp, port, closed_primary, closed_lease):
    """Keep real installed recovery data intact; start the EXE on fresh copies only."""
    assert isinstance(closed_primary, bytes) and len(closed_primary) >= 100
    assert closed_primary.startswith(b"SQLite format 3\x00")
    assert isinstance(closed_lease, bytes)
    expected = (
        "主数据库长度不足完整 SQLite 头（100 字节）。"
        "本次未启动服务，也未创建服务锁或改写数据库。"
        "本次不会新建空数据库。若助手正在启动，请回到原窗口；否则请在助手退出后"
        "先备份整个数据目录，再核对是否有完整备份。不要删除锁文件或数据库日志。"
    )

    # Every case gets its own disposable LOCALAPPDATA, never the initialized
    # profile or the preserved source. No opening SQLite on the short files.
    for length, companions in ((1, False), (99, False), (99, True)):
        with tempfile.TemporaryDirectory(prefix="short-primary-", dir=tmp) as fresh:
            profile = Path(fresh) / "Local profile"
            data = profile / "Dottttt" / "data"
            data.mkdir(parents=True)
            primary = data / "assistant.sqlite"
            primary.write_bytes(closed_primary[:length])
            if companions:
                (data / "assistant.sqlite.service-lock").write_bytes(closed_lease)
                (data / "assistant.sqlite-wal").write_bytes(b"synthetic partial companion")

            def snapshot():
                # Include all leaves, unlike the live profile observation
                # which intentionally ignores transient SQLite companions.
                assert set(profile.iterdir()) == {data.parent}
                assert set(data.parent.iterdir()) == {data}
                files = {}
                for leaf in data.iterdir():
                    info = leaf.lstat()
                    assert stat.S_ISREG(info.st_mode)
                    files[leaf.name] = (
                        sha256(leaf.read_bytes()).hexdigest(), info.st_size, info.st_mode,
                        info.st_mtime_ns, getattr(info, "st_file_attributes", 0),
                    )
                return files

            before = snapshot()

            def preserved():
                assert snapshot() == before, (
                    f"installed short primary {length} (companions={companions}) "
                    "changed the source, companion inventory or file metadata")

            # Check the actual installed process's exact visible refusal
            # before acknowledging it, and again after its expected exit.
            startup_error_dialog(app, {**env, "LOCALAPPDATA": str(profile)}, port,
                                 "Dottttt · 本机数据目录不完整", expected,
                                 while_visible=preserved)
            preserved()
    print("Installed short-primary recovery: actual 1- and 99-byte SQLite-prefix copies, "
          "including existing service lock and WAL, preserved inventory, bytes and metadata "
          "at the native refusal and after exit; no new service lock.")


def verify_restored_offline_attachment(port, task_id):
    state = api(port)
    assert state["model_enabled"] is True and api(port, "/api/config")["model"] == MODEL
    endpoint = "/api/tasks/" + task_id

    def finished():
        row = api(port, endpoint)
        return row if row and row["state"] in ("complete", "failed") else None

    task = until(finished, "old attachment completed after installed restart")
    assert task["batch_id"] == task_id and task["instruction"] == QUEUED_INSTRUCTION
    assert task["state"] == "complete" and task["error"] is None, "queued attachment failed on restore"
    assert task["ready"] == task["expected"] == 1 and task_manifest(task["files"]) == [QUEUED_FILE]
    result = task["result"]
    assert result["mode"] == "offline" and result["files"] == [QUEUED_FILE], (
        "old offline attachment was processed outside its original offline scope")
    assert "未发送给模型" in result["text"] and QUEUED_SOURCE.decode("ascii").strip() in result["text"]
    # Real HTTP reads: the exact same attachment task and outcome, only one notice.
    for _ in range(2):
        alerts = [row for row in api(port)["alerts"] if row.get("task_id") == task_id]
        assert len(alerts) == 1 and alerts[0]["outcome"] == "complete" and alerts[0]["state"] == "unread"
        assert api(port, endpoint) == task


def verify_local_model_settings(app, tmp):
    """Use the exact installer EXE with a separate empty profile; never send chat."""
    profile = tmp / "Model settings fixture"
    profile.mkdir()
    runtime_env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive")
                   if key in os.environ}
    runtime_env.update(LOCALAPPDATA=str(profile), TEMP=str(tmp), TMP=str(tmp),
                       PATH=os.path.join(runtime_env["SystemRoot"], "System32"))
    driver = ROOT / "windows" / "installed_local_model.py"
    with socket.socket() as probe:
        # Hold the configured model port across every start. An attempted
        # TCP connection of any kind (probe or inference) fails this gate.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind(("127.0.0.1", 0))
        model_port = probe.getsockname()[1]
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        probe.listen(1)
        probe.setblocking(False)

        def assert_model_untouched():
            try:
                connection, _ = probe.accept()
            except BlockingIOError:
                return
            connection.close()
            raise AssertionError("the installed settings or restored offline queue reached the model port")

        def launch(check):
            assert_model_untouched()
            p = subprocess.Popen([str(app), "--port", str(port)], cwd=tmp, env=runtime_env)
            try:
                until(lambda: window(p.pid, "Dottttt · 个人助手"), "installed settings fixture started")
                check()
                close_owned_window(p.pid, "Dottttt · 个人助手")
                close_owned_window(p.pid, "Dottttt · 本机服务")
                assert p.wait(timeout=20) == 0
            finally:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=15)
                assert_model_untouched()

        def driver_command(phase):
            return [sys.executable, "-B", "-s", "-X", "utf8", str(driver), str(app),
                    str(profile), str(port), str(model_port), phase]

        for phase in PHASES:
            def native_checks():
                assert api(port)["model_enabled"] is (phase == "save-offline"), "wrong installed startup mode"
                subprocess.run(driver_command(phase), cwd=tmp, env=runtime_env, check=True, timeout=35)
            launch(native_checks)

        # Start after the actual offline executable has cleanly shut down. The
        # frozen test-only writer stages a genuinely queued task without racing
        # a live worker, then explicitly saves model settings for the next start.
        staged_env = {**runtime_env, "GITHUB_ACTIONS": os.environ["GITHUB_ACTIONS"],
                      "RUNNER_TEMP": os.environ["RUNNER_TEMP"]}
        staged = subprocess.run(driver_command(STAGE_PHASE), cwd=tmp, env=staged_env,
                                check=True, timeout=35, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        task_id = staged.stdout.strip()
        assert re.fullmatch(r"[a-f0-9]{32}", task_id), "frozen stage did not return an exact task ID"
        launch(lambda: verify_restored_offline_attachment(port, task_id))
    print("Installed desktop model settings: offline, configured (not probed), offline again only after restart; "
          "frozen Tk labels, cancellation and confirmation checked. With a model configured on the next start, "
          "a previously queued offline attachment retained its digest and one notice; zero model connections.")


def test_installed_model_settings(setup, tmp):
    """A separate disposable Inno install; not the existing desktop or Edge fixture."""
    from windows.installed_attachment_edge import INSTALL_FLAGS

    profile = tmp / "Installer profile fixture"
    profile.mkdir()
    appdir = tmp / "Program Files fixture"
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive", "TEMP", "TMP", "PATH")
           if key in os.environ}
    # Preserve runner TEMP/TMP for Inno's asynchronous uninstall helper.
    env["LOCALAPPDATA"] = str(profile)
    app = appdir / "Dottttt.exe"
    subprocess.run([str(setup), *INSTALL_FLAGS, "/DIR=" + str(appdir)],
                   cwd=tmp, env=env, check=True, timeout=120)
    try:
        assert app.is_file(), "the model evidence requires the installed executable"
        verify_local_model_settings(app, tmp)
    finally:
        uninstaller, = appdir.glob("unins*.exe")
        subprocess.run([str(uninstaller), *INSTALL_FLAGS], cwd=tmp, env=env, check=True, timeout=90)
        until(lambda: not app.exists(), "model fixture uninstalled")


@contextmanager
def installed_desktop(app, port, env, tmp):
    proc = subprocess.Popen([str(app), "--port", str(port)], env=env, cwd=tmp)
    try:
        until(lambda: window(proc.pid, "Dottttt · 个人助手"), "installed GUI started")
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)


def verify_only_ordinary_listener(pid, port):
    """Snapshot only this EXE's listening TCP endpoints, IPv4 and IPv6."""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    cmd = ("$ErrorActionPreference='Stop'; "
           f"Get-NetTCPConnection -State Listen -OwningProcess {int(pid)} | "
           "ForEach-Object { '{0}:{1}' -f $_.LocalAddress,$_.LocalPort }")
    listeners = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", cmd],
                               check=True, capture_output=True, text=True, timeout=20)
    assert listeners.stdout.splitlines() == [f"127.0.0.1:{port}"], (
        "installed EXE did not own exactly the ordinary loopback listener")


_PHONE_UIA_OUTCOMES = frozenset((
    b"unique_invoke_available", b"unique_invoke_unavailable", b"absent", b"ambiguous",
))
_PHONE_UIA_READ_ONLY = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes | Out-Null
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]::new($targetHwnd))
if ($null -eq $root -or $root.Current.ProcessId -ne $targetPid -or
    (([long]$root.Current.NativeWindowHandle -band 4294967295L) -ne $targetHwnd)) { exit 1 }
$kind = if ($topMenu) { [System.Windows.Automation.ControlType]::MenuItem } else { [System.Windows.Automation.ControlType]::Button }
$label = if ($topMenu) { '手机续聊设置检查(D)' } else { '手机续聊设置检查' }
$conditions = [System.Windows.Automation.Condition[]]@(
    [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $targetPid)
    [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        $kind)
    [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $label)
)
$children = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                          [System.Windows.Automation.AndCondition]::new($conditions))
if ($children.Count -eq 0) { [Console]::WriteLine('absent'); exit 0 }
if ($children.Count -ne 1) { [Console]::WriteLine('ambiguous'); exit 0 }
$command = $children[0]
if ($command.Current.ProcessId -ne $targetPid -or $command.Current.ControlType -ne $kind -or
    $command.Current.Name -cne $label) { exit 1 }
$available = $command.GetCurrentPropertyValue(
    [System.Windows.Automation.AutomationElement]::IsInvokePatternAvailableProperty)
if ($available -isnot [bool]) { exit 1 }
if ($available) { [Console]::WriteLine('unique_invoke_available') }
else { [Console]::WriteLine('unique_invoke_unavailable') }
"""


class _MenuItemInfo(ctypes.Structure):
    # MENUITEMINFOW: UINT is 32 bits; handles, ULONG_PTR and LPWSTR are pointer-sized.
    _fields_ = ([(n, ctypes.c_uint32) for n in ("cbSize", "fMask", "fType", "fState", "wID")] +
                [(n, ctypes.c_void_p) for n in ("hSubMenu", "hbmpChecked", "hbmpUnchecked",
                                                "dwItemData", "dwTypeData")] +
                [("cch", ctypes.c_uint32), ("hbmpItem", ctypes.c_void_p)])


_PHONE_SETUP_PANEL = "手机续聊设置检查"
_CHECK_LOCAL = "检查本机工作区(&W)"
_COPY_CHECKLIST = "复制核对清单(&C)"
_COPY_OK = "已复制核对清单(&C)"
_COPY_FAILED = "未能复制核对清单(&C)"


_MENU_FAILURE_STAGES = frozenset((
    "not-hosted", "process-exited-before-read", "invalid-pid", "window-unavailable",
    "native-library-unavailable", "process-exited-without-menu", "window-changed-without-menu",
    "initial-count-invalid", "row-read-failed", "process-exited-after-read",
    "window-changed-after-read", "menu-changed-after-read", "final-count-changed",
))


def _menu_probe_failure(stage, *, count=None, index=None, after_count=None, last_error=None):
    # An unavailable snapshot is still unconditionally non-dispatchable. Its
    # diagnostic is separate from native command metadata; never include any
    # PID, HWND, HMENU, title, label, or command ID in the failure report.
    return "probe_unavailable", None, (stage, count, index, after_count, last_error)


def _menu_probe_detail(observation):
    if (len(observation) != 3 or observation[:2] != ("probe_unavailable", None)
            or type(observation[2]) is not tuple or len(observation[2]) != 5):
        return ""
    stage, count, index, after_count, last_error = observation[2]
    if type(stage) is not str or stage not in _MENU_FAILURE_STAGES:
        return ""
    facts = ["stage=" + stage]
    for label, value, lo, hi in (("count", count, -1, 0x7fffffff), ("index", index, 0, 7),
                                 ("after_count", after_count, -1, 0x7fffffff),
                                 ("winerror", last_error, 0, 0xffffffff)):
        if type(value) is int and lo <= value <= hi:
            facts.append(f"{label}={value}")
    return " [" + ", ".join(facts) + "]"


def _menu_clear_last_error():
    # ctypes' private Win32 last-error copy, enabled on this DLL. The portable
    # fixture supplies a fake native API and has no Win32 last error.
    if hasattr(ctypes, "set_last_error"):
        ctypes.set_last_error(0)


def _menu_last_error():
    return ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else None


def _installed_menu_snapshot(proc, owned, label, *, enabled):
    """Read a unique exact owner-scoped native menu leaf without invoking it."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return _menu_probe_failure("not-hosted")
    if proc.poll() is not None:
        return _menu_probe_failure("process-exited-before-read")
    if type(proc.pid) is not int or not 0 < proc.pid <= 0x7fffffff:
        return _menu_probe_failure("invalid-pid")
    hwnd = owned()
    if not hwnd:
        return _menu_probe_failure("window-unavailable")
    try:
        u = ctypes.WinDLL("user32", use_last_error=True)
    except OSError:
        return _menu_probe_failure("native-library-unavailable")
    u.GetMenu.argtypes, u.GetMenu.restype = [wintypes.HWND], wintypes.HMENU
    u.GetMenuItemCount.argtypes, u.GetMenuItemCount.restype = [wintypes.HMENU], ctypes.c_int
    u.GetMenuItemInfoW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.BOOL, ctypes.POINTER(_MenuItemInfo)]
    u.GetMenuItemInfoW.restype = wintypes.BOOL
    menu = u.GetMenu(hwnd)
    if not menu:
        # The visible Tk main window can precede native menu attachment.
        # Only an unchanged live owner may be observed in this startup state.
        if proc.poll() is not None:
            return _menu_probe_failure("process-exited-without-menu")
        if owned() != hwnd:
            return _menu_probe_failure("window-changed-without-menu")
        return "menu_not_attached", None
    _menu_clear_last_error()
    count = u.GetMenuItemCount(menu)
    if not 0 <= count <= 8:
        return _menu_probe_failure("initial-count-invalid", count=count,
                                   last_error=_menu_last_error() if count < 0 else None)
    hits, leaf_ids = [], []
    for pos in range(count):
        buf = ctypes.create_unicode_buffer(64)
        # MIIM_FTYPE | MIIM_STRING | MIIM_SUBMENU | MIIM_ID | MIIM_STATE. No command invocation or submenu walk.
        row = _MenuItemInfo(cbSize=ctypes.sizeof(_MenuItemInfo), fMask=0x147,
                            dwTypeData=ctypes.addressof(buf), cch=len(buf))
        _menu_clear_last_error()
        if not u.GetMenuItemInfoW(menu, pos, True, ctypes.byref(row)):
            return _menu_probe_failure("row-read-failed", count=count, index=pos,
                                       last_error=_menu_last_error())
        if not row.hSubMenu:
            leaf_ids.append(row.wID)
        if buf.value == label:
            # WM_COMMAND carries only LOWORD(wParam); never truncate an ID or
            # pick an owner-drawn, submenu, or duplicate command. Disabled
            # leaves may be observed, but dispatch always asks for enabled.
            is_enabled = not (row.fState & 3)
            eligible = (row.fType == 0 and not row.hSubMenu and is_enabled == enabled
                        and 0 < row.wID < 0xffff)
            hits.append((hwnd, menu, pos, row.wID) if eligible else None)
    # Same short-circuit validation and failure policy, but distinguish each
    # unknown. A changing count/menu is NOT permission to wait/retry. Only the
    # previous verified startup absence states retain their existing wait.
    if proc.poll() is not None:
        return _menu_probe_failure("process-exited-after-read", count=count)
    if owned() != hwnd:
        return _menu_probe_failure("window-changed-after-read", count=count)
    if u.GetMenu(hwnd) != menu:
        return _menu_probe_failure("menu-changed-after-read", count=count)
    _menu_clear_last_error()
    after_count = u.GetMenuItemCount(menu)
    if after_count != count:
        return _menu_probe_failure("final-count-changed", count=count, after_count=after_count,
                                   last_error=_menu_last_error() if after_count < 0 else None)
    if not hits:
        # The optional startup witness is not a dispatchable command. Keep
        # the already-attached menu identity separate from the command slot.
        return "exact_command_missing", None, (hwnd, menu)
    if len(hits) != 1:
        return "ambiguous_exact_command", None
    if hits[0] is None:
        return "ineligible_exact_command", None
    if leaf_ids.count(hits[0][3]) != 1:
        return "duplicate_native_command_id", None
    return "unique_native_command_metadata", hits[0]


def _installed_phone_menu_snapshot(proc):
    return _installed_menu_snapshot(proc, lambda: window(proc.pid, "Dottttt · 个人助手"),
                                    "手机续聊设置检查(&D)", enabled=True)


def observe_installed_phone_menu(proc):
    """Report an observation only. No UI action is possible from this result."""
    status = _installed_phone_menu_snapshot(proc)[0]
    if status == "menu_not_attached":
        return "probe_unavailable"
    if status in ("exact_command_missing", "ambiguous_exact_command",
                  "ineligible_exact_command", "duplicate_native_command_id"):
        return "no_unique_exact_command"
    return status


def _dispatch_installed_phone_menu(proc, *, expected_hwnd=None, deadline=None):
    """A single native menu selection in the specified hosted test process."""
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise AssertionError("installed menu exercise requires the synthetic hosted fixture")
    return _dispatch_menu(proc, lambda: window(proc.pid, "Dottttt · 个人助手"),
                          lambda: _installed_phone_menu_snapshot(proc), expected_hwnd=expected_hwnd,
                          deadline=deadline)


_MENU_PHASES = frozenset(("probe_unavailable", "menu_not_attached", "exact_command_missing",
                          "ambiguous_exact_command", "ineligible_exact_command", "duplicate_native_command_id",
                          "unique_native_command_metadata", "no_unique_exact_command"))


def _menu_phase(observation):
    return observation[0] if observation[0] in _MENU_PHASES else "unrecognized_metadata"


def _await_initial_menu(proc, owned, snapshot, expected_hwnd, deadline):
    # Main title visibility is not complete native menu construction. Wait
    # only for initial absence, with the caller's original readiness budget.
    # Never wait out an ambiguity, disabled/invalid leaf or a replaced owner.
    hwnd = owned()
    if not hwnd or (expected_hwnd is not None and hwnd != expected_hwnd):
        raise AssertionError("installed readiness menu: initial owner unavailable or changed")
    polls, phase, attached = 0, "not_observed", None
    started = time.monotonic()
    while time.monotonic() < deadline:
        if proc.poll() is not None or owned() != hwnd:
            raise AssertionError("installed readiness menu: owner changed before attachment")
        first = snapshot()
        polls += 1
        phase = _menu_phase(first)
        if first[1] is not None:
            if (first[1][0] != hwnd or phase != "unique_native_command_metadata"
                    or attached is not None and first[1][1] != attached):
                raise AssertionError("installed readiness menu: mismatched owner or metadata")
            if time.monotonic() >= deadline:
                break
            if polls > 1:
                print(f"Installed readiness native menu attached after {polls} read-only samples "
                      f"({time.monotonic() - started:.3f}s).", flush=True)
            return hwnd, first
        if phase == "exact_command_missing":
            if (len(first) != 3 or type(first[2]) is not tuple or len(first[2]) != 2
                    or first[2][0] != hwnd or not first[2][1]
                    or attached is not None and attached != first[2][1]):
                raise AssertionError("installed readiness menu: initial attached menu identity changed")
            attached = first[2][1]
        elif phase == "menu_not_attached":
            if attached is not None:
                raise AssertionError("installed readiness menu: attached menu disappeared")
        else:
            raise AssertionError(f"installed readiness menu not stable, unique and enabled: initial {phase}"
                                 f"{_menu_probe_detail(first)}; polls={polls}; "
                                 f"elapsed_ms={int((time.monotonic()-started)*1000)}")
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(.08, remaining))
    raise AssertionError(f"installed readiness menu not attached within original deadline: {phase}; polls={polls}")


def _dispatch_menu(proc, owned, snapshot, *, expected_hwnd=None, deadline=None):
    if deadline is None:
        first = snapshot()
    else:
        expected_hwnd, first = _await_initial_menu(proc, owned, snapshot, expected_hwnd, deadline)
    if first[1] is None or _menu_phase(first) != "unique_native_command_metadata" or (
            expected_hwnd is not None and first[1][0] != expected_hwnd):
        raise AssertionError(f"installed readiness menu not stable, unique and enabled: first {_menu_phase(first)}"
                             + _menu_probe_detail(first))
    second = snapshot()
    if second != first:
        raise AssertionError(f"installed readiness menu not stable, unique and enabled: second {_menu_phase(second)}"
                             + _menu_probe_detail(second))
    if deadline is not None and time.monotonic() >= deadline:
        raise AssertionError("installed readiness menu: original deadline expired before dispatch")
    hwnd, _menu, _pos, command = first[1]
    u = ctypes.WinDLL("user32")
    u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    if proc.poll() is not None or owned() != hwnd:
        raise AssertionError("installed window changed before menu selection")
    if deadline is not None and time.monotonic() >= deadline:
        raise AssertionError("installed readiness menu: original deadline expired before dispatch")
    # The normal Win32 menu notification, not a fabricated keyboard shortcut,
    # arbitrary numeric command, click by coordinates, or a direct Tk callback.
    if not u.PostMessageW(hwnd, 0x0111, command, 0):
        raise AssertionError("could not dispatch the observed menu command")
    return hwnd


def _verify_installed_checklist(proc, panel, owned):
    """Check and explicitly copy from the ordinary installed EXE's native menu."""
    if not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"):
        raise AssertionError("clipboard proof requires a disposable hosted Windows fixture")

    def snapshot(label, *, enabled=True):
        return _installed_menu_snapshot(proc, owned, label, enabled=enabled)

    def invoke(label):
        assert _dispatch_menu(proc, owned, lambda: snapshot(label)) == panel

    until(lambda: snapshot(_COPY_CHECKLIST, enabled=False)[1],
          "copy available too early or native checklist controls were missing")
    invoke(_CHECK_LOCAL)
    until(lambda: snapshot(_COPY_CHECKLIST)[1], "native workspace check did not enable copying")
    invoke(_COPY_CHECKLIST)

    def copied():
        if snapshot(_COPY_FAILED)[1]:
            raise AssertionError("installed EXE reported that copying the checklist failed")
        return snapshot(_COPY_OK)[1]

    until(copied, "installed EXE did not acknowledge copying")
    assert owned() == panel and proc.poll() is None, "installed clipboard source changed"
    # A subprocess bounds Win32 delayed rendering. Only a finite return code
    # crosses this boundary; the clipboard payload never reaches CI output.
    read = ROOT / "windows" / "installed_checklist_clipboard.py"
    try:
        result = subprocess.run([sys.executable, "-IB", str(read), str(proc.pid), str(panel)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
    except subprocess.TimeoutExpired:
        return "clipboard_unavailable"
    assert owned() == panel and proc.poll() is None, "installed clipboard source disappeared"
    if result.returncode == _checklist.UNAVAILABLE:
        return "clipboard_unavailable"
    if result.returncode == _checklist.LOCAL_SCOPE_ONLY:
        return "local_scope_only"
    if result.returncode == _checklist.DIRECTORY_NOT_PROVED:
        return "directory_not_proved"
    assert result.returncode == _checklist.PRIMARY_NOT_PROVED, "installed EXE did not produce an exact redacted checklist"
    return "primary_not_proved"


def exercise_installed_phone_panel(proc, *, selected, report=True, retry_prerequisite=False):
    """Exercise the installed EXE's real panel; no imported product callbacks."""
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true" or
            type(selected) is not bool or proc.poll() is not None):
        raise AssertionError("expected a running synthetic hosted Windows desktop")
    help_title, panel_title = "手机续聊接入条件", _PHONE_SETUP_PANEL
    expected = panel_title if selected else help_title
    if window(proc.pid, help_title) or window(proc.pid, panel_title):
        raise AssertionError("readiness entry requires a clean native desktop")
    deadline = time.monotonic() + 25
    main = _dispatch_installed_phone_menu(proc, deadline=deadline)
    u = ctypes.WinDLL("user32")
    u.GetWindow.argtypes, u.GetWindow.restype = (wintypes.HWND, wintypes.UINT), wintypes.HWND
    u.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def observed_panel():
        if proc.poll() is not None or window(proc.pid, "Dottttt · 个人助手") != main:
            raise AssertionError("ordinary desktop exited or changed during readiness entry")
        matches = []
        for title in (help_title, panel_title):
            hwnd = window(proc.pid, title)
            if not hwnd:
                continue
            if window(proc.pid, title, window_class="TkTopLevel") != hwnd or u.GetWindow(hwnd, 4) != main:
                raise AssertionError("readiness panel is not owned by the installed desktop")
            matches.append((title, hwnd))
        if len(matches) > 1:
            raise AssertionError("multiple installed readiness panels")
        return matches[0] if matches else None

    def close_panel(receipt):
        if observed_panel() != receipt:
            raise AssertionError("readiness panel changed before closing")
        # Close only the revalidated window using its WM_DELETE_WINDOW handler.
        if not u.PostMessageW(receipt[1], 0x0010, 0, 0):
            raise AssertionError("could not close the installed readiness panel")

    def await_panel():
        return until(observed_panel, "installed readiness menu did not open its visible panel",
                     timeout=max(0, deadline - time.monotonic()))

    receipt = await_panel()
    if retry_prerequisite and selected and receipt[0] == help_title:
        # The synthetic restart already proved the thread via HTTP, but Tk can
        # receive that first snapshot before its UI event loop applies selection.
        # The prerequisite sheet itself grants nothing. Dismiss just that exact
        # receipt and reopen the *preview* once in the original time budget.
        close_panel(receipt)
        until(lambda: observed_panel() is None, "installed prerequisite did not close",
              timeout=max(0, deadline - time.monotonic()))
        if time.monotonic() >= deadline or _dispatch_installed_phone_menu(proc, expected_hwnd=main) != main:
            raise AssertionError("ordinary desktop could not reopen the same readiness entry")
        receipt = await_panel()
    if receipt[0] != expected:
        raise AssertionError("readiness menu opened the wrong panel for the fixture")

    def owned_panel():
        current = observed_panel()
        if current and current != receipt:
            raise AssertionError("readiness panel changed during checklist action")
        return current[1] if current else None

    hosted = os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    result = _verify_installed_checklist(proc, receipt[1], owned_panel) if selected and hosted else None
    close_panel(receipt)
    until(lambda: not owned_panel(), "installed readiness panel did not close")
    if not report:
        return result
    print("Installed readiness menu: actual EXE opened and closed " +
          ("selected-thread settings." if selected else "first-run prerequisites."))
    if result == "clipboard_unavailable":
        print("Installed readiness result: native check and explicit copy acknowledged; "
              "disposable runner clipboard unavailable, text not verified.")
    elif result in ("directory_not_proved", "primary_not_proved"):
        stage = "data directory" if result == "directory_not_proved" else "primary database"
        print("Installed readiness result: actual EXE copied the exact redacted workspace-not-proved "
              f"checklist; stopped at {stage}, conversation not checked.")
    elif result == "local_scope_only":
        print("Installed readiness result: actual EXE copied the exact redacted local-scope-only checklist; "
              "ordinary private write custody and pairing not tested.")
    elif selected:
        print("Installed readiness result: interior result not measured outside disposable hosted Windows.")
    return result


def observe_installed_phone_uia(proc, *, top_menu=False):
    """Capability observation only; never open the panel or read its contents."""
    unavailable = "probe_unavailable"
    if os.environ.get("GITHUB_ACTIONS") != "true" or proc.poll() is not None:
        return unavailable
    pid = proc.pid
    if type(pid) is not int or not 0 < pid <= 0x7fffffff:
        return unavailable
    try:
        # The Windows enumeration verifies the handle is visible, has the
        # exact fixture title and is owned by this still-running EXE process.
        hwnd = window(pid, "Dottttt · 个人助手")
        if type(hwnd) is not int or not 0 < hwnd <= 0xffffffff:
            return unavailable
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        mode = "$true" if top_menu else "$false"
        script = f"$targetPid = [int]{pid}; $targetHwnd = [long]{hwnd}; $topMenu = {mode}\n" + _PHONE_UIA_READ_ONLY
        result = subprocess.run(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Mta",
             "-EncodedCommand", b64encode(script.encode("utf-16-le")).decode("ascii")],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=False,
        )
    except (KeyError, OSError, subprocess.TimeoutExpired):
        return unavailable
    outcome = result.stdout.strip()
    if result.returncode != 0 or proc.poll() is not None or outcome not in _PHONE_UIA_OUTCOMES:
        return unavailable
    return outcome.decode("ascii")


def _ordinary_profile_files(profile, db):
    # Ignore only journals belonging to the two known ordinary store files.
    sidecars = {db.name + part + suffix for part in ("", ".service-lock")
                for suffix in ("-journal", "-wal", "-shm")}
    return {p.relative_to(profile) for p in profile.rglob("*") if p.is_file()
            and not (p.parent == db.parent and p.name in sidecars)}


def _private_fixture_root(native):
    """Bound the control to the runner's disposable fixed, non-redirected NTFS."""
    from mobile_windows_private_acl import _local_shape
    root = Path(os.environ["RUNNER_TEMP"])
    drive, _ = _local_shape(str(root))
    if (len(str(root)) > 120 or not native.fixed_ntfs(drive)
            or any(not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                   for info in (p.lstat() for p in (*reversed(root.parents), root)))
            or root != root.resolve(strict=True)):
        raise ValueError("unreviewed disposable runner temp")
    return root


def _create_empty_private_fixture_profile(native, slot, sid):
    # All three names are new. No grants against an existing ACL, known-folder
    # selection, or use of the private workspace provisioning/pairing path.
    assert not any(slot.iterdir()), "the disposable private fixture must start empty"
    profile = slot / "Local profile"
    parent = profile / "Dottttt"
    data = parent / "data"
    for leaf in (profile, parent, data):
        native.create_directory(str(leaf), sid)
    assert not any(data.iterdir()), "ordinary EXE must create its own primary database"
    return profile


def _private_fixture_facts(native, path, sid, *, directory):
    from mobile_windows_app_preflight import _reviewed_path
    from mobile_windows_private_acl import _private_sddl
    handle = native.open(str(path), read_acl=True)
    try:
        _reviewed_path(native, handle, str(path), directory=directory)
        return native.identity(handle), _private_sddl(native.sddl(handle), sid, directory=directory)
    finally:
        assert native.close(handle), "private fixture observation did not release its handle"


def _private_fixture_observation(observed, main_is_private):
    if observed == "clipboard_unavailable":
        return "native result text unavailable; no positive verdict"
    if main_is_private and observed == "local_scope_only":
        return "same conversation and local-scope-only checklist verified"
    if not main_is_private and observed == "primary_not_proved":
        return "private directory verified; EXE-created primary did not meet current-user scope"
    raise AssertionError("real EXE checklist disagrees with the explicit private fixture's native facts")


def exercise_explicit_private_installed_workspace(app, env):
    """A comparison only: deliberately private temp dirs, user's normal EXE."""
    if not (sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"):
        return
    from assistant_desktop import AssistantAPI
    from mobile_windows_private_workspace import _NativeCreation
    from uuid import uuid4

    try:
        native = _NativeCreation()
        root = _private_fixture_root(native)
    except (AttributeError, KeyError, OSError, ValueError):
        print("Explicit private-directory fixture: disposable native temp not available; not measured.")
        return

    with tempfile.TemporaryDirectory(prefix="dottttt-installed-private-", dir=root) as name:
        slot = Path(name)
        sid = native.user_sid()
        profile = _create_empty_private_fixture_profile(native, slot, sid)
        data = profile / "Dottttt" / "data"
        db = data / "assistant.sqlite"
        directory = _private_fixture_facts(native, data, sid, directory=True)
        assert directory[1], "new fixture directory is not explicitly protected for the current Windows user"
        env = {**env, "LOCALAPPDATA": str(profile)}
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        def stop(p):
            close_owned_window(p.pid, "Dottttt · 个人助手")
            close_owned_window(p.pid, "Dottttt · 本机服务")
            assert p.wait(timeout=20) == 0

        client = AssistantAPI(port)
        title = "Synthetic private-directory restart control"
        text = "Synthetic offline conversation in the explicitly private control"
        with installed_desktop(app, port, env, slot) as first:
            state = api(port)
            assert state["threads"] == [] and state["model_enabled"] is False
            thread_id = client.request("/api/assistant/threads", {"title": title})["id"]
            thread_path = "/api/assistant/threads/" + thread_id
            turn = client.request(thread_path + "/turns", {"id": str(uuid4()), "text": text})
            assert turn["turn"]["state"] == "complete"
            history = client.request(thread_path)["messages"]
            assert [m["role"] for m in history] == ["user", "assistant"] and history[0]["text"] == text
            stop(first)

        main = _private_fixture_facts(native, db, sid, directory=False)
        with installed_desktop(app, port, env, slot) as restarted:
            state = api(port)
            assert state["model_enabled"] is False
            assert [(row["id"], row["title"]) for row in state["threads"]] == [(thread_id, title)]
            assert client.request(thread_path)["messages"] == history
            before = _ordinary_profile_files(profile, db)
            observed = exercise_installed_phone_panel(restarted, selected=True, report=False,
                                                        retry_prerequisite=True)
            assert _ordinary_profile_files(profile, db) == before, "explicit fixture check changed file inventory"
            assert client.request(thread_path)["messages"] == history
            assert _private_fixture_facts(native, data, sid, directory=True) == directory
            assert _private_fixture_facts(native, db, sid, directory=False) == main
            verify_only_ordinary_listener(restarted.pid, port)
            verify_ordinary_phone_routes_absent(port)
            stop(restarted)
    diagnostic = _private_fixture_observation(observed, main[1])
    print(f"Explicit current-Windows-user NTFS fixture: {diagnostic}; "
          "EXE initialized the primary in directories pre-created by QA; "
          "automatic private-directory creation and write custody not tested.")


def test_install(setup, tmp):
    appdir, profile = tmp / "Program Files fixture", tmp / "Local profile"
    profile.mkdir()
    flags = ["/VERYSILENT","/SP-","/SUPPRESSMSGBOXES","/NORESTART"]
    args = [str(setup), *flags, "/DIR=" + str(appdir)]
    subprocess.run(args, check=True, timeout=120)
    app = appdir / "Dottttt.exe"
    verify_phone_package(app)  # Read installed assets/code before launching any app.
    # No Python on the *application* PATH; Python is only the outer CI test driver.
    env = dict(os.environ, LOCALAPPDATA=str(profile), PATH=os.path.join(os.environ["SystemRoot"],"System32"))
    db = profile / "Dottttt" / "data" / "assistant.sqlite"
    marker = "Synthetic-Windows-handoff"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    chronology = None
    worksheet = None
    inline = None

    first_thread_id = None
    first_offline_receipts = None

    def check_native_entry(p, selected):
        before = _ordinary_profile_files(profile, db)
        assert db.relative_to(profile) in before, "ordinary store absent before panel check"
        exercise_installed_phone_panel(p, selected=selected)
        assert _ordinary_profile_files(profile, db) == before, "readiness menu changed persistent profile file inventory"
        verify_only_ordinary_listener(p.pid, port)
        verify_ordinary_phone_routes_absent(port)

    def cycle(phase, evidence=None):
        nonlocal chronology, worksheet, inline, first_thread_id, first_offline_receipts
        first = phase == "collect"
        if first:
            assert not any(profile.iterdir()), "first ordinary launch requires a genuinely empty LOCALAPPDATA"
        with installed_desktop(app, port, env, tmp) as p:
            snapshot = api(port)
            assert snapshot["model_enabled"] is False
            assert not first or snapshot["threads"] == []
            if first:
                assert snapshot["first_offline_turn_enabled"] is False, "fresh-data custody acquired the ordinary first-send route"
            if not first:
                assert [r["id"] for r in snapshot["threads"] if r["title"] == marker] == [first_thread_id], (
                    "restart lost or replaced the original synthetic thread")
                assert len([r for r in snapshot["reminders"] if r["text"] == PROPOSAL_TEXT]) == 1
            if phase in ("collect", "dismiss"):  # fresh install and normal restart (no reinstall)
                verify_only_ordinary_listener(p.pid, port)
                verify_ordinary_phone_routes_absent(port)
            if first:
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    print("Installed phone UIA capability: " + observe_installed_phone_uia(p))
                    print("Installed phone top-menu UIA capability: " + observe_installed_phone_uia(p, top_menu=True))
                    print("Installed phone native menu observation: " + observe_installed_phone_menu(p))
                    check_native_entry(p, selected=False)
                    assert api(port)["threads"] == [], "opening prerequisites created a thread"
                    if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
                        geometry = observe_installed_work_area(p)
                        assert geometry == "contained", f"first installed desktop frame: {geometry}"
                        print("First installed desktop frame: contained in its native monitor work area.")
                submit_from_tk(port, marker, db)
            evidence = browser_flow(port, marker, phase, evidence)
            if phase == "complete":
                inline = installed_chat_batch.collect(port)
            elif phase == "dismiss":
                if os.environ.get("GITHUB_ACTIONS") == "true":
                    # The normal refresh selects an existing thread on restart.
                    # Verify the result of that selection rather than invoking a
                    # fallback if the native menu instead opens prerequisites.
                    check_native_entry(p, selected=True)
                chronology = installed_chronology.collect(port)
                worksheet = installed_xlsx.collect(port)
                inline = installed_chat_batch.complete(port, inline, reselect=resume_chat_browser_flow)
            elif phase == "verify-dismissed":
                installed_chronology.verify_restart(port, chronology)
                installed_xlsx.verify_restart(port, worksheet)
                installed_chat_batch.verify_restart(port, inline)
                # Normal, already-existing workspace reopened by the actual
                # installed EXE. Do not grant this route to the fresh-data
                # custody or protected candidate above.
                verify_only_ordinary_listener(p.pid, port)
                from evidence.browser.installed_first_offline_flow import exercise
                from playwright.sync_api import sync_playwright
                with sync_playwright() as pw:
                    edge = pw.chromium.launch(channel="msedge", headless=True)
                    try:
                        first_offline_receipts = exercise(edge, port, first_thread_id, label="Installed ordinary Windows Edge")
                    finally:
                        edge.close()
            thread = next(t for t in api(port)["threads"] if t["title"] == marker)
            if first:
                first_thread_id = thread["id"]
            turns = api(port, "/api/assistant/threads/"+thread["id"])["messages"]
            assert [m["text"] for m in turns if m["role"]=="user"] == [marker,"synthetic-web-follow-up"]
            close_owned_window(p.pid,"Dottttt · 个人助手")
            until(lambda: window(p.pid,"Dottttt · 本机服务"),"closing desktop retains the controller")
            assert api(port)["threads"], "closing the desktop stopped the HTTP service"
            close_owned_window(p.pid,"Dottttt · 本机服务")
            assert p.wait(timeout=20)==0
            assert db.is_file()
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1",port)) != 0, "service remained after explicit exit"
            return evidence

    def uninstall():
        before = db.read_bytes()
        tool = next(appdir.glob("unins*.exe"))
        subprocess.run([str(tool),*flags],check=True,timeout=90)
        until(lambda:not app.exists(), "uninstaller removed software")
        assert db.is_file(), "uninstaller removed personal data"
        assert db.read_bytes() == before, "uninstaller modified personal data"

    # Do not mix a deliberately unreadable fixture with a real profile or the
    # clean acceptance DB. Both failures use the actual installed executable.
    unreadable_profile = tmp / "Unreadable synthetic profile"
    bad_db = unreadable_profile / "Dottttt" / "data" / "assistant.sqlite"
    bad_db.parent.mkdir(parents=True)
    original = b"SYNTHETIC-NOT-A-DATABASE\\x00" * 32
    bad_db.write_bytes(original)
    startup_error_dialog(
        app, {**env, "LOCALAPPDATA": str(unreadable_profile)}, port,
        "Dottttt · 本机数据无法读取",
        "SQLite 无法识别或读取本机数据文件。请先关闭此提示，退出所有助手实例，"
        "完整备份 %LOCALAPPDATA%\\Dottttt\\data 后再处理。"
        "不要删除数据库或锁文件；本次不会重置数据。")
    assert bad_db.read_bytes() == original, "failed start changed original bytes"
    with closing(sqlite3.connect(str(bad_db) + ".service-lock", timeout=0)) as check:
        check.execute("BEGIN IMMEDIATE")
        check.rollback()
    assert not db.exists(), "separate fixture touched the clean profile"

    # A live foreign port must not be adopted, killed, or connected to.
    with socket.socket() as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        occupied.bind(("127.0.0.1", port))
        occupied.listen(1)
        startup_error_dialog(
            app, env, port, "Dottttt · 本机端口不可用",
            "所选端口已被占用或保留。若已启动助手，请返回原来的助手或本机服务窗口。"
            "如果是其他程序占用，请另选端口；本次不会连接或关闭该程序。")
        assert occupied.getsockname()[1] == port and not db.exists()
        assert not any(profile.iterdir()), "an occupied first launch must leave the profile empty"
        occupied.setblocking(False)
        try:
            connection, _ = occupied.accept()
        except BlockingIOError:
            pass
        else:
            connection.close()
            raise AssertionError("conflicting launch connected to another service")
    # Retry on the original profile and port, then seed one real, disposable
    # installed workspace. A lock-only directory is an incomplete workspace,
    # not representative of an existing database under active ownership.
    from assistant_desktop import AssistantAPI
    from uuid import uuid4
    recovery_title = "Synthetic-recovery-history"
    recovery_text = "Synthetic preserved offline turn before interrupted restore"
    with installed_desktop(app, port, env, tmp) as fresh:
        state = api(port)
        assert state["threads"] == [] and state["model_enabled"] is False
        client = AssistantAPI(port)
        original_thread = client.request("/api/assistant/threads", {"title": recovery_title})["id"]
        original_path = "/api/assistant/threads/" + original_thread
        turn = client.request(original_path + "/turns", {"id": str(uuid4()), "text": recovery_text})
        assert turn["turn"]["state"] == "complete"
        original_messages = client.request(original_path)["messages"]
        assert [m["role"] for m in original_messages] == ["user", "assistant"]
        assert original_messages[0]["text"] == recovery_text and original_messages[1]["text"]
        close_owned_window(fresh.pid, "Dottttt · 个人助手")
        close_owned_window(fresh.pid, "Dottttt · 本机服务")
        assert fresh.wait(timeout=20) == 0
    primary_before = db.read_bytes()
    lock = db.with_name(db.name + ".service-lock")
    assert lock.is_file()
    with closing(sqlite3.connect(lock, timeout=0)) as held:
        held.execute("BEGIN IMMEDIATE")
        startup_error_dialog(
            app, env, port, "Dottttt · 无法锁定本机数据",
            "可能已有助手在运行，或当前目录无法加锁。请先查看原来的本机服务窗口；"
            "确认已退出并有目录写权限后再试。不要删除锁文件。")
        assert held.in_transaction and db.read_bytes() == primary_before
        held.rollback()

    # The closed recovery fixture supplies real, unchanged SQLite prefixes.
    # Truncated candidates and their companions are independent copies.
    lease_before = lock.read_bytes()
    exercise_installed_truncated_primary(app, env, tmp, port, primary_before, lease_before)
    assert db.read_bytes() == primary_before, "short-primary cases changed the original recovery database"
    assert lock.read_bytes() == lease_before, "short-primary cases changed the original service lock"

    # Move only the test's own closed database aside, leaving its companions.
    # The installed app must neither create a replacement nor clear the traces.
    saved = tmp / "Synthetic original assistant.sqlite"
    assert not saved.exists()
    db.rename(saved)
    before = {p.name: p.read_bytes() for p in db.parent.iterdir() if p.is_file()}
    startup_error_dialog(
        app, env, port, "Dottttt · 本机数据目录不完整",
        "找不到主数据库，但仍有相关文件。这也可能是上次启动未完成，不代表会话已丢失。"
        "本次不会新建空数据库。若助手正在启动，请回到原窗口；否则请在助手退出后"
        "先备份整个数据目录，再核对是否有完整备份。不要删除锁文件或数据库日志。")
    assert not db.exists()
    assert {p.name: p.read_bytes() for p in db.parent.iterdir() if p.is_file()} == before
    assert saved.read_bytes() == primary_before
    # A partial restore can also leave a zero-byte *regular file*. It is not
    # the known-empty first launch above. Never truncate the original fixture.
    with db.open("xb"):
        pass
    startup_error_dialog(
        app, env, port, "Dottttt · 本机数据目录不完整",
        "主数据库是空文件，无法判断是首次启动中断，还是原有数据尚未恢复。"
        "本次不会新建空数据库。若助手正在启动，请回到原窗口；否则请在助手退出后"
        "先备份整个数据目录，再核对是否有完整备份。不要删除锁文件或数据库日志。")
    assert {p.name: p.read_bytes() for p in db.parent.iterdir() if p.is_file()} == {
        **before, db.name: b""}, "zero-byte refusal altered the temporary data or its companions"
    assert saved.read_bytes() == primary_before
    saved.replace(db)  # Only the disposable placeholder; simulate the explicit restore.

    # Only explicitly restoring the original test file reopens that history.
    with installed_desktop(app, port, env, tmp) as recovered:
        state = api(port)
        assert state["model_enabled"] is False
        assert [r["id"] for r in state["threads"] if r["title"] == recovery_title] == [original_thread]
        assert api(port, original_path)["messages"] == original_messages, "restore changed the original turn"
        close_owned_window(recovered.pid, "Dottttt · 个人助手")
        close_owned_window(recovered.pid, "Dottttt · 本机服务")
        assert recovered.wait(timeout=20) == 0
    print("Packaged startup recovery: distinct port, unreadable, locked and incomplete data dialogs; "
          "missing and zero-byte primary kept intact; explicit restore reopened the same conversation and turn.")

    exercise_explicit_private_installed_workspace(app, env)

    # Neither the installer, an earlier EXE, nor a preparatory SQLite connection
    # has touched this separate LOCALAPPDATA. Reuse it for the usual four cycles.
    profile = tmp / "First normal launch profile"
    profile.mkdir()  # exclusive, no application directories or permission changes
    env = {**env, "LOCALAPPDATA": str(profile)}
    db = profile / "Dottttt" / "data" / "assistant.sqlite"
    task_id = cycle("collect")
    uninstall()
    subprocess.run(args,check=True,timeout=120)
    verify_phone_package(app)
    evidence = cycle("complete", task_id)
    assert evidence.task_id == task_id
    cycle("dismiss", evidence)
    cycle("verify-dismissed", evidence)
    uninstall()
    # No app or worker is running. Confirm one durable (not deleted) receipt
    # and that uninstall left a readable, unchanged SQLite database.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as read:
        assert read.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        from evidence.browser.installed_first_offline_flow import verify_sqlite
        verify_sqlite(read, first_offline_receipts)
        assert read.execute("SELECT id FROM assistant_threads WHERE title=?",
                            (marker,)).fetchall() == [(first_thread_id,)]
        assert read.execute("SELECT id,outcome,state FROM assistant_task_alerts WHERE task_id=?",
                            (task_id,)).fetchall() == [(evidence.alert["id"], "complete", "dismissed")]
    print("Windows package verified: per-user install, isolated PATH, native window and Tk action, "
          "real Edge follow-up, close/separate exit, reinstall resumes synthetic thread and attachment "
          "collection; exact source preview, 320/390/430 px mobile touch handoff and explicit per-thread link.")
    print("Installed Windows attachment receipt: " + json.dumps({
        "app_lifetimes": 4, "distinct_sources": 3, "same_event_replays": 2, "notices": 1,
        "dismissed_after_restart": True, "identical_exports": 3,
        "export_sha256": sha256(evidence.export).hexdigest(), "uninstall_preserved_db": True,
        "db_integrity": "ok", "model": False,
    }, sort_keys=True))

if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("installer",type=Path)
    p.add_argument("--local-model-only", action="store_true",
                   help="run only the independent installed local-model settings proof (Windows hosted CI)")
    args=p.parse_args()
    if os.name!="nt":
        p.error("Windows x64 runner required")
    setup=args.installer.resolve(strict=True)
    if args.local_model_only:
        if os.environ.get("GITHUB_ACTIONS") != "true":
            p.error("installed local-model evidence is reserved for disposable Windows CI")
        runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        with tempfile.TemporaryDirectory(prefix="dottttt-win-", dir=runner_temp) as tmp:
            test_installed_model_settings(setup, Path(tmp).resolve(strict=True))
    else:
        with tempfile.TemporaryDirectory(prefix="dottttt-win-") as tmp:
            test_install(setup, Path(tmp))
