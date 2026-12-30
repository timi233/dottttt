"""Closing the ordinary workbench should not turn one batch's export into its sibling's."""
from contextlib import ExitStack, contextmanager
from ctypes import CDLL, c_char_p, c_void_p
from hashlib import sha256
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_workbench_export_receipt_webkit import downloads
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from server import Handler, serve
from test_docx_evidence import item
from test_task_alerts import running_httpd
from test_word_check_reuse import wait_complete


@contextmanager
def observe_browser():
    calls = []
    def observe(original):
        def handle(h):
            if "WebKit" in h.headers.get("User-Agent", ""):
                calls.append((h.command, h.path))
            return original(h)
        return handle
    with patch.object(Handler, "do_GET", observe(Handler.do_GET)), patch.object(
            Handler, "do_POST", observe(Handler.do_POST)):
        yield calls


class ReopenBatch(TestCase):
    def test_same_title_batches_reopen_last_chosen_and_export_only_that_manifest(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        cert, db = folder/"leaf.pem", folder/"synthetic.sqlite"
        subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=Synthetic workbench", "-keyout", str(folder/"key"), "-out", str(cert)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        provider = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no model")))
        address = bind(CDLL("libwebkit2gtk-4.1.so.0"), "webkit_web_view_get_uri", c_char_p, c_void_p)
        keys, exports = [], []
        with running_httpd(db) as first, ExitStack() as view:
            port = first.server_port
            api = LocalAPI(port)
            for marker in ("渡口-A29", "绒花-B70"):
                key = api.create("查原文字段：交接号", 2)["batch_id"]
                keys.append(key)
                for n,name in enumerate(("移交单.txt", "复核单.txt"), 1):
                    data = ("交接号："+marker+"\n登记："+str(n)).encode()
                    api.request(api.path(key)+"/files", item(name, data, n))
                self.assertEqual(wait_complete(api,key)["state"], "complete")
                raw = first.workbench.export_result(key)
                for n,name in enumerate(("移交单.txt", "复核单.txt"), 1):
                    text = "交接号："+marker+"\n登记："+str(n)
                    self.assertIn(marker.encode(), raw)
                    self.assertIn((name+"\t"+str(len(text.encode()))+"\t"+sha256(text.encode()).hexdigest()).encode(), raw)
                exports.append(raw)
            self.assertNotEqual(*exports)
            b = Browser(view, cert)
            with observe_browser() as initial:
                b.navigate(f"http://127.0.0.1:{port}/#task={keys[0]}")
                b.expect(f"selected==='{keys[0]}'&&!el('downloadResult').hidden", "first batch not opened")
                b.act(f"""document.querySelector('#list [data-task-id="{keys[1]}"] button').click()""")
                b.expect(f"selected==='{keys[1]}'&&el('result').innerText.includes('绒花-B70')",
                         "second batch was not visibly selected")
                saved = address(b.view).decode()
            self.assertTrue(all(m=="GET" and (p in ("/","/api/tasks","/api/config","/favicon.ico")) for m,p in initial), initial)
        # An actual new service and new ephemeral browser, not a JS repaint.
        with patch("test_task_alerts.serve", lambda db, _port, **opts: serve(db,port,**opts)), \
                running_httpd(db) as second, ExitStack() as view, observe_browser() as recovery:
            self.assertEqual(second.server_port, port)
            api = LocalAPI(port)
            b = Browser(view, cert)
            b.navigate(saved)
            b.expect("!document.getElementById('downloadResult')?.hidden&&typeof exportTask==='string'",
                     "no completed batch after cold reopen")
            dest = folder/"实际导出.md"
            with downloads(b.view, dest) as events:
                b.act("el('downloadResult').click()")
                end = monotonic()+5
                while monotonic()<end and (not dest.is_file() or not dest.read_bytes()):
                    b.spin(.04)
                self.assertEqual(events, [True])
                actual = dest.read_bytes()
            self.assertFalse(actual == exports[0], "reopening the address exported the previously linked sibling A")
            self.assertEqual(actual, exports[1], "did not receive exact second-batch result and original manifest")
            self.assertEqual([p for _,p in recovery if p.endswith("/result.md")],[api.path(keys[1])+"/result.md"])
            self.assertTrue(all(m=="GET" and p in ("/","/api/tasks","/api/config","/favicon.ico",api.path(keys[1])+"/result.md")
                                for m,p in recovery), recovery)
            b.act("el('new').click()")
            b.expect("selected===null&&location.hash===''&&!el('compose').hidden", "new task kept stale receipt address")
            self.assertCountEqual([t["batch_id"] for t in api.tasks()], keys)
            # A newly created collecting batch has a verified address of its own.
            b.act("el('prompt').value='下一次交接';el('count').value='2';el('create').click()")
            b.expect("selected&&location.hash==='#task='+selected&&!el('detail').hidden"
                     "&&el('downloadResult').hidden", "verified creation did not replace the blank address")
            new_key = address(b.view).decode().split("#task=")[1]
            self.assertNotIn(new_key, keys)
            self.assertEqual((api.task(new_key)["state"], api.task(new_key)["ready"]), ("collecting", 0))
            self.assertEqual([p for m,p in recovery if m=="POST"], ["/api/tasks"])
        provider.assert_not_called()


if __name__=="__main__":
    private_display()
    main(verbosity=2)
