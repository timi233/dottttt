"""Real Web confirmation, disconnection after commit and safe approval replay.

Run: CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_approval_lost_receipt.py
Starts only the product's offline loopback CLI in a disposable workspace.
"""
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI as DesktopClient, BASE
from desktop import ClientError


ROOT = Path(__file__).resolve().parents[2]
ACTIONS = BASE + "/actions"
ACCEPT = "合成待批准写入"
REJECT = "合成明确拒绝写入"
BODY = "# 合成文件\n\n保留 UTF-8、行尾两个空格。  \n\t保留制表符。\n"
EXPECTED = BODY.encode("utf-8")
OWNER_FILE = b"Synthetic owner file; never overwrite.\n"
OWNER_REPLACEMENT = b"Synthetic later owner replacement; never overwrite.\n"
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]+)/  \[offline\]\r?$", re.M)

DRAFT_STILL_UNCERTAIN = "本机当前仍显示待审批，但上一次决定可能尚在处理。请稍后核对，不要重复提交。"
PAUSE_DRAFT_COMMIT = """
import sys
from pathlib import Path
from time import monotonic, sleep

sys.path.insert(0, sys.argv[2])
from assistant_store import AssistantStore
from server import serve

workspace = Path(sys.argv[1])
original = AssistantStore.decide

def decide(self, key, approve):
    (workspace / 'decision-arrived').write_text(key, encoding='ascii')
    deadline = monotonic() + 25
    while not (workspace / 'decision-release').exists():
        if monotonic() >= deadline:
            raise AssertionError('test did not release the received decision')
        sleep(.01)
    return original(self, key, approve)

AssistantStore.decide = decide
serve(str(workspace / 'assistant.sqlite'), port=0)
"""


@contextmanager
def application(folder, lifetime, *, hold_draft=False):
    logfile = folder / f"instance-{lifetime}.log"
    with logfile.open("wb") as stream:
        cli = (["-c", PAUSE_DRAFT_COMMIT, str(folder), str(ROOT)] if hold_draft else
               [str(ROOT / "server.py"), "--db", str(folder / "assistant.sqlite"), "--port", "0"])
        app = subprocess.Popen([sys.executable, "-B", "-u", *cli],
                               stdout=stream, stderr=subprocess.STDOUT, cwd=folder,
                               env={**os.environ, "HOME": str(folder), "USERPROFILE": str(folder),
                                    "PYTHONUTF8": "1"})
        try:
            end = monotonic() + 20
            while monotonic() < end:
                match = READY.search(logfile.read_bytes())
                if app.poll() is not None:
                    raise AssertionError(f"offline app {lifetime} exited during startup")
                if match:
                    yield int(match[1]), app
                    return
                sleep(.025)
            raise AssertionError(f"offline app {lifetime} did not become ready")
        finally:
            if app.poll() is None:
                app.terminate()
                try:
                    app.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    app.kill()
                    app.wait(timeout=5)


@contextmanager
def action_page(browser, port, *, open_panel=True):
    origin = f"http://127.0.0.1:{port}"
    context = browser.new_context(viewport={"width": 1365, "height": 900})
    page = context.new_page()
    violations, page_errors, writes = [], [], []

    def only_origin(route):
        if not route.request.url.startswith(origin + "/"):
            violations.append(True)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", only_origin)
    page.on("pageerror", lambda _error: page_errors.append(True))
    page.on("request", lambda r: writes.append(r.post_data_json) if r.url == origin + ACTIONS
            and r.method == "POST" else None)
    try:
        response = page.goto(origin + "/assistant")
        assert response.status == 200
        expect(page.locator("#mode")).to_have_text("离线模式")
        if open_panel:
            page.locator("#actionPanel summary").click()
        yield page, origin, writes
        assert not violations and not page_errors, "unexpected page request or JavaScript error"
    finally:
        context.close()


def creation_payload(row, epoch):
    return {"title": row["title"], "text": BODY, "request_id": row["id"], "epoch": epoch}


