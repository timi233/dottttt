"""Run the actual local operator and HTTPS entry through a sealed test console.

CHROME=/path/to/chromium PYTHONPATH=. python3 -B evidence/mobile/test_mobile_first_party_host_cli_tls.py

Only the owner console, test-only certificate and local model response are
synthetic. Browser/pairing/bootstrap/page/SEND/local-store/CLI paths are real.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
from queue import Queue
import re
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from playwright.sync_api import expect, sync_playwright

from assistant_store import AssistantStore
from inbox import Inbox
from mobile_first_party_host_cli import main
from mobile_first_party_send_bootstrap import BOOTSTRAP_HEADER, BOOTSTRAP_ROUTE
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider


ROOT = Path(__file__).resolve().parents[2]
DENIED = {"status": "denied"}
PROMPT = "这条合成消息通过独立本机工作目录送给电脑。"


class Console:
    def __init__(self):
        self.events = Queue()
        self.answers = Queue()
        self.output = []

    def write(self, text):
        self.output.append(text)
        self.events.put(("write", text, False))

    def read(self, text, *, private=False):
        self.events.put(("read", text, private))
        return self.answers.get(timeout=10)

    def wait(self, kind, phrase, *, private=None):
        until = monotonic() + 6
        while True:
            event, text, hidden = self.events.get(timeout=max(.001, until - monotonic()))
            if event == kind and phrase in text:
                if private is not None and hidden != private:
                    raise AssertionError("unexpected console echo policy")
                return text

    def enter(self, value, prompt="本机控制", *, private=False):
        self.wait("read", prompt, private=private)
        self.answers.put(value)


class FirstPartyOperatorCLI(unittest.TestCase):
    def setUp(self):
        self.assertTrue(OPENSSL, "OpenSSL is required for this disposable certificate")
        root = Path(self.enterContext(TemporaryDirectory(prefix="dot-private-operator-"))).resolve()
        self.workspace = root / "workspace"
        self.workspace.mkdir(mode=0o700)
        self.db = self.workspace / "dottttt.sqlite3"
        self.cert, self.key, self.pin = _make_tls_assets(root)
        with closing(AssistantStore(self.db)) as assistant:
            self.shared = assistant.new_thread("配对测试")["id"]
            self.other = assistant.new_thread("不共享的另一合成会话")["id"]
            assistant.append(self.other, "user", "其他会话的合成数据")
        self.args = ["--workspace", str(self.workspace)]

    def arguments(self, port, *, thread=None, confirm=None):
        thread = self.shared if thread is None else thread
        confirm = thread if confirm is None else confirm
        return self.args + ["--enable-loopback", "--thread-id", thread, "--confirm-thread", confirm,
                            "--cert-file", str(self.cert), "--key-file", str(self.key),
                            "--model-port", str(port), "--model-name", "synthetic"]

    @staticmethod
    def post(page, route, data, headers=None):
        return page.evaluate("""async([route,data,headers])=>{
            const response=await fetch(route,{method:'POST',mode:'same-origin',credentials:'same-origin',
                         headers:{'Content-Type':'application/json',...headers},body:JSON.stringify(data)});
            return [response.status,await response.json()];
        }""", [route, data, headers or {}])

    def test_fail_closed_preflight_no_implicit_init_or_task_processing(self):
        start = tuple(sorted(p.name for p in self.workspace.iterdir()))
        console = Console()
        self.assertEqual(main(self.args, console=console), 2)
        self.assertIn("默认不开启监听", console.output[-1])
        self.assertEqual(main(self.arguments(12345, confirm=self.other), console=Console()), 2)
        self.assertEqual(main(self.arguments(12345, thread="a"*32), console=Console()), 2)
        self.assertEqual(main(self.args + ["--database", "missing.sqlite3", "--list-threads"], console=Console()), 2)
        self.assertEqual(tuple(sorted(p.name for p in self.workspace.iterdir())), start)

        console = Console()
        self.assertEqual(main(self.args + ["--list-threads"], console=console), 0)
        self.assertTrue(any(line.startswith(self.shared + " ") for line in console.output))
        self.assertEqual(tuple(sorted(p.name for p in self.workspace.iterdir())), start)
        # An ordinary desktop owner is respected; do not write a second
        # service state or start up over its lock.
        lock = str(self.db) + ".service-lock"
        with closing(sqlite3.connect(lock, timeout=0)) as desktop:
            desktop.execute("BEGIN IMMEDIATE")
            console = Console()
            self.assertEqual(main(self.arguments(12345), console=console), 2)
            self.assertFalse(any("https://127.0.0.1:" in line for line in console.output))
            self.assertTrue(desktop.in_transaction)
        self.assertFalse(any(p.name.startswith(".dot-mobile-") for p in self.workspace.iterdir()))

        # Offer a real legacy attachment row: never start the Workbench or
        # discard/change the row to make the preflight pass.
        scope = ("web", "local", "workspace", "synthetic", "owner")
        with closing(Inbox(self.db)) as inbox:
            batch = inbox.begin(scope, "留给以前服务的一份合成任务", expected=1)
            console = Console()
            self.assertEqual(main(self.arguments(12345), console=console), 2)
            self.assertIn("含附件任务", console.output[-1])
            self.assertEqual(inbox.status(scope, batch)["state"], "collecting")
        self.assertFalse(any(p.name.startswith(".dot-mobile-") for p in self.workspace.iterdir()))

    def test_module_refuses_redirected_operator_controls(self):
        p = subprocess.run([sys.executable, "-B", "-m", "mobile_first_party_host_cli", *self.arguments(12345)],
                           cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, "")
        self.assertIn("需要本机交互终端", p.stderr)
        self.assertFalse(any(p.name.startswith(".dot-mobile-") for p in self.workspace.iterdir()))

    def test_actual_operator_pair_confirm_grant_send_and_revoke(self):
        chrome = os.environ.get("CHROME")
        self.assertTrue(chrome and Path(chrome).is_file(), "CHROME must name verified Chromium")
        playwright = self.enterContext(sync_playwright())
        browser = self.enterContext(closing(playwright.chromium.launch(executable_path=chrome, args=[
            "--disable-background-networking", "--disable-quic",
            f"--ignore-certificate-errors-spki-list={self.pin}"
        ])))
        context = self.enterContext(closing(browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, service_workers="block")))
        console = Console()
        with _synthetic_provider(lambda _: 200) as (port, captured), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(main, self.arguments(port), console=console)
            try:
                entry = console.wait("write", "本机私有入口：").split("：", 1)[1]
                self.assertIsNotNone(re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}/mobile/chat/", entry))
                page = context.new_page()
                page.goto(entry, wait_until="domcontentloaded")
                expect(page.get_by_text("未获得续聊权限", exact=True)).to_be_visible()

                console.enter("invite")
                console.enter("创建邀请", "创建短时邀请码")
                invite = console.wait("write", "临时邀请码").rsplit("：", 1)[1]
                claim_status, claim = self.post(page, CLAIM_ROUTE, {"invite": invite})
                self.assertEqual(claim_status, 200)
                self.assertEqual(self.post(page, REDEEM_ROUTE, {"claim": claim["claim"]}), [403, DENIED])
                console.enter("approve")
                self.assertTrue(console.wait("write", "电脑核对码：").endswith(claim["code"]))
                wrong_code = "000000" if claim["code"] != "000000" else "000001"
                console.enter(wrong_code, "输入设备上的六位核对码", private=True)
                console.wait("write", "没有批准")
                self.assertEqual(self.post(page, REDEEM_ROUTE, {"claim": claim["claim"]}), [403, DENIED])
                console.enter("approve")
                console.enter(claim["code"], "输入设备上的六位核对码", private=True)
                console.wait("write", "续聊权限还没开启")
                self.assertEqual(self.post(page, REDEEM_ROUTE, {"claim": claim["claim"]}),
                                 [200, {"state": "paired"}])

                console.enter("allow")
                console.enter("1", "选设备序号")
                console.enter("", "输入「允许续聊」确认")
                console.wait("write", "未变更设备权限")
                self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}), [403, DENIED])
                console.enter("allow")
                console.enter("1", "选设备序号")
                console.enter("允许续聊", "输入「允许续聊」确认")
                console.wait("write", "已允许这台设备继续当前会话")
                page.get_by_role("button", name="检查连接", exact=True).tap()
                question = page.get_by_role("textbox", name="想接着说点什么？")
                expect(question).to_be_enabled()
                question.fill(PROMPT)
                page.get_by_role("button", name="发送", exact=True).tap()
                expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                self.assertEqual(len(captured()), 1)
                self.assertEqual(captured()[0][1]["messages"][-1]["content"], PROMPT)

                console.enter("revoke")
                console.enter("1", "选设备序号")
                console.enter("撤回续聊", "输入「撤回续聊」确认")
                console.wait("write", "已撤回这台设备的续聊权限")
                self.assertEqual(self.post(page, BOOTSTRAP_ROUTE, {}, {BOOTSTRAP_HEADER: "v1"}), [403, DENIED])
                # The native owner revoked a still-fresh browser proof.
                # A fresh draft must not be invited until scope verification.
                origin = entry.removesuffix("/mobile/chat/")
                continuation_requests = []
                page.on("request", lambda request: continuation_requests.append(request.url)
                        if request.method == "POST" else None)
                with page.expect_request(origin + BOOTSTRAP_ROUTE) as checked:
                    page.get_by_role("button", name="继续提问").tap()
                self.assertEqual(checked.value.post_data_json, {})
                expect(page.get_by_text("续聊权限或回复未能确认", exact=True)).to_be_visible()
                expect(question).to_be_disabled()
                expect(question).to_have_value("")
                expect(page.get_by_role("button", name="发送", exact=True)).to_be_disabled()
                expect(page.locator("[data-el=reply]")).to_have_text("")
                self.assertEqual(continuation_requests, [origin + BOOTSTRAP_ROUTE])
                self.assertEqual(len(captured()), 1)

                console.enter("quit")
                self.assertEqual(future.result(timeout=7), 0)
                console.wait("write", "本机入口已关闭，本次配对和邀请已撤销")
            finally:
                if not future.done():
                    # Unblock the only trusted test UI read on assertion failure.
                    console.answers.put("quit")
        literal_port = int(entry.split(":", 2)[-1].split("/", 1)[0])
        with socket.socket() as probe:
            probe.settimeout(2)
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", literal_port)), 0)
        with closing(AssistantStore(self.db)) as reopened:
            self.assertEqual([row["text"] for row in reopened.history(self.shared)], [PROMPT, _ANSWER])
            self.assertEqual([row["text"] for row in reopened.history(self.other)], ["其他会话的合成数据"])
        # The schema survives for diagnostics, not the issued browser session
        # or consent. No lock file is unlinked out from under another owner.
        session_db, = self.workspace.glob(".dot-mobile-*/sessions.sqlite")
        with closing(sqlite3.connect(session_db)) as local:
            for table in ("mobile_device", "mobile_pair", "mobile_model_send_consent"):
                self.assertEqual(local.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        with closing(sqlite3.connect(str(self.db) + ".service-lock", timeout=0)) as released:
            released.execute("BEGIN IMMEDIATE")


if __name__ == "__main__":
    unittest.main()
