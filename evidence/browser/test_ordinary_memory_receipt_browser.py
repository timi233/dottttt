"""Ordinary local Web retains committed memory changes when the snapshot is lost.

Run: CHROME=/path/to/chromium PYTHONPATH=. python -B evidence/browser/test_ordinary_memory_receipt_browser.py
Only synthetic data; no configured model. Faults affect response delivery, not SQLite.
"""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from playwright.sync_api import expect, sync_playwright

from assistant_store import memory_create_id, memory_match
from test_memory_snapshot_browser import BASE, NOTES, ROOT, DesktopClient, change_memory, memory_rows


OLD, EDIT, KEEP, UNSURE = ("WEB-A01 原本的合成笔记", "WEB-A02 修改后的合成笔记",
                           "WEB-B02 保留的合成笔记", "WEB-C03 合成的未确认回执")
READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([0-9]{1,5})/  \[offline\]\r?$", re.M)

# One-shot eligibility is issued only when this program creates a new scenario
# directory. A restart, arbitrary caller or replaced directory is not evidence.
_FRESH_DIRS = {}


def _dir_registration(path):
    # Same proof as before, but preserve the fixed reason when issuance fails.
    try:
        info = path.lstat()
        if not path.is_absolute():
            return None, "noncanonical directory: relative path"
        resolved = path.resolve(strict=True)
        if resolved != path:
            # Describe the mismatch without revealing either path. Never use
            # the resolved location to issue eligibility for a rejected input.
            if resolved.parent != path.parent:
                return None, "noncanonical directory: resolved parent differs"
            return None, "noncanonical directory: resolved name differs"
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return None, "not a plain directory"
        if not info.st_ino:
            return None, "directory identity unavailable"
        return (info.st_dev, info.st_ino), "registered"
    except (OSError, ValueError, RuntimeError):
        return None, "directory metadata unavailable"


def _dir_identity(path):
    return _dir_registration(path)[0]


