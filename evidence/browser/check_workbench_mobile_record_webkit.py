"""Task selection on a small, single-column workbench; synthetic isolated WebKit only."""
from contextlib import ExitStack
from ctypes import CDLL, c_int, c_void_p
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser, bind
from test_server import live


class MobileRecordNavigation(TestCase):
    def test_explicit_record_opens_visible_detail_only_on_stacked_layout(self):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                            "-nodes", "-days", "1", "-subj", "/CN=Disposable fixture",
                            "-keyout", str(folder / "private.key"), "-out", str(cert)],
                           check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "synthetic.sqlite"))
            api = LocalAPI(port)
            # Distinct old tasks beneath newer history, all awaiting an explicit attachment.
            old = [api.create("合成收集任务 " + str(i), 1)["batch_id"] for i in range(22)]
            originals = api.tasks()
            b = Browser(stack, cert)
            b.navigate(f"http://127.0.0.1:{port}/")
            b.expect("document.querySelectorAll('#list button').length===22", "offline tasks not loaded")
            gtk = CDLL("libgtk-3.so.0")
            win = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
            resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
            for n, width in enumerate((320, 390, 1160)):
                with self.subTest(width=width):
                    resize(win, width, 660)
                    b.expect(f"innerWidth==={width}", "requested viewport not reached")
                    b.act(f"""window.pick=document.querySelector('#list [data-task-id="{old[n]}"] button');
                       pick.focus();pick.scrollIntoView({{block:'center'}});
                       window.onScreen=n=>{{let r=n.getBoundingClientRect();
                        return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth;}};
                       window.heading=document.querySelector('#detail h2');""")
                    b.expect("onScreen(pick)&&document.activeElement===pick", "chosen record not accessible")
                    b.act("""{const r=pick.getBoundingClientRect();
                           document.elementFromPoint(r.left+r.width/2,r.top+r.height/2).click()}""")
                    b.expect(f"selected==='{old[n]}'&&!el('detail').hidden&&"
                             f"el('instruction').textContent==='合成收集任务 {n}'", "wrong task opened")
                    if width < 700:
                        b.act("document.title=JSON.stringify([heading.getBoundingClientRect().top,heading.getBoundingClientRect().bottom,document.activeElement.id])")
                        b.spin(.1)
                        metric = b._title(b.view).decode()
                        b.expect("onScreen(heading)&&document.activeElement===heading",
                                 "record activation did not reveal and focus the detail heading: " + metric)
                        # A normal poll must not steal focus from a user browsing the records.
                        b.act("pick.focus();pick.scrollIntoView({block:'center'});window.y=scrollY")
                        b.spin(2.7)
                        b.expect("document.activeElement===pick&&scrollY===window.y",
                                 "background update moved the reader to detail without activation")
                    else:
                        b.expect("document.activeElement===pick", "desktop record focus changed")
            self.assertEqual(api.tasks(), originals)
            model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