def assert_creation_receipt(native, writes, before, title, receipt):
    # Observe the actual browser POST, rather than inventing an ID from the
    # server list. The one request ID must address that same immutable preview.
    assert len(writes) == before + 1, "preview creation unexpectedly posted more than once"
    payload = writes[before]
    epoch = native.request(BASE)["memory_create_epoch"]
    assert type(payload) is dict and set(payload) == {"title", "text", "request_id", "epoch"}
    key = payload["request_id"]
    assert type(key) is str and re.fullmatch(r"[0-9a-f]{32}", key)
    assert key not in {p["request_id"] for p in writes[:before] if "request_id" in p}, "preview ID reused"
    assert payload == {"title": title, "text": BODY, "request_id": key, "epoch": epoch}
    assert (receipt["id"], receipt["title"], receipt["text"], receipt["state"]) == (key, title, BODY, "pending")
    assert receipt["kind"] == "write_local_markdown_v1"
    assert receipt["content_sha256"] == sha256(EXPECTED).hexdigest()
    assert receipt["decided_at"] is None and receipt["written_at"] is None
    assert native.request(ACTIONS + "/" + key) == receipt, "exact read-back differs from original receipt"
    return receipt


def make_preview(page, title, native, writes):
    before = len(writes)
    url = page.url.rsplit("/assistant", 1)[0] + ACTIONS
    page.locator("#actionTitle").fill(title)
    page.locator("#actionText").fill(BODY)
    with page.expect_response(lambda r: r.url == url and r.request.method == "POST") as response:
        page.get_by_role("button", name="生成写入预览", exact=True).click()
    result = response.value
    assert result.status == 200
    receipt = result.json()
    expect(page.locator("#actions strong").filter(has_text=title)).to_be_visible()
    expect(page.locator("#notice")).to_have_text("仅生成了预览，未写入文件。")
    return assert_creation_receipt(native, writes, before, title, receipt)


def focused_card(page, row, state_label):
    card = page.locator("#actions li").filter(
        has=page.get_by_text(row["title"], exact=True),
    )
    expect(card).to_have_count(1)
    expect(card.locator("small").first).to_have_text(state_label)
    if state_label == "已写入":
        expect(card.get_by_text("写入时间：", exact=False)).to_be_visible()
    expect(card.locator("code")).to_have_text(row["destination"])
    expect(card.locator("pre")).to_be_visible()
    assert card.locator("pre").text_content() == BODY, "visible full preview differs from the fixture"
    return card


def click_decision(page, card, row, *, approve, confirm):
    dialogs = []

    def handle(dialog):
        dialogs.append((dialog.type, dialog.message))
        dialog.accept() if confirm else dialog.dismiss()

    page.once("dialog", handle)
    name = "批准并写入" if approve else "拒绝写入"
    card.get_by_role("button", name=name, exact=True).click()
    prefix = "批准按以上完整预览写入？" if approve else "拒绝这次写入？"
    assert dialogs == [("confirm", prefix + "\n" + row["title"] + "\n" + row["destination"])]


def action_records(native):
    rows = native.request(BASE)["actions"]
    indexed = {row["title"]: row for row in rows}
    assert len(indexed) == len(rows), "unexpected duplicate fixture preview"
    return indexed


def deny(native, payload, reason):
    try:
        native.request(ACTIONS, payload)
    except ClientError as exc:
        assert str(exc) == reason
    else:
        raise AssertionError("unbound or contradictory decision was accepted")


def snapshot(path):
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode)
    return (path.read_bytes(), info.st_dev, info.st_ino, info.st_mtime_ns, stat.S_IMODE(info.st_mode))


