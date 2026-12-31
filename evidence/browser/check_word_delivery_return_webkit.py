"""Read an actual Word download, then explicitly resume the original unsent text.

Two local synthetic batches; private WebKit, real loopback HTTP and SQLite.
"""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase

from assistant_desktop import BASE
from docx_evidence import read_docx
from evidence.browser.check_task_link_receipt_webkit import press_return
from evidence.browser.check_workbench_result_keyboard_webkit import keypress
from evidence.browser.check_word_delivery_focus_webkit import WordDeliveryFocus as _fixture
from evidence.browser.check_workbench_export_receipt_webkit import downloads
from evidence.browser.measure_offline_first_turn_webkit import private_display


class WordDeliveryReturn(TestCase):
    setUp = _fixture.setUp
    seed = _fixture.seed
    poll = _fixture.poll
    observe = _fixture.observe

    def test_download_then_resume_same_draft_without_crossing_another_batch(self):
        thread = self.api.request(BASE + '/threads', {'title': '合成双批交付'})['id']
        keys = {self.seed(thread, marker): marker for marker in ('南楼', '北楼')}
        self.poll()
        b = self.b
        b.act(f"""document.querySelector('#threads [data-thread-id="{thread}"]').click()""")
        b.expect("document.querySelectorAll('#linkedTaskList [data-inline-word-delivery]').length===4",
                 'two complete ordinary pairs missing')
        first = "document.querySelector('#linkedTaskList [data-inline-batch]')"
        b.act("window.batchRow=" + first + ";window.report=batchRow.querySelector('a[download]');"
              "window.checklist=batchRow.querySelectorAll('a[download]')[1];"
              "$('prompt').value='保留原草稿位置';$('prompt').dispatchEvent(new Event('input'));"
              "$('prompt').setSelectionRange(2,5,'backward');report.focus()")
        with TemporaryDirectory() as tmp:
            saved = Path(tmp) / 'fixture-report.docx'
            with downloads(b.view, saved) as seen:
                press_return(b.view)
                until = monotonic() + 4
                while (not saved.is_file() or not saved.stat().st_size) and monotonic() < until:
                    b.spin(.03)
                self.assertEqual(seen, [True])
                paragraphs = read_docx(saved.read_bytes())
                # The bytes identify one batch; verify the focused DOM row belongs to that exact ID.
                matches = [(task, marker) for task, marker in keys.items() if f'{marker}甲.txt' in paragraphs[2]]
                self.assertEqual(len(matches), 1)
                task, marker = matches[0]
                b.expect(f"batchRow.dataset.inlineBatch==='{task}'&&document.activeElement===report",
                         'wrong batch report or focus lost on download')
                digest = sha256(b'workbench-word-pair:v1:' + task.encode('ascii')).hexdigest()
                identity = '原件 2 份；文档配对码：' + ' '.join(digest[i:i + 8] for i in range(0, 64, 8))
                self.assertEqual(paragraphs, (
                    '原文核对报告', '逐份核对字段「负责人」。仅报告原文，不推断事实。' + identity,
                    f'附件 1 · {marker}甲.txt · 第 1 行 · 原文字段值：A',
                    '原件 SHA-256：' + sha256('负责人：A'.encode()).hexdigest(),
                    f'附件 2 · {marker}乙.txt：无法确认可引用的值。',
                    '原件 SHA-256：' + sha256('缺项'.encode()).hexdigest()))
                # The next task (also with actionable reports) precedes the composer.
                b.expect("batchRow.nextElementSibling?.querySelector('a[download]')&&"
                         "!!(batchRow.nextElementSibling.compareDocumentPosition($('prompt'))&Node.DOCUMENT_POSITION_FOLLOWING)",
                         'fixture must reproduce sibling download controls obstructing the way back')
                b.act("window.back=Array.from(batchRow.querySelectorAll('button')).find(x=>x.textContent==='回到消息输入框')")
                b.expect("!!window.back&&checklist.nextElementSibling===window.back",
                         'no direct keyboard return after the first reviewed Word pair')
                with self.observe() as traffic:
                    b.act("checklist.focus()")
                    keypress(b, 0xff09)  # Tab after the two Word downloads
                    b.expect("document.activeElement===back", "Tab did not reach the direct return")
                    press_return(b.view)
                    b.expect("document.activeElement===$('prompt')&&$('prompt').value==='保留原草稿位置'&&"
                             "$('prompt').selectionStart===2&&$('prompt').selectionEnd===5&&"
                             "$('prompt').selectionDirection==='backward'&&location.pathname==='/assistant'&&"
                             f"active==='{thread}'", 'return changed conversation, editor text or selection')
                    self.assertEqual(traffic, [])
                    self.assertEqual(seen, [True])
                # The control is scoped to the verified card, including keyboard
                # focus when a real refresh can no longer confirm its output.
                refused = Event()
                refused.set()
                b.act("back.focus()")
                with self.observe(task, drop=refused):
                    self.poll()
                b.expect(f"!back.isConnected&&document.activeElement.getAttribute('href')==='/#task={task}'&&"
                         "$('prompt').value==='保留原草稿位置'&&"
                         "document.querySelectorAll('#linkedTaskList a[download]').length===2",
                         'retired return control lost the user or affected the unrelated Word pair')
                self.assertEqual(seen, [True])
        self.assertEqual(self.turns, [])


if __name__ == '__main__':
    import unittest
    private_display()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(WordDeliveryReturn))
    raise SystemExit(not result.wasSuccessful())