def _reaped_output_evidence(output, child):
    """Observe only the child's original capture, never as a late grant of readiness."""
    if child.returncode is None:
        return "not reaped"
    try:
        info = os.fstat(output.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return "not inspected (type or size)"
        output.seek(0)
        data = output.read(4097)
        if len(data) > 4096:
            return "not inspected (type or size)"
        if not data:
            return "empty"
        match = READY.search(data)
        if match and 0 < int(match[1]) <= 65535:
            return "offline marker present at reap"
        return "other output"
    except (OSError, ValueError):
        return "unavailable"


def _closed_schema_evidence(work, owned, child):
    """Only durable catalog sentinels after the old failure and full child reap."""
    try:
        if owned is None:
            return "not-inspected (fresh empty workspace not proved)"
        if child.returncode is None:
            return "not-inspected (child not reaped)"
        if _dir_identity(work) != owned:
            return "not-inspected (directory identity changed or unavailable)"
        db = work / "ordinary.sqlite"
        # Never inspect/recover a live, redirected, oversized or journaled file.
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                db.with_name(db.name + suffix).lstat()
            except FileNotFoundError:
                continue
            return "sidecar-present/not-inspected"
        info = db.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return "not-inspected (database file identity not proved)"
        if info.st_size == 0:
            return "empty database file/not-inspected"
        if not 0 < info.st_size <= 2 * 1024 * 1024:
            return "not-inspected (database outside evidence size limit)"
        if db.resolve(strict=True) != db:
            return "not-inspected (database file identity not proved)"
        # No user tables or row values. The closed, private, clean fixture may
        # only be opened read-only. None of these bits prove where it paused.
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as con:
            keys = (("table", "outbox"), ("table", "workbench_tasks"), ("trigger", "workbench_terminal_alert"),
                    ("table", "assistant_drafts"), ("table", "local_markdown_actions"))
            seen = set(con.execute("SELECT type,name FROM sqlite_schema WHERE name IN (?,?,?,?,?)",
                                   tuple(name for _, name in keys)))
        return "inbox/workbench/terminal/assistant/actions=" + "".join("1" if k in seen else "0" for k in keys)
    except FileNotFoundError:
        return "not-present"
    except sqlite3.Error:
        return "not-inspected (catalog query unavailable)"
    except (OSError, ValueError, RuntimeError):
        return "not-inspected (filesystem evidence unavailable)"


@contextmanager
def ordinary_app(work, run):
    owned, reason = _FRESH_DIRS.pop(work, (None, "unregistered"))
    if run != 1:
        owned, reason = None, "restart"
    if owned is not None:
        try:
            (work / "ordinary.sqlite").lstat()
        except FileNotFoundError:
            pass
        except OSError:
            owned, reason = None, "preflight unavailable"
        else:
            owned, reason = None, "database already existed"
    log = work / f"offline-app-{run}.log"
    with log.open("w+b") as output:
        child = subprocess.Popen([sys.executable, "-B", "-u", str(ROOT / "server.py"),
                                  "--db", str(work / "ordinary.sqlite"), "--port", "0"],
                                 cwd=work, stdout=output, stderr=subprocess.STDOUT,
                                 env={**os.environ, "HOME": str(work), "USERPROFILE": str(work)})
        try:
            deadline = monotonic() + 12
            while monotonic() < deadline and child.poll() is None:
                if match := READY.search(log.read_bytes()):
                    yield int(match[1])
                    return
                sleep(.025)
            exit_code = child.poll()
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        detail = _closed_schema_evidence(work, owned, child) if exit_code is None else "not-inspected"
        captured = _reaped_output_evidence(output, child)
        raise AssertionError(f"ordinary offline server did not start; output={captured}; fixture={reason} "
                             f"(exit={exit_code}); cold catalog: {detail}")


@contextmanager
def ordinary_web(browser, port, width):
    origin = f"http://127.0.0.1:{port}"
    context = browser.new_context(viewport={"width": width, "height": 800})
    errors, outside, writes = [], [], []

    def local_only(route):
        if route.request.url.startswith(origin + "/"):
            route.continue_()
        else:
            outside.append(True)
            route.abort()

    context.route("**/*", local_only)
    page = context.new_page()
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda r: writes.append(r.post_data_json)
            if r.method == "POST" and r.url in (origin + NOTES, origin + NOTES + "/once") else None)
    try:
        assert page.goto(origin + "/assistant").status == 200
        expect(page.locator("#mode")).to_have_text("离线模式")
        page.locator("#memPanel summary").click()
        yield page, origin, writes
        assert not errors and not outside, (errors, outside)
    finally:
        context.close()


def committed_delete_when_list_response_lost(browser, work, width):
    with ordinary_app(work, 1) as port:
        local = DesktopClient(port)
        retained = local.request(NOTES, {"text": KEEP})
        deleted = local.request(NOTES, {"text": OLD})
        epoch = local.request(BASE)["memory_create_epoch"]
        with ordinary_web(browser, port, width) as (page, origin, writes):
            assert page.evaluate("state.memory_create_epoch") == epoch
            memory_rows(page, [OLD, KEEP])
            discarded = []

            def lose_refetch(route):
                assert route.request.method == "GET"
                discarded.append(route.fetch().status)
                route.abort("connectionfailed")

            page.route(origin + BASE, lose_refetch, times=1)
            change_memory(page, OLD, edit=EDIT)
            expect(page.locator("#notice")).to_contain_text("记忆已更新。")
            expect(page.locator("#notice")).to_contain_text("暂未核对")
            memory_rows(page, [EDIT, KEEP])
            assert local.request(BASE)["memory"] == [{**deleted, "text": EDIT}, retained]

            page.route(origin + BASE, lose_refetch, times=1)
            change_memory(page, EDIT)
            expect(page.locator("#notice")).to_have_text("记忆已删除。 其他变化暂未核对，请稍后刷新。")
            assert discarded == [200, 200], "both real committed reconciliation GETs must be lost"
            assert writes == [
                {"id": deleted["id"], "text": EDIT, "if_match": memory_match(deleted["id"], OLD), "epoch": epoch},
                {"id": deleted["id"], "delete": True, "if_match": memory_match(deleted["id"], EDIT), "epoch": epoch},
            ]
            assert local.request(BASE)["memory"] == [retained], "DELETE actually committed"
            memory_rows(page, [KEEP])
            expect(page.locator("#notice")).to_contain_text("记忆已删除。")
            expect(page.locator("#notice")).to_contain_text("暂未核对")
            assert page.evaluate("document.documentElement.scrollWidth===window.innerWidth")
    with ordinary_app(work, 2) as port, ordinary_web(browser, port, width) as (page, _, writes):
        memory_rows(page, [KEEP])
        assert not writes and DesktopClient(port).request(BASE)["memory"] == [retained]