def verify(browser, folder):
    exports = folder / "assistant.sqlite.artifacts"
    outside = folder / "unrelated-local-file.md"
    outside.write_bytes(OWNER_FILE)
    unmodified = snapshot(outside)
    sibling = exports / "unrelated-export.md"
    with application(folder, 1) as (port, app), action_page(browser, port) as (page, origin, writes):
        native = DesktopClient(port)
        epoch = native.request(BASE)["memory_create_epoch"]
        assert page.evaluate("state.memory_create_epoch") == epoch
        reject = make_preview(page, REJECT, native, writes)
        approve = make_preview(page, ACCEPT, native, writes)
        preview = action_records(native)
        assert preview == {REJECT: reject, ACCEPT: approve}
        assert len(preview) == 2 and all(row["state"] == "pending" and row["text"] == BODY
                                         and row["content_sha256"] == sha256(EXPECTED).hexdigest()
                                         for row in preview.values())
        b, a = Path(reject["destination"]), Path(approve["destination"])
        assert a == exports / (approve["id"] + ".md") and b == exports / (reject["id"] + ".md") and a != b
        assert not exports.exists()
        assert writes == [creation_payload(reject, epoch), creation_payload(approve, epoch)]

        denial = {"id": reject["id"], "binding": reject["binding"], "approve": False}
        approval = {"id": approve["id"], "binding": approve["binding"], "approve": True}
        scoped_denial, scoped_approval = {**denial, "epoch": epoch}, {**approval, "epoch": epoch}
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=False)
        assert action_records(native) == preview and len(writes) == 2 and not exports.exists()
        deny(native, {**approval, "binding": reject["binding"]}, "预览不匹配或工作区已迁移，请重新创建预览")
        assert action_records(native) == preview and not exports.exists()

        click_decision(page, focused_card(page, reject, "待核对"), reject, approve=False, confirm=True)
        expect(page.locator("#notice")).to_have_text("已拒绝，未写入。")
        refused = action_records(native)[REJECT]
        focused_card(page, refused, "已拒绝")
        assert refused["decided_at"] and refused["written_at"] is None
        assert refused["state"] == "rejected" and writes[-1] == scoped_denial and not exports.exists()
        assert snapshot(outside) == unmodified

        # A different, already present export must remain byte/identity intact.
        exports.mkdir(mode=0o700)
        sibling.write_bytes(OWNER_FILE)
        sibling_snapshot = snapshot(sibling)
        returned = []

        def lose_completion_ack(route):
            assert route.request.method == "POST" and route.request.post_data_json == scoped_approval
            real = route.fetch(timeout=6000, max_redirects=0)
            assert real.status == 200
            returned.append(real.json())
            route.abort("aborted")

        page.route(origin + ACTIONS, lose_completion_ack)
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=True)
        expect(page.locator("#notice")).to_have_text("已核对：这份文件已写入。")
        expect(focused_card(page, approve, "已写入").get_by_role("button")).to_have_count(0)
        assert len(returned) == 1 and writes == [creation_payload(reject, epoch), creation_payload(approve, epoch),
                                                  scoped_denial, scoped_approval]
        [receipt] = returned
        assert receipt["state"] == "written" and receipt["decided_at"] and receipt["written_at"]
        assert receipt == {**approve, "state": "written", "decided_at": receipt["decided_at"],
                           "written_at": receipt["written_at"]}
        published = snapshot(a)
        assert published[0] == EXPECTED and set(exports.iterdir()) == {a, sibling} and not b.exists()
        assert snapshot(sibling) == sibling_snapshot and snapshot(outside) == unmodified
        assert app.poll() is None
        app.kill()
        assert app.wait(6) != 0, "fixture must really restart the app process"

    with application(folder, 2) as (port, _app), action_page(browser, port) as (page, _origin, writes):
        native = DesktopClient(port)
        expect(focused_card(page, receipt, "已写入").get_by_role("button")).to_have_count(0)
        expect(focused_card(page, refused, "已拒绝").get_by_role("button")).to_have_count(0)
        assert writes == [] and action_records(native) == {ACCEPT: receipt, REJECT: refused}
        assert native.request(ACTIONS, approval) == receipt
        assert native.request(ACTIONS, denial) == refused
        deny(native, {**denial, "approve": True}, "操作已经决定，不可反转")
        assert set(exports.iterdir()) == {a, sibling} and not b.exists()
        assert snapshot(a) == published and snapshot(sibling) == sibling_snapshot
        assert snapshot(outside) == unmodified

        # Simulate the same local owner moving the already delivered file;
        # passive reopen and an explicit historic retry must not recreate it.
        moved = folder / "owner-moved-file.md"
        a.rename(moved)
        assert snapshot(moved) == published and not a.exists()

    with application(folder, 3) as (port, _app), action_page(browser, port) as (page, _origin, writes):
        native = DesktopClient(port)
        expect(focused_card(page, receipt, "已写入").get_by_role("button")).to_have_count(0)
        assert writes == [] and action_records(native) == {ACCEPT: receipt, REJECT: refused}
        assert not a.exists() and native.request(ACTIONS, approval) == receipt and not a.exists()
        with a.open("xb") as user_file:
            user_file.write(OWNER_REPLACEMENT)
        occupant = snapshot(a)
        assert native.request(ACTIONS, approval) == receipt
        assert snapshot(a) == occupant and snapshot(moved) == published and not b.exists()
        assert snapshot(sibling) == sibling_snapshot and snapshot(outside) == unmodified
        assert set(exports.iterdir()) == {a, sibling}


