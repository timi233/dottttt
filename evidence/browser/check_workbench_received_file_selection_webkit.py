"""Copy a filename from the received attachment manifest while the real Workbench polls."""
from ctypes import CDLL, c_int, c_void_p
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh as Harness
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from test_docx_evidence import item


class ReceivedNameSelection(TestCase):
    setUp = Harness.setUp
    observe = Harness.observe

    def test_poll_preserves_exact_received_filename_selection_without_cross_task_carryover(self):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        port = self.srv.server_port
        api = LocalAPI(port)
        # The same filename in different slots is not a unique original. Two
        # independent batches have matching names, event IDs and order, too.
        name = "项目现场交接清单-归档副本-终审.txt"
        keys = [api.create("现场交接资料", 8)["batch_id"] for _ in range(2)]
        for key in keys:
            for i in (1, 2):
                api.request(api.path(key) + "/files", item(name, ("独立原件" + str(i)).encode(), i))
        b = self.b
        b.navigate(f"http://127.0.0.1:{port}/#task={keys[0]}")
        b.expect("el('files').children.length===2", "both synthetic originals displayed")
        b.act("""window.row=id=>el('list').querySelector('[data-task-id="'+id+'"] button');
              window.pickName=()=>{const t=el('files').children[1].firstChild;
                window.kept=t;getSelection().setBaseAndExtent(t,12,t,2)};
              window.selectionOk=()=>getSelection().toString()===kept.data.slice(2,12)
                &&getSelection().anchorNode===kept&&getSelection().focusNode===kept
                &&getSelection().anchorOffset===12&&getSelection().focusOffset===2
                &&el('files').children[1].firstChild===kept;""")
        gtk = CDLL("libgtk-3.so.0")
        window = bind(gtk, "gtk_widget_get_toplevel", c_void_p, c_void_p)(b.view)
        resize = bind(gtk, "gtk_window_resize", None, c_void_p, c_int, c_int)
        for width in (320, 1160):
            resize(window, width, 680)
            b.expect(f"innerWidth==={width}", "fixture viewport")
            with self.observe() as traffic:
                b.act(f"row('{keys[0]}').click();pickName()")
                b.expect("selectionOk()", "exact backward selection on second same-name file")
                b.act("window.polled=false;refresh().then(()=>window.polled=true)")
                b.expect("window.polled", "stock list read and render settled")
                b.expect("selectionOk()", "refresh erased or moved the filename selection before copy")
                # A third received file must appear without detaching the first
                # two stable slots. All three are still collecting (no model).
                n = 3 if width == 320 else 4
                api.request(api.path(keys[0]) + "/files", item(f"新增-{n}.txt", str(n).encode(), n))
                b.act("window.polled=false;refresh().then(()=>window.polled=true)")
                b.expect(f"window.polled&&el('files').children.length==={n}", "new receipt visible")
                b.expect("selectionOk()", "a later receipt removed the selected original's name")
                b.act(f"row('{keys[1]}').click()")
                b.expect("!kept.isConnected&&el('files').children.length===2&&!getSelection().toString()",
                         "an identically named other batch inherited stale selection")
            self.assertGreaterEqual(len(traffic), 2)
            self.assertTrue(all((m, p, s) == ("GET", "/api/tasks", 200) for m,p,s in traffic), traffic)
        self.assertEqual([(api.task(k)["state"],api.task(k)["ready"]) for k in keys],
                         [("collecting",4),("collecting",2)])
        model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(defaultTest="ReceivedNameSelection", verbosity=2)
