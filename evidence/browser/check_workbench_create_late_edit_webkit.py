"""A genuine first task receipt must not silently discard subsequent input."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest import TestCase, main
from unittest.mock import patch
import subprocess

from assistant_desktop import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


class LateFirstTaskEdit(TestCase):
    def exercise(self, count_only=False):
        private_display()
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / 'leaf.pem'
            subprocess.run(['openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=Disposable local fixture', '-keyout', str(folder / 'key'), '-out', str(cert)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
            model = stack.enter_context(patch('server.ask_model', side_effect=AssertionError('no inference')))
            service = stack.enter_context(running_httpd(folder / 'fresh.sqlite'))
            api = AssistantAPI(service.server_port)
            wire, entered, release = [], Event(), Event()
            reply = Handler.reply

            def hold_one(handler, status, body, html=False):
                if handler.server is service and handler.command == 'POST':
                    wire.append((handler.path, status))
                    if handler.path == '/api/tasks' and status == 201 and not entered.is_set():
                        # The original write has already committed. Only delay its browser response.
                        entered.set()
                        if not release.wait(15):
                            raise AssertionError('fixture did not release the real receipt')
                return reply(handler, status, body, html)

            stack.enter_context(patch.object(Handler, 'reply', hold_one))
            stack.callback(release.set)
            browser = Browser(stack, cert)
            browser.navigate(f'http://127.0.0.1:{service.server_port}/')
            browser.expect("el('modeBadge').textContent==='本机 · 离线核对'", 'offline workspace unavailable')
            self.assertEqual(api.request('/api/tasks')['tasks'], [])
            browser.act("el('prompt').value='第一份任务';el('create').click()")
            deadline = monotonic() + 4
            while not entered.is_set() and monotonic() < deadline:
                browser.spin(.025)
            self.assertTrue(entered.is_set(), 'the durable original write was not witnessed')
            if count_only:
                browser.act("el('count').focus();document.execCommand('insertText',false,'-')")
                browser.expect("el('count').validity.badInput&&el('count').value===''", 'not an actual partial count')
            else:
                browser.act("el('prompt').focus();el('prompt').select();document.execCommand('insertText',false,'新草稿')")
                browser.expect("el('prompt').value==='新草稿'&&document.activeElement===el('prompt')", 'late edit failed')
            release.set()
            browser.expect('!busy', 'original task receipt not handled')
            original, = api.request('/api/tasks')['tasks']
            self.assertEqual((original['instruction'], original['expected'], original['state']), ('第一份任务', None, 'collecting'))
            self.assertEqual(wire, [('/api/tasks', 201)])
            if count_only:
                browser.expect("el('count').validity.badInput&&el('prompt').value==='第一份任务'", 'incomplete count was cleared')
            else:
                browser.expect("el('prompt').value==='新草稿'", 'newer draft was erased')
            browser.expect("!el('compose').hidden&&document.activeElement===el("+repr('count' if count_only else 'prompt')+")",
                            'original receipt hid the live editor / interrupted the newer edit')
            browser.expect("el('continuedDraftStatus').textContent.includes('未提交') && !el('createdWhileEditing').hidden",
                           'the two outcomes are not distinguishable')
            browser.expect("el('createdWhileEditing').getAttribute('href')==='#task="+original['batch_id']+"'", 'wrong saved task link')
            browser.expect("el('createdWhileEditing').target==='_blank'", 'opening original would discard the edit')
            self.assertEqual(wire, [('/api/tasks', 201)], 'edited draft was submitted without explicit creation')
            # Only a fresh deliberate click can submit the next draft.
            if count_only:
                browser.act("el('count').value='2';el('create').click()")
            else:
                browser.act("el('create').click()")
            browser.expect("!busy&&!el('detail').hidden&&el('createdWhileEditing').hidden", 'normal create path changed')
            self.assertEqual(wire, [('/api/tasks', 201)] * 2)
            rows = api.request('/api/tasks')['tasks']
            self.assertCountEqual([(row['instruction'], row['expected']) for row in rows],
                                  [('第一份任务', None), ('第一份任务', 2) if count_only else ('新草稿', None)])
            model.assert_not_called()

    def test_visible_pending_edit_survives_original_task_receipt(self):
        self.exercise()

    def test_count_only_unfinished_edit_is_not_same_as_blank_optional_count(self):
        self.exercise(count_only=True)


if __name__ == '__main__':
    main(verbosity=2)