def verify_interrupted_decisions(browser, folder):
    """Check exact read-only fallback at phone width, with no session restart."""
    with application(folder, 1) as (port, _app), action_page(browser, port) as (page, origin, writes):
        page.set_viewport_size({"width": 320, "height": 640})
        native = DesktopClient(port)
        epoch = native.request(BASE)["memory_create_epoch"]
        assert page.evaluate("state.memory_create_epoch") == epoch
        refuse = make_preview(page, REJECT, native, writes)
        approve = make_preview(page, ACCEPT, native, writes)
        previews = action_records(native)
        assert previews == {REJECT: refuse, ACCEPT: approve}
        assert writes == [creation_payload(refuse, epoch), creation_payload(approve, epoch)]
        exports = Path(refuse["destination"]).parent
        assert not exports.exists()
        returned = []

        def drop_decision(route):
            reply = route.fetch(timeout=6000, max_redirects=0)
            assert reply.status == 200
            returned.append(reply.json())
            route.abort("aborted")

        def unavailable(route):
            assert route.request.method == "GET"
            route.abort("aborted")

        page.route(origin + BASE, unavailable)
        page.route(origin + ACTIONS, drop_decision)
        click_decision(page, focused_card(page, refuse, "待核对"), refuse, approve=False, confirm=True)
        unknown = focused_card(page, refuse, "回执待核对")
        expect(unknown.get_by_role("button")).to_have_count(1)
        expect(unknown.locator("small").first).to_be_focused()
        check = unknown.get_by_role("button", name="核对本机记录", exact=True)
        expect(check).to_be_visible()
        expect(page.locator("#actionCount")).to_have_text("(1 待核对 · 1 待确认结果)")
        assert check.bounding_box()["height"] >= 44
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert len(writes) == 3 and len(returned) == 1 and returned[0]["state"] == "rejected"
        assert not exports.exists()
        page.unroute(origin + ACTIONS, drop_decision)
        page.unroute(origin + BASE, unavailable)
        # A different binding cannot confirm a decision, even with a matching ID.
        wrong = native.request(BASE)
        next(x for x in wrong["actions"] if x["id"] == refuse["id"])["binding"] = approve["binding"]
        page.route(origin + BASE, lambda route: route.fulfill(json=wrong), times=1)
        with page.expect_response(origin + BASE):
            check.click()
        expect(check).to_be_visible()
        assert len(writes) == 3 and not exports.exists()
        check.click()
        expect(focused_card(page, refuse, "已拒绝").get_by_role("button")).to_have_count(0)
        expect(page.locator("#notice")).to_have_text("已核对：已拒绝，未写入。")
        expect(unknown.locator("small").first).to_be_focused()
        assert len(writes) == 3 and not exports.exists()

        # A lost request before dispatch must leave an undecided preview, never
        # an inferred success. A separate fresh confirmation is required.
        page.route(origin + ACTIONS, lambda route: route.abort("aborted"), times=1)
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=True)
        expect(page.locator("#notice")).to_have_text("本机仍显示待核对，请确认预览后再决定。")
        assert len(writes) == 4 and not exports.exists() and action_records(native)[ACCEPT] == approve

        # Hold the response of a snapshot begun *before* the successful POST.
        # Let the response arrive late. It must not restore stale buttons.
        held = []

        def hold_snapshot(route):
            held.append((route, route.fetch(timeout=6000, max_redirects=0)))

        page.route(origin + BASE, hold_snapshot, times=1)
        with page.expect_request(origin + BASE):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        deadline = monotonic() + 5
        while not held and monotonic() < deadline:
            page.wait_for_timeout(10)
        (delayed, old), = held
        assert next(x for x in old.json()["actions"] if x["id"] == approve["id"])["state"] == "pending"
        page.route(origin + BASE, unavailable)
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=True)
        expect(page.locator("#notice")).to_have_text("已收到文件写入回执。")
        expect(focused_card(page, approve, "已写入").get_by_role("button")).to_have_count(0)
        with page.expect_request_finished(lambda r: r.url == origin + BASE):
            delayed.fulfill(response=old)
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(focused_card(page, approve, "已写入").get_by_role("button")).to_have_count(0)
        assert len(writes) == 5 and not Path(refuse["destination"]).exists()
        assert set(exports.iterdir()) == {Path(approve["destination"])}
        assert snapshot(Path(approve["destination"]))[0] == EXPECTED
        page.unroute(origin + BASE, unavailable)

        # The service can persist explicit approval but refuse to overwrite a
        # pre-existing owner file. Do not mistake that for a write receipt.
        blocked = make_preview(page, "已有文件", native, writes)
        assert blocked["id"] not in {refuse["id"], approve["id"]}
        assert action_records(native)["已有文件"] == blocked
        target = Path(blocked["destination"])
        target.write_bytes(OWNER_FILE)
        initial = snapshot(target)
        click_decision(page, focused_card(page, blocked, "待核对"), blocked, approve=True, confirm=True)
        expect(page.locator("#notice")).to_contain_text("尚无写入回执")
        approved = focused_card(page, blocked, "已批准，等待写入回执")
        expect(approved.get_by_role("button")).to_have_text("重试同一写入")
        assert writes == [
            creation_payload(refuse, epoch), creation_payload(approve, epoch),
            {"id": refuse["id"], "binding": refuse["binding"], "approve": False, "epoch": epoch},
            {"id": approve["id"], "binding": approve["binding"], "approve": True, "epoch": epoch},
            {"id": approve["id"], "binding": approve["binding"], "approve": True, "epoch": epoch},
            creation_payload(blocked, epoch),
            {"id": blocked["id"], "binding": blocked["binding"], "approve": True, "epoch": epoch},
        ] and snapshot(target) == initial
        assert action_records(native)["已有文件"]["written_at"] is None

    # A fresh offline service and browser must surface an unfinished delivery
    # even when no *undecided* preview remains. Reopening is read-only.
    with application(folder, 2) as (port, _app), action_page(browser, port, open_panel=False) as (page, _origin, writes):
        epoch = DesktopClient(port).request(BASE)["memory_create_epoch"]
        assert page.evaluate("state.memory_create_epoch") == epoch
        summary = page.locator("#actionPanel summary")
        expect(summary).to_contain_text("1 已批准待处理")
        assert not page.locator("#actionPanel").evaluate("panel => panel.open")
        assert writes == [] and snapshot(target) == initial
        summary.click()
        unresolved = focused_card(page, blocked, "已批准，等待写入回执")
        expect(unresolved).to_contain_text("不会自动重试")
        owner_copy = folder / "owner-retained.md"
        target.rename(owner_copy)  # only the fixture owner resolves the collision
        assert not target.exists() and writes == []
        page.once("dialog", lambda dialog: dialog.accept())
        unresolved.get_by_role("button", name="重试同一写入").click()
        expect(focused_card(page, blocked, "已写入").get_by_role("button")).to_have_count(0)
        expect(summary).not_to_contain_text("已批准待处理")
        assert writes == [{"id": blocked["id"], "binding": blocked["binding"], "approve": True, "epoch": epoch}]
        assert target.read_bytes() == EXPECTED and snapshot(owner_copy) == initial



