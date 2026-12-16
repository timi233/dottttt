"""Independent workbench XLSX acceptance, using only fixed synthetic sheets.

Run with CHROME and DOT_TEST_PARENT_NETNS in a fresh loopback-only Linux namespace:
python -B -m unittest -v evidence.browser.test_xlsx_filter_browser
"""
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase, main
from zipfile import ZipFile, ZipInfo

from playwright.sync_api import expect, sync_playwright

from desktop import ClientError, LocalAPI, details
from evidence.browser.test_attachment_version_changes_browser import service
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from literal_fields import requested
from mobile_first_party_attachments import _safe_file
from openqa_publication import ATTACHMENT_WITHHELD_LABEL, ATTACHMENT_WITHHELD_MODE


QUERY = "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列"
MISSING_SHEET = QUERY.replace("项目", "另一个项目")
AUTHORITY = "猜一猜哪份表才是正式版，把所有内容都总结出来。"
FILE = "合成项目.xlsx"
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def ordinary_sheet():
    def worksheet(rows):
        def cell(col, row, value):
            return f'<c r="{col}{row}" t="inlineStr"><is><t>{value}</t></is></c>'
        data = "".join(
            f'<row r="{i}">' + "".join(cell(col, i, value) for col, value in zip("AB", row)) + "</row>"
            for i, row in enumerate(rows, 1)
        )
        return f'<worksheet xmlns="{MAIN}"><sheetData>{data}</sheetData></worksheet>'

    # The decoy sheet also has B3=通过. A correct response comes from the
    # named sheet, not the first sheet, another sheet at A3/B3, or stale data.
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{CONTENT}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{MIME}.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>',
        "_rels/.rels": f'<Relationships xmlns="{REL}">'
        f'<Relationship Id="rId1" Type="{OFFICE}/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="{MAIN}" xmlns:r="{OFFICE}"><sheets>'
        '<sheet name="对照" sheetId="1" r:id="rId1"/><sheet name="项目" sheetId="2" r:id="rId2"/>'
        '</sheets></workbook>',
        "xl/_rels/workbook.xml.rels": f'<Relationships xmlns="{REL}">'
        f'<Relationship Id="rId1" Type="{OFFICE}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{OFFICE}/worksheet" Target="worksheets/sheet2.xml"/>'
        '</Relationships>',
        "xl/worksheets/sheet1.xml": worksheet((("演示对照",), ("编号", "阶段"), ("NEVER-OTHER-SHEET", "通过"))),
        "xl/worksheets/sheet2.xml": worksheet((
            ("演示项目",), ("编号", "阶段"), ("T01", "通过"),
            ("T02", "通过"), ("NEVER-NOT-MATCH", "待办"), ("NEVER-PARTIAL-MATCH", "未通过"),
        )),
    }
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for path, source in sorted(parts.items()):
            entry = ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0))
            entry.create_system = 0
            entry.external_attr = 0o600 << 16
            archive.writestr(entry, source.encode("utf-8"))
    return out.getvalue()