def unknown_delete_response_never_claims_success_or_repeats(browser, work):
    with ordinary_app(work, 1) as port:
        local = DesktopClient(port)
        unsure = local.request(NOTES, {"text": UNSURE})
        epoch = local.request(BASE)["memory_create_epoch"]
        with ordinary_web(browser, port, 390) as (page, origin, writes):
            assert page.evaluate("state.memory_create_epoch") == epoch
            memory_rows(page, [UNSURE])
            discarded = []

            def lose_post_receipt(route):
                assert route.request.method == "POST"
                reply = route.fetch()
                discarded.append((reply.status, reply.json()))
                route.abort("connectionfailed")

            page.route(origin + NOTES, lose_post_receipt, times=1)
            change_memory(page, UNSURE)
            expect(page.locator("#notice")).to_contain_text("未确认")
            expect(page.locator("#notice")).not_to_contain_text("已删除")
            expect(page.locator("#notice")).not_to_contain_text("失败")
            expect(page.get_by_role("button", name="查记忆")).to_be_enabled()
            assert discarded == [(200, {"ok": True})] and local.request(BASE)["memory"] == []
            assert writes == [{"id": unsure["id"], "delete": True, "if_match": memory_match(unsure["id"], UNSURE), "epoch": epoch}]
            memory_rows(page, [UNSURE])  # No receipt: do not speculate locally.
            assert page.reload().status == 200
            expect(page.locator("#mode")).to_have_text("离线模式")
            memory_rows(page, [])
            assert len(writes) == 1


def concurrent_owner_update(browser, work):
    with ordinary_app(work, 1) as port:
        local = DesktopClient(port)
        item = local.request(NOTES, {"text": OLD})
        key = item["id"]
        epoch = local.request(BASE)["memory_create_epoch"]
        with ordinary_web(browser, port, 390) as (page, origin, writes):
            assert page.evaluate("state.memory_create_epoch") == epoch
            memory_rows(page, [OLD])
            for previous, current, edit in ((OLD, EDIT, UNSURE), (EDIT, KEEP, None)):
                # Change the actual note on another client after this browser
                # sends its request, before the service receives it.
                def race(route):
                    local.request(NOTES, {"id": key, "text": current,
                                          "if_match": memory_match(key, previous)})
                    route.continue_()

                page.route(origin + NOTES, race, times=1)
                change_memory(page, previous, edit=edit)
                expect(page.locator("#notice")).to_contain_text("未执行本次操作")
                memory_rows(page, [current])
                assert local.request(BASE)["memory"] == [{**item, "text": current}]
            assert writes == [
                {"id": key, "text": UNSURE, "if_match": memory_match(key, OLD), "epoch": epoch},
                {"id": key, "delete": True, "if_match": memory_match(key, EDIT), "epoch": epoch},
            ]
            # No automatic overwrite/retry. A fresh explicit edit can proceed.
            change_memory(page, KEEP, edit=UNSURE)
            expect(page.locator("#notice")).to_have_text("记忆已更新。")
            memory_rows(page, [UNSURE])
            assert len(writes) == 3 and writes[-1] == {"id": key, "text": UNSURE,
                                                      "if_match": memory_match(key, KEEP), "epoch": epoch}
    with ordinary_app(work, 2) as port, ordinary_web(browser, port, 390) as (page, _, writes):
        epoch = DesktopClient(port).request(BASE)["memory_create_epoch"]
        assert page.evaluate("state.memory_create_epoch") == epoch
        memory_rows(page, [UNSURE])
        assert not writes and DesktopClient(port).request(BASE)["memory"] == [{**item, "text": UNSURE}]
        change_memory(page, UNSURE)
        memory_rows(page, [])
        assert writes == [{"id": key, "delete": True, "if_match": memory_match(key, UNSURE), "epoch": epoch}]