def verify_draft_decision_recovery(browser, folder):
    """A committed draft decision survives a lost receipt without posting it again."""
    with application(folder, 1) as (port, _app):
        native = DesktopClient(port)
        first, second, third = [native.request(BASE + "/drafts", {"text": text})
                                for text in ("合成一号", "合成二号", "合成三号")]
        with action_page(browser, port) as (page, origin, _action_writes):
            page.locator("#draftCount").click()
            epoch = native.request(BASE)["memory_create_epoch"]
            assert page.evaluate("state.memory_create_epoch") == epoch
            decisions, reads = [], []
            path = origin + BASE + "/drafts"
            page.on("request", lambda r: decisions.append(r.post_data_json)
                    if r.url == path and r.method == "POST" else None)
            card = lambda row: page.locator("#drafts li").filter(has=page.get_by_text(row["text"], exact=True))
            def lose_commit(route):
                response = route.fetch(timeout=6000, max_redirects=0)
                try:
                    assert response.ok and response.json()["state"] == "rejected"
                finally:
                    response.dispose()
                route.abort("aborted")
            def read_unavailable(route):
                assert route.request.method == "GET"
                reads.append(True)
                route.abort("aborted")
            page.route(origin + BASE, read_unavailable)
            page.route(path, lose_commit, times=1)
            card(first).get_by_role("button", name="拒绝", exact=True).click()
            check = card(first).get_by_role("button", name="核对草稿状态")
            expect(check).to_be_visible()
            expect(card(first).get_by_role("button")).to_have_count(1)
            assert decisions == [{"id": first["id"], "approve": False, "epoch": epoch}] and reads == [True]
            assert next(r for r in native.request(BASE)["drafts"] if r["id"] == first["id"])["state"] == "rejected"
            page.unroute(origin + BASE, read_unavailable)
            # An altered creation identity does not bind to this decision.
            wrong = native.request(BASE)
            wrong["drafts"] = [{**r, "created_at": "wrong"} if r["id"] == first["id"] else r for r in wrong["drafts"]]
            page.route(origin + BASE, lambda route: route.fulfill(json=wrong), times=1)
            with page.expect_request_finished(lambda r: r.url == origin + BASE): check.click()
            expect(check).to_be_visible()
            check.click()
            expect(card(first).get_by_text("已拒绝", exact=True)).to_be_visible()
            expect(card(first).get_by_role("button")).to_have_count(0)
            expect(card(first).get_by_role("link")).to_have_count(0)
            assert len(decisions) == 1
            # A list request begun before the next decision is held until after
            # its POST receipt. There must be no second decision or stale buttons.
            held = []
            def hold_old(route):
                held.append(route)
                page.evaluate("window.__oldDraftListHeld = true")
            page.route(origin + BASE, hold_old, times=1)
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            page.wait_for_function("window.__oldDraftListHeld === true", timeout=6000)
            old_route, = held
            old = old_route.fetch(timeout=6000, max_redirects=0)
            try:
                assert old.ok and next(x for x in old.json()["drafts"] if x["id"] == second["id"])["state"] == "pending"
                old_body = old.body()
            finally:
                old.dispose()
            # Valid approval receipt is sufficient without any further list read.
            page.route(origin + BASE, read_unavailable)
            card(second).get_by_role("button", name="批准", exact=True).click()
            expect(card(second).get_by_role("link", name="下载交付物")).to_be_visible()
            assert decisions[-1] == {"id": second["id"], "approve": True, "epoch": epoch} and len(decisions) == 2
            with page.expect_request_finished(lambda r: r.url == origin + BASE):
                old_route.fulfill(status=200, content_type="application/json", body=old_body)
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            expect(card(second).get_by_role("link", name="下载交付物")).to_be_visible()
            expect(card(second).get_by_role("button")).to_have_count(0)
            assert reads == [True] and len(decisions) == 2
            # A dropped request takes the same read-only path, not a hidden replay.
            page.unroute(origin + BASE, read_unavailable)
            page.route(path, lambda route: route.abort("aborted"), times=1)
            card(third).get_by_role("button", name="拒绝", exact=True).click()
            expect(page.locator("#notice")).to_have_text(DRAFT_STILL_UNCERTAIN)
            expect(card(third).get_by_role("button", name="核对草稿状态")).to_be_visible()
            expect(card(third).get_by_role("button")).to_have_count(1)
            assert len(decisions) == 3
    with application(folder, 2) as (port, _app):
        rows = DesktopClient(port).request(BASE)["drafts"]
        assert {r["id"]: r["state"] for r in rows} == {
            first["id"]: "rejected", second["id"]: "approved", third["id"]: "pending"}
        assert not (folder / "assistant.sqlite.artifacts").exists()


