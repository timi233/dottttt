"""Actual native offline draft creation, lost receipt and exact readback.

The fixture uses only disposable synthetic SQLite data and local HTTP. A
completed response can be dropped or replaced after the actual request.
"""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import os
import sys
import unittest

from assistant_desktop import AssistantAPI, AssistantWindow, BASE
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

DRAFTS = BASE + '/drafts'
TEXT = '合成草稿全文：不能重复提交。'


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class DraftCreateReceiptShape(TestCase):
    def test_requires_exact_id_text_state_and_timestamp(self):
        pending = ('a'*32, TEXT)
        receipt = {'id': pending[0], 'text': TEXT, 'state': 'pending',
                   'created_at': '2026-01-01T00:00:00.000000+00:00'}
        self.assertTrue(AssistantWindow._matches_draft_create(pending, receipt))
        for change in ({'id': 'b'*32}, {'text': 'modified'}, {'state': 'complete'},
                       {'created_at': 'yesterday'}, {'created_at': '2026-01-01T00:00:00+00:00'},
                       {'another': 'field'}):
            self.assertFalse(AssistantWindow._matches_draft_create(pending, {**receipt, **change}))
        self.assertFalse(AssistantWindow._matches_draft_create(pending, {'ok': True}))


@unittest.skipUnless(sys.platform in ('linux', 'darwin') and (sys.platform == 'darwin' or os.getenv('DISPLAY')),
                     'native Unix display required')
