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


@contextmanager
def application(folder, lifetime):
    logfile = folder / f"instance-{lifetime}.log"
    with logfile.open("wb") as stream:
        app = subprocess.Popen([sys.executable, "-B", "-u", str(ROOT / "server.py"),
                                "--db", str(folder / "assistant.sqlite"), "--port", "0"],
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
def action_page(browser, port):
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
        page.locator("#actionPanel summary").click()
        yield page, origin, writes
        assert not violations and not page_errors, "unexpected page request or JavaScript error"
    finally:
        context.close()


def make_preview(page, title):
    page.locator("#actionTitle").fill(title)
    page.locator("#actionText").fill(BODY)
    page.get_by_role("button", name="生成写入预览", exact=True).click()
    expect(page.locator("#notice")).to_have_text("仅生成了预览，未写入文件。")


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
    return {row["title"]: row for row in rows}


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
        make_preview(page, REJECT)
        make_preview(page, ACCEPT)
        preview = action_records(native)
        assert len(preview) == 2 and all(row["state"] == "pending" and row["text"] == BODY
                                         and row["content_sha256"] == sha256(EXPECTED).hexdigest()
                                         for row in preview.values())
        reject, approve = preview[REJECT], preview[ACCEPT]
        b, a = Path(reject["destination"]), Path(approve["destination"])
        assert a == exports / (approve["id"] + ".md") and b == exports / (reject["id"] + ".md") and a != b
        assert not exports.exists()
        assert writes == [{"title": REJECT, "text": BODY}, {"title": ACCEPT, "text": BODY}]

        denial = {"id": reject["id"], "binding": reject["binding"], "approve": False}
        approval = {"id": approve["id"], "binding": approve["binding"], "approve": True}
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=False)
        assert action_records(native) == preview and len(writes) == 2 and not exports.exists()
        deny(native, {**approval, "binding": reject["binding"]}, "预览不匹配或工作区已迁移，请重新创建预览")
        assert action_records(native) == preview and not exports.exists()

        click_decision(page, focused_card(page, reject, "待核对"), reject, approve=False, confirm=True)
        expect(page.locator("#notice")).to_have_text("已拒绝，未写入。")
        refused = action_records(native)[REJECT]
        focused_card(page, refused, "已拒绝")
        assert refused["decided_at"] and refused["written_at"] is None
        assert refused["state"] == "rejected" and writes[-1] == denial and not exports.exists()
        assert snapshot(outside) == unmodified

        # A different, already present export must remain byte/identity intact.
        exports.mkdir(mode=0o700)
        sibling.write_bytes(OWNER_FILE)
        sibling_snapshot = snapshot(sibling)
        returned = []

        def lose_completion_ack(route):
            assert route.request.method == "POST" and route.request.post_data_json == approval
            real = route.fetch(timeout=6000, max_redirects=0)
            assert real.status == 200
            returned.append(real.json())
            route.abort("aborted")

        page.route(origin + ACTIONS, lose_completion_ack)
        click_decision(page, focused_card(page, approve, "待核对"), approve, approve=True, confirm=True)
        expect(page.locator("#notice")).to_have_text("无法联系本机服务，请确认服务仍在运行。")
        assert len(returned) == 1 and writes[-1] == approval and len(writes) == 4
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


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-approval-receipt-") as tmp, sync_playwright() as pw:
        expect.set_options(timeout=8000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            verify(browser, Path(tmp))
            print(f"PASS: Chromium {browser.version}; cancel, bound refusal, one approved file, "
                  "lost acknowledgement, same receipt across restart, no recreation or overwrite.")
        finally:
            browser.close()