def verify_draft_pending_read_not_proof(browser, folder):
    """The accepted POST may commit after its waiter saw the same draft pending."""
    arrived, release = folder / "decision-arrived", folder / "decision-release"
    with application(folder, 1, hold_draft=True) as (port, _app):
        native = DesktopClient(port)
        target = native.request(BASE + "/drafts", {"text": "合成延迟决定"})
        with action_page(browser, port) as (page, origin, _action_writes):
            page.locator("#draftCount").click()
            epoch = native.request(BASE)["memory_create_epoch"]
            assert page.evaluate("state.memory_create_epoch") == epoch
            path = origin + BASE + "/drafts"
            card = page.locator("#drafts li").filter(has=page.get_by_text(target["text"], exact=True))
            decisions, status_reads = [], []
            page.on("request", lambda r: decisions.append(r.post_data_json)
                    if r.url == path and r.method == "POST" else None)
            page.on("request", lambda r: status_reads.append(True)
                    if r.url == origin + BASE and r.method == "GET" else None)
            # Interrupt the browser's actual fetch only after the service entered
            # its decision handler. Do not forward, retry or synthesize this POST.
            page.evaluate("""path => {
                const original = window.fetch.bind(window);
                window.fetch = (url, opts) => {
                    if (new URL(url, location.href).href !== path || opts?.method !== 'POST')
                        return original(url, opts);
                    const test = new AbortController();
                    window.interruptTestDraft = () => test.abort();
                    return original(url, {...opts, signal: AbortSignal.any([opts.signal, test.signal])});
                };
            }""", path)
            try:
                card.get_by_role("button", name="拒绝", exact=True).click()
                deadline = monotonic() + 6
                while not arrived.exists() and monotonic() < deadline:
                    page.wait_for_timeout(20)
                assert arrived.read_text(encoding="ascii") == target["id"]
                assert native.request(BASE)["drafts"] == [target]
                with page.expect_response(lambda r: r.url == origin + BASE and r.status == 200):
                    page.evaluate("window.interruptTestDraft()")
                check = card.get_by_role("button", name="核对草稿状态")
                expect(page.locator("#notice")).to_have_text(DRAFT_STILL_UNCERTAIN)
                expect(check).to_be_visible()
                expect(card.get_by_role("button")).to_have_count(1)
                expect(card.get_by_role("link")).to_have_count(0)
                assert len(status_reads) == 1
                check.click()
                expect(page.locator("#notice")).to_have_text(DRAFT_STILL_UNCERTAIN)
                expect(check).to_be_visible()
                assert len(status_reads) == 2 and native.request(BASE)["drafts"] == [target]
            finally:
                release.touch()
            deadline = monotonic() + 6
            terminal = {**target, "state": "rejected"}
            while native.request(BASE)["drafts"] != [terminal] and monotonic() < deadline:
                page.wait_for_timeout(20)
            assert native.request(BASE)["drafts"] == [terminal]
            check.click()
            expect(card.get_by_text("已拒绝", exact=True)).to_be_visible()
            expect(card.get_by_role("button")).to_have_count(0)
            expect(card.get_by_role("link")).to_have_count(0)
            assert decisions == [{"id": target["id"], "approve": False, "epoch": epoch}]
            assert not (folder / "assistant.sqlite.artifacts").exists()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-approval-receipt-") as tmp, sync_playwright() as pw:
        expect.set_options(timeout=8000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            # The app resolves the database path before deriving export destinations.
            with TemporaryDirectory(prefix="dot-draft-pending-") as pending:
                verify_draft_pending_read_not_proof(browser, Path(pending).resolve(strict=True))
            with TemporaryDirectory(prefix="dot-draft-check-") as drafts:
                verify_draft_decision_recovery(browser, Path(drafts).resolve(strict=True))
            verify(browser, Path(tmp).resolve(strict=True))
            with TemporaryDirectory(prefix="dot-approval-check-") as other:
                verify_interrupted_decisions(browser, Path(other).resolve(strict=True))
            print(f"PASS: Chromium {browser.version}; cancel, bound refusal, one approved file, "
                  "read-only recovery, late snapshot, bound draft decisions across restart, no replay or overwrite.")
        finally:
            browser.close()