class NativeDraftCreate(TestCase):
    def dialog(self, app, title, action):
        # Enter via the real Tk widgets, not a mock result for the modal.
        closed, observed = False, []
        def act():
            if closed:
                return
            windows = [w for w in app.root.winfo_children() if w.winfo_class() == 'Toplevel' and w.title() == title]
            if not windows or not windows[0].winfo_viewable():
                app.root.after(10, act)
                return
            dialog, = windows
            action(dialog)
            observed.append(1)
        def timeout():
            for w in app.root.winfo_children():
                if w.winfo_class() == 'Toplevel' and w.title() == title:
                    w.destroy()
        alarm = app.root.after(2500, timeout)
        try:
            app.root.after(10, act)
            app._draft_new_button.invoke()
        finally:
            closed = True
            app.root.after_cancel(alarm)
        self.assertEqual(observed, [1])

    def check_loss(self, *, committed):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / 'assistant.sqlite'
            with closing(AssistantStore(db)) as owner:
                selected = owner.draft('独立的合成草稿')
                other = owner.draft('另一份合成草稿')
            posts, exact_reads, actual_receipt = [], [], []
            real_request = AssistantAPI.request
            mode = 'wrong-id'
            omitted_overview = []
            stage = 0
            ident = None
            epoch = None

            def transport(api, path, data=None, **kw):
                if path == DRAFTS and data is not None:
                    posts.append(data)
                    if committed:
                        actual_receipt.append(real_request(api, path, data, **kw))
                    raise ClientError('synthetic response lost')
                if path.startswith(DRAFTS + '/') and data is None:
                    exact_reads.append(path)
                    result = real_request(api, path, data, **kw)
                    if mode == 'wrong-id':
                        return {**result, 'id': other['id']}
                    if mode == 'wrong-text':
                        return {**result, 'text': 'wrong original'}
                    return result
                result = real_request(api, path, data, **kw)
                if committed and path == BASE and mode == 'real' and exact_reads and not omitted_overview:
                    omitted_overview.append(True)
                    return {**result, 'drafts': [r for r in result['drafts'] if r['id'] != ident]}
                return result

            def create(dialog):
                dialog.entry.insert(0, TEXT)
                dialog.ok()

            def inspect_and_check(dialog):
                fields = [w for w in descendants(dialog) if w.winfo_class() == 'Text']
                body, = fields
                self.assertEqual(body.get('1.0', 'end-1c'), TEXT)
                self.assertEqual(body.cget('state'), 'disabled')
                check, = [w for w in descendants(dialog) if w.winfo_class() == 'TButton'
                           and w.cget('text') == '仅核对保存状态']
                check.invoke()

            def drive(app):
                nonlocal stage, ident, mode, epoch
                frame, _, box, detail = app.panels['drafts']
                if app.active or not app.snapshot:
                    return False
                if stage == 0:
                    epoch = app.snapshot["memory_create_epoch"]
                    app.tabs.select(frame)
                    rows = app.snapshot['drafts']
                    idx = next(i for i, row in enumerate(rows) if row['id'] == selected['id'])
                    box.selection_clear(0, 'end'); box.selection_set(idx); app.panel_detail('drafts')
                    self.assertEqual(app.selected_record('drafts'), selected)
                    self.dialog(app, '新建待确认草稿', create)
                    stage = 1
                elif stage == 1:
                    [sent] = posts
                    ident = sent['request_id']
                    self.assertEqual(sent, {'request_id':ident, 'text':TEXT, 'epoch':epoch})
                    self.assertEqual(app._pending_draft_create, (ident, TEXT))
                    self.assertEqual(exact_reads, [])  # no background receipt lookup or resend
                    self.assertIn('保存尚未确认', app._draft_create_notice.cget('text'))
                    self.assertEqual(app.selected_record('drafts'), selected)
                    app.refresh()
                    stage = 2
                elif stage == 2:
                    # Even a broad real snapshot containing the committed row
                    # cannot count as exact receipt or expose it for approval.
                    self.assertEqual(app._pending_draft_create, (ident, TEXT))
                    self.assertNotIn(ident, [r['id'] for r in app.snapshot['drafts']])
                    self.assertEqual(app.selected_record('drafts'), selected)
                    self.dialog(app, '未确认的草稿', inspect_and_check)
                    stage = 3
                elif stage == 3:
                    self.assertEqual(app._pending_draft_create, (ident, TEXT))
                    self.assertEqual(exact_reads, [DRAFTS + '/' + ident + '/epoch/' + epoch])
                    self.assertEqual(len(posts), 1)
                    self.assertEqual(app.selected_record('drafts'), selected)
                    if not committed:
                        return True
                    mode = 'wrong-text'
                    self.dialog(app, '未确认的草稿', inspect_and_check)
                    stage = 4
                elif stage == 4:
                    self.assertEqual(app._pending_draft_create, (ident, TEXT))
                    self.assertEqual(exact_reads, [DRAFTS + '/' + ident + '/epoch/' + epoch]*2)
                    # Simulate a late/pre-create list entry. Even if the row
                    # is briefly selected, neither approval nor preview may
                    # enter its dialog until exact readback establishes it.
                    with (patch.object(app, 'require_selection', return_value=actual_receipt[0]),
                          patch('tkinter.messagebox.askyesno', side_effect=AssertionError('approval prompt')),
                          patch.object(app, 'prompt_preview_title', side_effect=AssertionError('preview prompt'))):
                        app.approve(True)
                        app.preview_write()
                    mode = 'real'
                    self.dialog(app, '未确认的草稿', inspect_and_check)
                    # A receipt may arrive while another panel has focus.
                    app.tabs.select(app.panels['memory'][0])
                    stage = 5
                elif stage == 5:
                    self.assertIsNone(app._pending_draft_create)
                    self.assertEqual(exact_reads, [DRAFTS + '/' + ident + '/epoch/' + epoch]*3)
                    self.assertEqual(len(posts), 1)
                    self.assertEqual(app.tabs.select(), str(app.panels['memory'][0]))
                    self.assertEqual(app.selected_record('drafts'), selected)
                    self.assertEqual(next(r for r in app.snapshot['drafts'] if r['id'] == ident), actual_receipt[0])
                    self.assertFalse(app._draft_create_notice.winfo_manager())
                    self.assertEqual(omitted_overview, [True])
                    self.assertEqual(app._confirmed_draft_creates[ident], actual_receipt[0])
                    app.refresh()
                    stage = 6
                elif stage == 6:
                    self.assertNotIn(ident, app._confirmed_draft_creates)
                    self.assertEqual(next(r for r in app.snapshot['drafts'] if r['id'] == ident), actual_receipt[0])
                    return True
                return False

            with patch.object(AssistantAPI, 'request', new=transport):
                native.OrdinaryMemoryNative().run_app(db, drive)
            with closing(AssistantStore(db)) as owner:
                rows = owner.drafts()
                self.assertEqual(len(rows), 3 if committed else 2)
                self.assertEqual([r for r in rows if r['id'] == ident], actual_receipt)
                self.assertTrue(all(r['state'] == 'pending' for r in rows))
            self.assertEqual(len(posts), 1)

    def test_actual_lost_commit_and_wrong_exact_read_then_verified_without_resend(self):
        self.check_loss(committed=True)

    def test_actual_never_saved_keeps_original_and_only_reads_exact_id(self):
        self.check_loss(committed=False)


if __name__ == '__main__':
    from evidence.browser.measure_offline_first_turn_webkit import private_display
    private_display()
    unittest.main()
