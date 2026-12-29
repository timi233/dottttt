"""One explicit Markdown export per click, on synthetic loopback WebKit."""
from contextlib import contextmanager
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_ulong, c_void_p
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch

from evidence.browser import check_inline_evidence_refresh_webkit as inline
from evidence.browser.check_inline_source_draft_webkit import target_window
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from server import Problem


@contextmanager
def downloads(view, destination):
    wk, obj = CDLL("libwebkit2gtk-4.1.so.0"), CDLL("libgobject-2.0.so.0")
    ptr = c_void_p
    ctx = bind(wk, "webkit_web_view_get_context", ptr, ptr)(view)
    set_dest = bind(wk, "webkit_download_set_destination", None, ptr, c_char_p)
    seen = []

    @CFUNCTYPE(None, ptr, ptr, ptr)
    def started(_ctx, download, _unused):
        seen.append(True)
        set_dest(download, destination.as_uri().encode())

    handle = bind(obj, "g_signal_connect_data", c_ulong, ptr, c_char_p, ptr, ptr, ptr, c_int)(
        ctx, b"download-started", started, None, None, 0)
    try:
        yield seen
    finally:
        bind(obj, "g_signal_handler_disconnect", None, ptr, c_ulong)(ctx, handle)


class WorkbenchExport(TestCase):
    setUp = inline.InlineEvidenceRefresh.setUp
    create_batch = inline.InlineEvidenceRefresh.create_batch
    choose = inline.InlineEvidenceRefresh.choose
    poll = inline.InlineEvidenceRefresh.poll
    observe = inline.InlineEvidenceRefresh.observe
    assert_single_batch = inline.InlineEvidenceRefresh.assert_single_batch

    def exercise(self, refused=False, leave=False):
        model = self.enterContext(patch("server.ask_model", side_effect=AssertionError("no inference")))
        a, other, task, items = self.create_batch()
        self.choose(other)
        self.b.act("$('prompt').value='另一条未发送';$('prompt').dispatchEvent(new Event('input'))")
        self.choose(a)
        link = "document.querySelector(" + json.dumps(f'[data-inline-batch="{task}"] a[href="/#task={task}"]') + ")"
        self.b.act("$('prompt').value='草稿 A';$('prompt').dispatchEvent(new Event('input'));"
                   "$('prompt').setSelectionRange(1,3);" + link + ".focus()")
        with target_window(self.b) as children:
            press_return(self.b.view)
            deadline = monotonic()+3
            while not children and monotonic()<deadline:
                self.b.spin(.03)
            self.assertEqual(len(children),1)
            wb = children[0]
            wb.expect(f"selected==='{task}'&&!el('downloadResult').hidden","exact task download missing")
            raw = self.srv.workbench.export_result(task)
            calls = []
            release, finished = Event(), Event()
            original = self.srv.workbench.export_result
            def serve(key):
                calls.append(key)
                if refused:
                    raise Problem(409,"保存的结果与来源无法核对，未生成下载。")
                if leave and not release.wait(8):
                    raise AssertionError("synthetic held export not released")
                result = original(key)
                finished.set()
                return result
            with TemporaryDirectory() as directory, patch.object(self.srv.workbench,"export_result",serve):
                file = Path(directory)/"chosen.md"
                with downloads(wb.view, file) as seen:
                    wb.act("el('downloadResult').focus()")
                    press_return(wb.view)
                    deadline = monotonic()+4
                    while not calls and monotonic()<deadline:
                        wb.spin(.02)
                    self.assertEqual(calls,[task])
                    if leave:
                        try:
                            wb.act("el('new').click();el('prompt').value='另一份草稿';"
                                   "el('prompt').dispatchEvent(new Event('input'));"
                                   +f"document.querySelector('#list li[data-task-id=\"{task}\"] button').click()")
                            wb.expect(f"selected==='{task}'&&!el('downloadResult').hidden&&el('exportStatus').textContent===''",
                                      "returned visit inherited pending download")
                        finally:
                            release.set()
                        deadline=monotonic()+3
                        while not finished.is_set() and monotonic()<deadline:
                            wb.spin(.02)
                        self.assertTrue(finished.is_set())
                        wb.spin(.3)
                        self.assertFalse(seen)
                        self.assertFalse(file.exists())
                        wb.expect("el('exportStatus').textContent===''&&el('prompt').value==='另一份草稿'",
                                  "late export receipt overwrote the fresh visit")
                    elif refused:
                        wb.expect("document.getElementById('exportStatus')?.textContent.includes('未下载')",
                                  "refused export gave no in-page failure receipt")
                        self.assertFalse(seen, "error response handed to browser as download")
                        self.assertFalse(file.exists())
                    else:
                        deadline = monotonic()+4
                        while (not file.is_file() or file.read_bytes()!=raw) and monotonic()<deadline:
                            wb.spin(.02)
                        self.assertEqual(seen,[True])
                        self.assertEqual(file.read_bytes(),raw)
                        wb.expect("el('exportStatus').textContent.includes('workbench-result.md')&&"
                                  "el('exportStatus').textContent.includes('浏览器')&&"
                                  "!el('exportStatus').textContent.includes('已保存')","no truthful browser handoff receipt")
                    self.assertEqual(calls,[task])
                    if not leave:
                        wb.expect(f"selected==='{task}'&&document.activeElement.id==='downloadResult'","export changed page or focus")
        self.b.expect("active==="+json.dumps(a)+"&&$('prompt').value==='草稿 A'&&$('prompt').selectionStart===1&&"
                      "$('prompt').selectionEnd===3","export disturbed originating draft")
        self.choose(other)
        self.b.expect("$('prompt').value==='另一条未发送'","export disturbed same-title sibling's draft")
        self.assert_single_batch(a,other,task,items)
        model.assert_not_called()

    def test_leaving_then_returning_before_response_never_downloads_the_old_click(self):
        self.exercise(leave=True)

    def test_refused_export_stays_on_exact_task_and_creates_no_file(self):
        self.exercise(True)

    def test_one_explicit_export_delivers_exact_bytes_without_claiming_saved(self):
        self.exercise(False)


if __name__=="__main__":
    private_display()
    main(verbosity=2)