def late_save_preserves_next_draft(browser, work):
    with ordinary_app(work, 1) as port, ordinary_web(browser, port, 1280) as (page, origin, writes):
        field = page.get_by_label("要记住的内容")
        # During an outstanding receipt the same submit control is named
        # "正在保存…". A live locator for its idle accessible name would
        # wait until the request has already returned (or aborted).
        save = page.locator("#memForm button[type=submit]")
        expect(save).to_have_accessible_name("保存记忆")
        local = DesktopClient(port)
        # Read the expected server epoch before deliberately withholding the
        # browser's only POST. Do not spend its existing 12-second response
        # budget on a second, unrelated whole-dashboard request.
        initial = local.request(BASE)
        assert initial["memory"] == []
        epoch = initial["memory_create_epoch"]
        target = origin + NOTES + "/once"
        held, phases, statuses, failures = [], [], [], []
        began = monotonic()

        def mark(label):
            if len(phases) < 32:
                phases.append(f"{round((monotonic()-began)*1000)}ms:{label}")

        def request(req):
            if req.url == target and req.method == "POST":
                mark("browser-request")

        def received(reply):
            if reply.url == target and reply.request.method == "POST":
                if len(statuses) < 8:
                    statuses.append(reply.status)
                mark("browser-response")

        def failed(req):
            if req.url == target and req.method == "POST":
                category = req.failure
                if len(failures) < 8:
                    failures.append(category if category in (
                        "net::ERR_ABORTED", "net::ERR_TIMED_OUT", "net::ERR_CONNECTION_FAILED",
                        "net::ERR_FAILED") else "other-network-failure")
                mark("browser-failed")

        page.on("request", request)
        page.on("response", received)
        page.on("requestfailed", failed)
        # Observe the original page fetch and its existing abort signal. No
        # deadline, headers, promise outcome or response bytes are replaced.
        # A late fixture assertion can distinguish a timed-out fetch from
        # a rejected or missing browser response without logging note data.
        page.evaluate("""target => {
          const original=window.fetch, phases=[];
          window.__qaMemoryCreateTiming=phases;
          window.fetch=function(input,options){
            if(typeof input!=='string'||new URL(input,location.href).href!==target||options?.method!=='POST')
              return original.call(this,input,options);
            const began=performance.now();
            window.__qaMemoryCreateStarted=began;
            const note=label=>{if(phases.length<16)phases.push([Math.round(performance.now()-began),label])};
            note('fetch-enter');
            options.signal?.addEventListener('abort',()=>note('signal-aborted'),{once:true});
            const result=original.call(this,input,options);
            result.then(reply=>note('headers-'+reply.status),error=>
              note(error?.name==='AbortError'?'AbortError':error?.name==='TypeError'?'TypeError':'other-fetch-error'));
            return result;
          };
        }""", target)

        def hold_post(route):
            # Signal interception only. Do no response I/O or nested page
            # evaluation in this callback: the main test owns the fetch.
            held.append(route)
            mark("route-held")

        page.route(target, hold_post, times=1)
        field.fill(OLD)
        try:
            began = monotonic()
            end = began + 6
            with page.expect_request(lambda req: req.url == target and req.method == "POST", timeout=6000):
                save.click()
            while not held and monotonic() < end:
                page.wait_for_timeout(10)
            route, = held
            payload = route.request.post_data_json
            assert route.request.method == "POST" and set(payload) == {"text","request_id","creation_epoch"}
            assert payload["text"] == OLD and payload["creation_epoch"] == epoch
            exact_id = memory_create_id(epoch,payload["request_id"])
            mark("upstream-fetch")
            response = route.fetch(max_redirects=0, timeout=6000)
            try:
                receipt = response.json()
                assert response.status == 200 and receipt["text"] == OLD and receipt["id"] == exact_id
                mark("upstream-committed-receipt")
                # The actual server only returned this exact receipt after
                # its write committed. The browser hasn't received it yet.
                assert statuses == []
                field.fill(EDIT)
                mark("next-draft-edited")
                # Inspect the actual stable control while the original
                # browser request is still held, not an idle-name locator.
                disabled_during_save = save.is_disabled(timeout=2000)
                expect(save).to_have_accessible_name("正在保存…", timeout=2000)
                mark("pending-submit-state")
                assert disabled_during_save, "submit must remain disabled during the held receipt"
                before_release = page.evaluate("performance.now()-window.__qaMemoryCreateStarted")
                assert 0 <= before_release < 12000, "positive receipt fixture exceeded the browser deadline"
                # Preserve the actual HTTP response/headers, and release
                # promptly after the required input interaction. Verify the
                # independent persisted row outside this held interval.
                route.fulfill(response=response)
                mark("route-fulfilled")
            finally:
                response.dispose()
            memory_rows(page, [OLD])
            expect(field).to_have_value(EDIT)
            expect(page.locator("#notice")).to_have_text("上一条记忆已保存。输入框里的内容尚未保存。")
            mark("confirmed-notice")
            assert disabled_during_save
            expect(save).to_be_enabled()
            expect(save).to_have_accessible_name("保存记忆")
            # Actual unchanged fetch signal/clock: this is a positive
            # delayed receipt, not a recovery after the real abort deadline.
            wire = page.evaluate("window.__qaMemoryCreateTiming")
            assert (len(wire) == 2 and wire[0][1] == "fetch-enter" and wire[1][1] == "headers-200"
                    and 0 <= wire[0][0] <= wire[1][0] < 12000), wire
            assert statuses == [200] and not failures
            assert writes == [payload], "typing must not enqueue the next draft"
            assert local.request(BASE)["memory"] == [receipt]
            save.click()
            memory_rows(page, [EDIT, OLD])
            expect(field).to_have_value("")
            first, second = writes
            assert first == payload and set(second) == set(first) and second["text"] == EDIT
            assert first["request_id"] != second["request_id"] and first["creation_epoch"] == second["creation_epoch"]
            saved = local.request(BASE)["memory"]
            assert [row["id"] for row in saved] == [
                memory_create_id(second["creation_epoch"],second["request_id"]), exact_id]
            assert [row["text"] for row in saved] == [EDIT, OLD] and saved[1] == receipt
        except Exception as exc:
            try:
                wire = page.evaluate("window.__qaMemoryCreateTiming")
            except Exception:
                wire = "not observed"
            exc.add_note(f"Held memory receipt phases={phases!r}; browser statuses={statuses!r}; "
                         f"failure categories={failures!r}; original fetch clock={wire!r}")
            raise
    with ordinary_app(work, 2) as port:
        assert DesktopClient(port).request(BASE)["memory"] == saved


if __name__ == "__main__":
    with TemporaryDirectory(prefix="dot-ordinary-web-memory-") as path, sync_playwright() as pw:
        expect.set_options(timeout=6000)
        browser = pw.chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        try:
            work = Path(path)
            destinations = [work / name for name in ("narrow", "wide", "unknown", "conflict", "late-create")]
            for candidate in destinations:
                candidate.mkdir()
                _FRESH_DIRS[candidate] = _dir_registration(candidate)
            committed_delete_when_list_response_lost(browser, destinations[0], 320)
            committed_delete_when_list_response_lost(browser, destinations[1], 1440)
            unknown_delete_response_never_claims_success_or_repeats(browser, destinations[2])
            concurrent_owner_update(browser, destinations[3])
            late_save_preserves_next_draft(browser, destinations[4])
            print(f"PASS: Chromium {browser.version}; committed edit/delete and failed reconciliation at 320/1440, "
                  "stale edit/delete rejected, fresh retry persisted, lost receipt stays unknown, next draft preserved; offline.")
        finally:
            browser.close()
