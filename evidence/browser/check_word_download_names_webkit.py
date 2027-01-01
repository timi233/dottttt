"""A user's four explicit downloads from two batches must be distinguishable on disk."""
from contextlib import contextmanager, closing
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_int, c_ulong, c_void_p
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase, main

from docx_evidence import read_docx
from evidence.browser import check_word_delivery_focus_webkit as word
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import bind
from record_word_pair import word_pair_save_name


@contextmanager
def observe_names(view, folder):
    wk, obj = CDLL("libwebkit2gtk-4.1.so.0"), CDLL("libgobject-2.0.so.0")
    ptr = c_void_p
    connect = bind(obj, "g_signal_connect_data", c_ulong, ptr, c_char_p, ptr, ptr, ptr, c_int)
    set_dest = bind(wk, "webkit_download_set_destination", None, ptr, c_char_p)
    ctx = bind(wk, "webkit_web_view_get_context", ptr, ptr)(view)
    names = []

    @CFUNCTYPE(c_int, ptr, c_char_p, ptr)
    def decide(download, name, unused):
        names.append(name.decode("utf-8"))
        # Never construct a filesystem path from a supplied name.
        set_dest(download, (folder / f"chosen-{len(names)}.docx").as_uri().encode())
        return 1

    @CFUNCTYPE(None, ptr, ptr, ptr)
    def started(context, download, unused):
        connect(download, b"decide-destination", decide, None, None, 0)

    handler = connect(ctx, b"download-started", started, None, None, 0)
    try:
        yield names
    finally:
        bind(obj, "g_signal_handler_disconnect", None, ptr, c_ulong)(ctx, handler)


class DetachedDownloadNames(TestCase):
    setUp = word.WordDeliveryFocus.setUp
    seed = word.WordDeliveryFocus.seed
    poll = word.WordDeliveryFocus.poll

    def test_two_batches_same_titles_download_with_separate_pair_codes(self):
        owner, other = (self.api.request('/api/assistant/threads', {'title':'合成同名'})['id'] for _ in range(2))
        tasks = [self.seed(owner, tag) for tag in ('合成早班', '合成晚班')]
        self.poll()
        self.b.act(f'document.querySelector(\'#threads [data-thread-id="{owner}"]\').click()')
        port = self.srv.server_port
        with TemporaryDirectory() as tmp, observe_names(self.b.view, Path(tmp)) as names:
            expected = []
            for key in tasks:
                row = f'document.querySelector(\'[data-inline-batch="{key}"]\')'
                self.b.expect(f"{row}?.querySelectorAll('a[download]').length===2","missing independent download links")
                for slot in (1, 2):
                    expected.append(word_pair_save_name(key, slot))
                    control = f"{row}.querySelectorAll('a[download]')[{slot - 1}]"
                    self.b.act(control + '.focus()')
                    press_return(self.b.view)
                    destination = Path(tmp) / f"chosen-{len(expected)}.docx"
                    deadline = monotonic() + 5
                    while not destination.is_file() and monotonic() < deadline:
                        self.b.spin(.025)
                    self.assertTrue(destination.is_file(), 'explicit original-chat download did not arrive')
                    self.assertEqual(names, expected, 'detached browser filename lost document role or batch identity')
                    base = f"/api/assistant/threads/{owner}/tasks/{key}/word-results/{slot}.docx"
                    for path, site, status in (
                        (base, 'same-origin', 200),
                        (base.replace(owner, other) + '?name=pair', 'same-origin', 404),
                        (base + '?name=pair', 'same-site', 403),
                        (base + '?name=arbitrary', 'same-origin', 400),
                    ):
                        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                            conn.request("GET", path, headers={"Sec-Fetch-Site":site})
                            resp = conn.getresponse()
                            content = resp.read()
                            self.assertEqual(resp.status, status, (path, site, content[:80]))
                            if status == 200:
                                self.assertEqual(resp.getheader("Content-Disposition"),f"attachment; filename=document-{slot}.docx")
                                self.assertEqual(content, destination.read_bytes())
                                doc = read_docx(content)
                                self.assertTrue(names[-1].startswith(doc[0] + '-'))
                                self.assertIn('-'.join(doc[1].split('文档配对码：')[1].split()[:2]), names[-1])
            self.assertEqual(len(set(names)),4)
        self.assertEqual(self.turns,[])


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
