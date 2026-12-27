"""Use a saved receipt to recheck one Excel cell in the real Workbench UI."""
from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from assistant_desktop import AssistantAPI, BASE, ChatAttachmentBatch, read_chat_attachments, submit_chat_attachments
from evidence.browser.test_chat_attachment_batches_browser import service
from evidence.browser.test_proactive_crash_browser import open_notice_task
from evidence.browser.test_xlsx_filter_browser import QUERY, ordinary_sheet


@skipUnless(os.environ.get("CHROME"), "requires an existing Chromium binary")
class XlsxCitedCellBrowser(TestCase):
    def test_saved_receipt_checks_one_cell_with_no_download_or_model_after_restart(self):
        self.check_saved_receipt()

    @skipUnless(sys.platform == "linux" and os.environ.get("DISPLAY"), "private native X11 required")
    def test_stock_native_xlsx_submission_recovers_cited_cell_from_original_chat(self):
        self.check_saved_receipt(use_native=True)

    def submit_via_stock_app(self, database, source, title):
        from evidence.desktop import test_ordinary_memory_native as native

        fixture = native.OrdinaryMemoryNative()
        step, owner, key = 0, None, None

        def drive(app):
            nonlocal step, owner, key
            if not app.snapshot or app.active:
                return False
            self.assertFalse(app.snapshot["model_enabled"])
            if step == 0:
                with patch("tkinter.simpledialog.askstring", return_value=title):
                    app.new_button.invoke()
            elif step == 1:
                owner = app.chat_id
                self.assertTrue(app.attach_button.winfo_viewable())
                with patch("tkinter.filedialog.askopenfilenames", return_value=(str(source),)) as picker:
                    app.attach_button.invoke()
                    self.assertIn("*.xlsx", str(picker.call_args.kwargs["filetypes"]))
            elif step == 2:
                self.assertEqual(app.attachment_list.size(), 1)
                app.compose.insert("1.0", QUERY)
                app.send_button.invoke()
            else:
                key, state = app.attachment_links.get(owner, (None, None))
                if state != "complete":
                    if "操作失败" in app.status.get():
                        self.fail("stock native Excel upload failed before receiving its task")
                    return False
                self.assertEqual(app.attachment_list.size(), 0)
                self.assertEqual([row["batch_id"] for row in app.api.tasks()], [key])
                return True
            step += 1
            return False

        with patch("server.ask_model", side_effect=AssertionError("model is forbidden")) as provider, \
                patch("assistant_api.AssistantAPI._model_response",
                      side_effect=AssertionError("chat model is forbidden")) as chat:
            fixture.run_app(database, drive)
            provider.assert_not_called()
            chat.assert_not_called()
        return key

    def check_saved_receipt(self, *, use_native=False):
        title, filename = "单元格核对合成会话", "项目清单.xlsx"
        raw = ordinary_sheet()
        pw = self.enterContext(sync_playwright())
        with TemporaryDirectory() as folder:
            source = Path(folder) / filename
            database = source.with_name("local.sqlite")
            source.write_bytes(raw)
            if use_native:
                key = self.submit_via_stock_app(database, source, title)
            browser = pw.chromium.launch(
                executable_path=os.environ["CHROME"], args=["--no-sandbox", "--no-proxy-server",
                    "--disable-background-networking", "--disable-component-update",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            self.addCleanup(browser.close)
            pids = []
            for fresh in (True, False):
                with service(database, "") as (port, pid):
                    pids.append(pid)
                    api, origin = AssistantAPI(port), f"http://127.0.0.1:{port}"
                    self.assertIs(api.request(BASE)["model_enabled"], False)
                    if fresh and not use_native:
                        owner = api.request(BASE + "/threads", {"title": title})["id"]
                        batch = ChatAttachmentBatch(owner, QUERY, uuid4().hex, read_chat_attachments([source], ()))
                        key, _ = submit_chat_attachments(api, batch, [])
                        deadline = monotonic() + 7
                        while (row := api.task(key))["state"] not in {"complete", "failed"} and monotonic() < deadline:
                            sleep(.02)
                        self.assertEqual(row["state"], "complete")
                    self.assertEqual([row["batch_id"] for row in api.tasks()], [key])
                    endpoint = f"/api/tasks/{key}/sources/0/cell"
                    context = browser.new_context(accept_downloads=True,
                                                  viewport={"width": 320 if not fresh else 1280, "height": 780})
                    unexpected, errors, calls, downloads = [], [], [], []
                    strip_proof = wrong_coordinate = hold_cell = False
                    held = []

                    def checked(route):
                        request = route.request
                        if not request.url.startswith(origin + "/"):
                            unexpected.append(request.url)
                            return route.abort()
                        if strip_proof and request.url == origin + "/api/tasks":
                            response = route.fetch()
                            data = response.json()
                            for row in data["tasks"]:
                                if row.get("result"):
                                    row["result"].pop("xlsx_citations", None)
                            return route.fulfill(response=response, json=data)
                        if request.method == "POST":
                            calls.append((request.url.removeprefix(origin), request.post_data_json))
                            if hold_cell and request.url == origin + endpoint:
                                held.append((route, route.fetch()))
                                return
                            if wrong_coordinate and request.url == origin + endpoint:
                                response = route.fetch()
                                data = response.json()
                                data["cell"] = "A5"
                                return route.fulfill(response=response, json=data)
                        return route.continue_()

                    def watch(tab):
                        tab.on("pageerror", lambda error: errors.append(str(error)))
                        tab.on("download", lambda item: downloads.append(item))
                    context.route("**/*", checked)
                    context.on("page", watch)
                    with ExitStack() as tabs:
                        tabs.callback(context.close)
                        chat = context.new_page()
                        chat.goto(origin + "/assistant")
                        chat.locator("#threads").get_by_role("button", name=title, exact=True).click()
                        card = chat.locator(f'#linkedTaskList [data-inline-batch="{key}"]')
                        link = card.get_by_role("link", name="原件与导出（新标签页）", exact=True)
                        page = tabs.enter_context(open_notice_task(chat, link, origin + "/#task=" + key))
                        expect(page.locator("#state")).to_have_text("已完成")
                        expect(page.locator("#result")).to_contain_text("项目!A3")
                        picker = page.get_by_role("combobox", name="结果中的单元格")
                        check = page.get_by_role("button", name="核对原单元格", exact=True)
                        expect(picker.locator("option")).to_have_text(["项目!A3", "项目!B3", "项目!A4", "项目!B4"])
                        picker.select_option("A4")
                        expect(page.locator("#sourcePreview")).to_be_hidden()
                        self.assertEqual(calls, [])
                        check.press("Enter")
                        value = page.get_by_label("单元格原值")
                        expect(value).to_have_text("T02")
                        expect(value).to_be_focused()
                        expect(page.locator("#sourceStatus")).to_contain_text("仅显示 项目!A4 的常量原值")
                        self.assertEqual(calls, [(endpoint, {"cell": "A4"})])
                        self.assertEqual(downloads, [])
                        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                        page.locator("#sourceClose").click()
                        expect(check).to_be_focused()

                        # Changing the selection retires an already displayed
                        # single-cell value without fetching another one.
                        check.press("Enter")
                        expect(value).to_have_text("T02")
                        picker.focus()
                        picker.select_option("B3")
                        expect(picker).to_be_focused()
                        expect(check).to_have_attribute("aria-expanded", "false")
                        expect(page.locator("#sourcePreview")).to_be_hidden()
                        expect(page.locator("#sourceStatus")).to_be_empty()
                        expect(page.locator("#sourceBody")).to_be_empty()
                        self.assertEqual(calls, [(endpoint, {"cell": "A4"})] * 2)

                        # A delayed answer for the old address also stays gone
                        # after changing back. The local read really completes;
                        # the test pauses its body after the server replied.
                        page.evaluate('''path => {
                          const original = window.fetch.bind(window);
                          let ready;
                          window.cellReceived = new Promise(resolve => { ready = resolve; });
                          window.fetch = async (input, options) => {
                            const response = await original(input, options);
                            if (input === path && options?.method === 'POST') {
                              window.fetch = original;
                              const data = await response.json();
                              return {ok: response.ok, json: () => new Promise(resolve => {
                                window.finishCell = () => resolve(data);
                                ready(response.status);
                              })};
                            }
                            return response;
                          };
                        }''', endpoint)
                        check.press("Enter")
                        self.assertEqual(page.evaluate("() => Promise.race([window.cellReceived, "
                                                       "new Promise(r => setTimeout(() => r(null), 5000))])"), 200)
                        picker.focus()
                        picker.select_option("A4")
                        picker.select_option("B3")
                        page.evaluate("() => window.finishCell()")
                        expect(picker).to_be_focused()
                        expect(check).to_have_attribute("aria-expanded", "false")
                        expect(page.locator("#sourcePreview")).to_be_hidden()
                        expect(page.locator("#sourceStatus")).to_be_empty()
                        expect(page.locator("#sourceBody")).to_be_empty()
                        self.assertEqual(calls, [(endpoint, {"cell": "A4"})] * 2 + [(endpoint, {"cell": "B3"})])

                        # An all-cells receipt does not depend on the selection.
                        all_check = page.get_by_role("button", name="核对全部 4 个引用", exact=True)
                        all_check.press("Enter")
                        table = page.locator("#xlsxVerifiedCells")
                        expect(table).to_be_visible()
                        expect(page.locator("#xlsxVerifiedRows td")).to_have_text(["T01", "通过", "T02", "通过"])
                        picker.focus()
                        picker.select_option("A3")
                        expect(table).to_be_visible()
                        expect(picker).to_be_focused()
                        self.assertEqual(calls[3:], [(endpoint + "s", {})])
                        page.locator("#sourceClose").press("Enter")
                        expect(all_check).to_be_focused()

                        # Return real verified responses only after the user
                        # moves focus while each request is pending.
                        hold_cell = True
                        count_before_delay = len(calls)
                        for return_to_trigger, address in ((False, "B4"), (True, "B3")):
                            picker.select_option(address)
                            check.press("Enter")
                            expect(page.locator("#sourceStatus")).to_have_text("正在核对原单元格…")
                            # The multi-cell check lies between the single-cell
                            # action and the original-source summary in both directions.
                            check_all = page.get_by_role("button", name="核对全部 4 个引用", exact=True)
                            page.keyboard.press("Tab")
                            expect(check_all).to_be_focused()
                            page.keyboard.press("Tab")
                            heading = page.locator("#sourceHeading")
                            expect(heading).to_be_focused()
                            if return_to_trigger:
                                page.keyboard.press("Shift+Tab")
                                expect(check_all).to_be_focused()
                                page.keyboard.press("Shift+Tab")
                                expect(check).to_be_focused()
                            (request, response), = held
                            held.clear()
                            self.assertTrue(response.ok)
                            request.fulfill(response=response)
                            expect(value).to_have_text("通过")
                            expect(value if return_to_trigger else heading).to_be_focused(timeout=800)
                            self.assertEqual(calls[-1], (endpoint, {"cell": address}))
                            page.locator("#sourceClose").click()
                        self.assertEqual(len(calls), count_before_delay + 2)
                        hold_cell = False

                        wrong_coordinate = True
                        picker.select_option("B3")
                        check.press("Enter")
                        expect(page.locator("#sourceStatus")).to_have_text("无法核对该原单元格，未显示原值。")
                        expect(page.locator("#sourceBody")).to_be_hidden()
                        self.assertEqual(calls[-1], (endpoint, {"cell": "B3"}))
                        self.assertEqual(downloads, [])

                        strip_proof = True
                        page.reload()
                        expect(page.locator("#result")).to_contain_text("项目!A3")
                        expect(check).to_be_hidden()
                        page.locator("#hashes summary").click()
                        original = page.get_by_role("button", name="下载原始表格：" + filename, exact=True)
                        with page.expect_download() as event:
                            original.click()
                        self.assertEqual(sha256(Path(event.value.path()).read_bytes()).hexdigest(),
                                         sha256(raw).hexdigest())
                        expect(page.locator("#sourceStatus")).to_contain_text("未打开表格")
                        expect(page.locator("#sourceBody")).to_be_hidden()
                        self.assertEqual(calls[-1], (endpoint.replace("/cell", "/download"), {}))
                        self.assertEqual((unexpected, errors, len(downloads)), ([], [], 1))
            self.assertNotEqual(*pids)
