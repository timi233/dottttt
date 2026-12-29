"""When one Word pair becomes temporarily unavailable, keep the keyboard on its task.

Real WebKit, HTTP and SQLite with synthetic TXT input. Do not download either Word.
"""
from base64 import b64encode
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from unittest import TestCase, TestSuite, TextTestRunner
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import BASE
from evidence.browser.check_inline_evidence_refresh_webkit import InlineEvidenceRefresh
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.test_dashboard_poll_receipt_webkit import DashboardPollWebKit
from server import Handler


class WordDeliveryFocus(TestCase):
    setUp = DashboardPollWebKit.setUp
    observe = InlineEvidenceRefresh.observe
    poll = InlineEvidenceRefresh.poll

    def seed(self, thread, marker):
        api = self.api
        files = [(marker + '甲.txt', '负责人：A'.encode()), (marker + '乙.txt', '缺项'.encode())]
        key = uuid4().hex
        tid = api.request(BASE + '/threads/' + thread + '/attachment-batches',
                          {'request_id': key, 'instruction': '生成两份 Word：核对「负责人」', 'expected': len(files),
                           'files': [{'filename': name, 'sha256': sha256(raw).hexdigest()} for name, raw in files]},
                          source_preview=True)['batch_id']
        for i, (name, raw) in enumerate(files):
            api.request('/api/tasks/' + tid + '/files',
                        {'event_id': key + ':' + str(i), 'filename': name, 'data': b64encode(raw).decode()},
                        source_preview=True)
        until = monotonic() + 5
        while monotonic() < until:
            links = api.request(BASE + '/threads/' + thread + '/task-links')['tasks']
            if any(x.get('task_id') == tid and x.get('word_pair') is True for x in links):
                return tid
            sleep(.025)
        self.fail('ordinary synthetic two-document batch did not finish')

    def test_retired_second_download_keeps_focus_on_its_own_batch(self):
        thread = self.api.request(BASE + '/threads', {'title': '合成交接'})['id']
        original, sibling = (self.seed(thread, marker) for marker in ('东', '西'))
        self.poll()
        b = self.b
        b.act(f'document.querySelector(\'#threads [data-thread-id="{thread}"]\').click()')
        row = f'document.querySelector(\'[data-inline-batch="{original}"]\')'
        other = f'document.querySelector(\'[data-inline-batch="{sibling}"]\')'
        b.expect(f"{row}?.querySelectorAll('a[download]').length===2&&{other}?.querySelectorAll('a[download]').length===2",
                 'both independently completed pairs visible')
        b.act(f"""$('prompt').value='未发送的草稿'; $('prompt').setSelectionRange(1,4);
        window.wordFocusOrigin={row}.querySelectorAll('a[download]')[1];window.wordFocusOrigin.focus()""")
        b.expect("document.activeElement===window.wordFocusOrigin&&window.wordFocusOrigin.textContent.includes('待复核清单')",
                 'second document is focused without opening')
        downloads = []
        original_get = Handler.do_GET

        def watch(handler):
            if '/word-results/' in handler.path:
                downloads.append(handler.path)
            return original_get(handler)

        drop = Event()
        drop.set()
        with patch.object(Handler, 'do_GET', watch), self.observe(original, drop=drop) as traffic:
            self.poll()
            b.expect(f"!!{row}&&!{row}.querySelector('a[download]')&&!window.wordFocusOrigin.isConnected&&"
                     f"{other}.querySelectorAll('a[download]').length===2", 'only unavailable outputs retired')
            b.expect(f"document.activeElement==={row}.querySelector('a')&&"
                     f"document.activeElement.getAttribute('href')==='/#task={original}'",
                     'keyboard focus was lost instead of remaining on the unavailable Word batch')
            drop.clear()
            self.poll()
            b.expect(f"{row}.querySelectorAll('a[download]').length===2&&"
                     f"document.activeElement.getAttribute('href')==='/#task={original}'&&"
                     "$('prompt').value==='未发送的草稿'&&$('prompt').selectionStart===1&&$('prompt').selectionEnd===4",
                     'restored delivery must not focus a download or disturb draft')
            self.assertFalse(any(verb == 'POST' for verb, _, _ in traffic))
        self.assertEqual(downloads, [])
        self.assertEqual(self.turns, [])


if __name__ == '__main__':
    private_display()
    suite = TestSuite([WordDeliveryFocus('test_retired_second_download_keeps_focus_on_its_own_batch')])
    raise SystemExit(not TextTestRunner(verbosity=2).run(suite).wasSuccessful())