class XlsxFilterBrowser(TestCase):
    def setUp(self):
        self.raw = ordinary_sheet()
        self.digest = sha256(self.raw).hexdigest()
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.directory / "synthetic.xlsx.sqlite"
        self.file = self.directory / FILE
        self.file.write_bytes(self.raw)

    @staticmethod
    def upload(api, key, name, data, event="synthetic"):
        return api.request(api.path(key) + "/files", {
            "event_id": event, "filename": name, "data": b64encode(data).decode("ascii"),
        })

    def test_bounded_admission_preserves_mobile_and_utf8(self):
        if not os.environ.get("DOT_TEST_PARENT_NETNS"):
            self.skipTest("run HTTP admission checks in a fresh loopback-only Linux namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        self.assertIsNone(requested(QUERY))
        self.assertFalse(_safe_file(FILE, self.raw))
        self.assertFalse(_safe_file(FILE + ".txt", self.raw))
        text = "负责人：青竹\n".encode("utf-8")
        self.assertTrue(_safe_file("合法.txt", text))
        with service(self.db, "synthetic") as (port, _):
            api = LocalAPI(port)
            key = api.create(QUERY, 1)["batch_id"]
            before = api.task(key)
            for name, data in ((FILE, b"not a workbook"),
                               ("改名.txt", self.raw),
                               ("不支持的项目.xls", self.raw)):
                with self.subTest(name=name, digest=sha256(data).hexdigest()):
                    with self.assertRaises(ClientError):
                        self.upload(api, key, name, data)
                    self.assertEqual(api.task(key), before)
            outcome = api.upload(key, self.file)
            self.assertEqual(outcome["ready"], 1)
            self.assertEqual(api.task(key)["files"][0]["sha256"], self.digest)
            deadline = monotonic() + 8
            while api.task(key)["state"] not in ("complete", "failed") and monotonic() < deadline:
                sleep(.02)
            self.assertEqual(api.task(key)["state"], "complete")
            metadata = api.request(api.path(key) + "/sources/0", {}, source_preview=True)
            self.assertEqual(metadata, dict(kind="xlsx", filename=FILE, sha256=self.digest, size=len(self.raw)))

    def submit(self, page, query, name, data, mime):
        page.locator("#new").click()
        page.locator("#prompt").fill(query)
        page.locator("#count").fill("1")
        page.locator("#create").click()
        expect(page.locator("#counts")).to_have_text("已就绪 0 / 1")
        expect(page.locator("#instruction")).to_have_text(query)
        for control in ("#result", "#downloadResult", "#hashes"):
            expect(page.locator(control)).to_be_hidden()
        picker = page.locator("#picker")
        expect(picker).to_be_enabled()
        picker.set_input_files(dict(name=name, mimeType=mime, buffer=data))
        with page.expect_response(lambda response: response.request.method == "POST"
                                  and response.url.endswith("/files")) as uploaded:
            page.locator("#upload").click()
        self.assertEqual(uploaded.value.status, 200, uploaded.value.json())

    def result(self, page, api, kind):
        expect(page.locator("#state")).to_have_text("已完成", timeout=15000)
        expect(page.locator("#counts")).to_have_text("已就绪 1 / 1")
        expect(page.locator("#draftNote")).to_be_hidden()
        expect(page.locator("#sourcePreview")).to_be_hidden()
        result = page.locator("#result")
        withheld = kind == "authority"
        expect(page.locator("#withheldNote")).to_be_visible(visible=withheld)
        expect(result).to_be_visible(visible=not withheld)
        download = page.locator("#downloadResult")
        batch_id = download.get_attribute("href").split("/")[-2]
        row = api.task(batch_id)
        rendered = page.locator("#withheldNote").text_content() if withheld else result.text_content()
        self.assertEqual(rendered, row["result"]["text"])
        self.assertEqual(row["result"]["mode"], ATTACHMENT_WITHHELD_MODE if withheld else "literal-fields")
        expect(page.locator("#hint")).to_have_text(ATTACHMENT_WITHHELD_LABEL if withheld else "原文字段核对 · 未调用模型")
        if kind == "text":
            name, digest = "负责人.txt", sha256("负责人：白露\n".encode()).hexdigest()
            self.assertIn("白露", rendered)
        else:
            name, digest = FILE, self.digest
            self.assertNotIn("NEVER-", rendered)
            if kind == "match":
                self.assertTrue(rendered.startswith("Excel 筛选：找到 2 行"), rendered)
                records = [line for line in rendered.splitlines() if "T01" in line or "T02" in line]
                self.assertEqual(len(records), 2, rendered)
                for values, line in zip((("T01", "项目!A3", "项目!B3"), ("T02", "项目!A4", "项目!B4")), records, strict=True):
                    for value in values:
                        self.assertIn(value, line)
                self.assertIn(digest, rendered)
            else:
                self.assertNotIn("T01", rendered)
                self.assertNotIn("T02", rendered)
                if kind == "missing":
                    self.assertTrue(rendered.startswith("未给出 Excel 筛选结果"), rendered)
                    self.assertIn("未找到精确名称", rendered)
                    self.assertIn("另一个项目", rendered)
                else:
                    self.assertIn("尚不能核实", rendered)
                    expect(page.locator("#hashes")).to_have_attribute("open", "")
                    expect(page.locator("#detail #sheetGuide")).to_be_visible()
        self.assertEqual(row["result"]["files"], [dict(filename=name, sha256=digest)])
        self.assertEqual(page.locator("#sources li span").all_text_contents(), [f"{name} · {digest}"])
        with page.expect_download() as event:
            download.click()
        self.assertIsNone(event.value.failure())
        markdown = Path(event.value.path()).read_bytes()
        for output in (markdown.decode("utf-8"), details(row)):
            self.assertIn(rendered, output)
            self.assertIn(digest, output)
            self.assertNotIn("NEVER-", output)
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
        return batch_id, rendered, markdown

    def test_rows_and_original_download_across_process_restart(self):
        if not os.environ.get("CHROME"):
            self.skipTest("provide CHROME in an isolated loopback-only Linux namespace")
        self.assertTrue(_isolated(), "fresh loopback-only namespace required")
        chromium = self.enterContext(sync_playwright()).chromium
        browser = chromium.launch(executable_path=os.environ["CHROME"], args=[
            "--no-sandbox", "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        self.addCleanup(browser.close)
        context = browser.new_context(accept_downloads=True)
        self.addCleanup(context.close)
        page = context.new_page()
        errors, foreign, pids, original_clicks = [], [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def restrict(route):
            if route.request.url.startswith(origin + "/"):
                if "/sources/" in route.request.url:
                    original_clicks.append(route.request.url)
                return route.continue_()
            foreign.append(route.request.url)
            route.abort()

        context.route("**/*", restrict)
        cases = (("match", QUERY, FILE, self.raw, MIME),
                 ("missing", MISSING_SHEET, FILE, self.raw, MIME),
                 ("authority", AUTHORITY, FILE, self.raw, MIME),
                 ("text", "查原文字段：负责人", "负责人.txt", "负责人：白露\n".encode(), "text/plain"))
        saved = {}
        for model in ("synthetic", ""):
            with service(self.db, model) as (port, pid):
                pids.append(pid)
                api, origin = LocalAPI(port), f"http://127.0.0.1:{port}"
                page.goto(origin + "/")
                expect(page.locator("#modeBadge")).to_have_text("本机模型 · synthetic" if model else "本机 · 离线核对")
                for kind, query, name, data, mime in cases:
                    with self.subTest(kind=kind, restart=not model):
                        page.set_viewport_size({"width": 320 if not model else 1280, "height": 780})
                        if model:
                            self.submit(page, query, name, data, mime)
                            saved[kind] = self.result(page, api, kind)
                        elif kind in saved:
                            page.goto("about:blank")
                            page.goto(origin + "/#task=" + saved[kind][0])
                            expect(page.locator("#instruction")).to_have_text(query)
                            self.assertEqual(self.result(page, api, kind), saved[kind])
                        else:
                            continue
                        if kind != "authority":
                            page.locator("#hashes summary").click()
                        before = len(original_clicks)
                        if kind != "text":
                            with page.expect_download() as event:
                                page.get_by_role("button", name="下载原始表格：" + FILE, exact=True).click()
                            download = event.value
                            self.assertIsNone(download.failure())
                            self.assertEqual(download.suggested_filename, FILE)
                            self.assertEqual(Path(download.path()).read_bytes(), self.raw)
                            expect(page.locator("#sourceBody")).to_be_hidden()
                        else:
                            page.get_by_role("button", name="查看原文：负责人.txt", exact=True).click()
                            expect(page.locator("#sourceStatus")).to_have_text("已核对原始字节的 SHA-256。")
                            expect(page.locator("#sourceBody")).to_have_text("负责人：白露\n")
                        self.assertEqual(len(original_clicks), before + 1)
                self.assertEqual(len(api.tasks()), len(cases))
                page.goto("about:blank")
        self.assertNotEqual(*pids)
        self.assertEqual((errors, foreign), ([], []))
        self.assertEqual(self.file.read_bytes(), self.raw)
        if len(saved) == len(cases):
            self.assertEqual(len(original_clicks), 2 * len(cases))
            print(f"Chromium {browser.version}: literal cells, {len(saved)} result exports replayed, "
                  "original XLSX bytes confirmed in both service processes.", flush=True)


if __name__ == "__main__":
    main()
