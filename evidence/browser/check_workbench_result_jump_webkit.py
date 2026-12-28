"""Explicit navigation to a completed result below many long file names."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_void_p
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live
from test_word_check_reuse import wait_complete


class WorkbenchResultJump(TestCase):
    def test_long_file_list_result_is_directly_reachable(self):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "leaf.key"),
                            "-out", str(cert)], check=True, timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "task.sqlite"))
            api = LocalAPI(port)
            key = api.create("每份附件的「负责人」是什么？", 8)["batch_id"]
            for i in range(8):
                path = folder / (f"合成资料{i:02d}" + "非常长的归档资料说明" * 6 + ".txt")
                path.write_text(f"负责人：合成人员 {i:02d}\n", encoding="utf-8")
                api.upload(key, path)
            row = wait_complete(api, key)
            self.assertEqual((row["state"], row["result"]["mode"]), ("complete", "literal-fields"))
            collecting = api.create("尚未添加附件的合成任务", 1)["batch_id"]
            before = api.tasks()
            b = Browser(stack, cert)
            b.navigate(f"http://127.0.0.1:{port}/#task={key}")
            b.expect("document.querySelector('#result').textContent===" + json.dumps(row["result"]["text"]),
                     "completed verified result did not load")
            b.act("""window.heading=Array.from(document.querySelectorAll('#detail h3')).find(h=>h.textContent==='处理结果');
                window.visible=e=>{const r=e.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth};
                window.seen=[];const realFetch=window.fetch;window.fetch=(...a)=>{seen.push([String(a[0]),a[1]?.method||'GET']);return realFetch(...a)};""")
            gtk = CDLL("libgtk-3.so.0")
            window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
            resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
            for width in (320, 390, 1160):
                with self.subTest(width=width):
                    resize(window, width, 660)
                    b.expect(f"innerWidth==={width}", "requested viewport not available")
                    b.act("scrollTo(0,0);document.querySelector('#detailHeading').focus({preventScroll:true});"
                          "document.title=JSON.stringify([heading.getBoundingClientRect().top,innerHeight])")
                    b.spin(.1)
                    metric = b._title(b.view).decode()
                    b.expect("heading.getBoundingClientRect().top>innerHeight", "fixture did not hide result below the files: " + metric)
                    b.expect("document.querySelector('#jumpToResult')&&visible(document.querySelector('#jumpToResult'))",
                             "no visible direct result navigation above long file list: " + metric)
                    b.act("document.querySelector('#jumpToResult').focus()")
                    keypress(b, 0xff0d)
                    b.expect("document.activeElement===heading&&visible(heading)&&"
                             "document.querySelector('#result').getBoundingClientRect().top<innerHeight",
                             "keyboard did not bring completed result into view")
                    b.act("window.readY=scrollY")
                    b.spin(2.7)
                    b.expect("document.activeElement===heading&&scrollY===readY&&"
                             "document.querySelector('#result').textContent===" + json.dumps(row["result"]["text"]),
                             "passive poll moved reader or changed exact verified result")
            b.act(f"document.querySelector('#list [data-task-id=\"{collecting}\"] button').click()")
            b.expect("document.querySelector('#jumpToResult').hidden&&document.querySelector('#result').hidden",
                     "a collecting task incorrectly offers previous result")
            b.expect("seen.every(([path,method])=>method==='GET'&&path==='/api/tasks')",
                     "navigation fetched another source or mutated a task")
            self.assertEqual(api.tasks(), before)
            model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
