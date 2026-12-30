"""Pick same-looking follow-ups by their destination before opening the detail."""
from contextlib import closing
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from assistant_store import AssistantStore
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == 'linux' and os.getenv('DISPLAY'), 'real Linux Tk required')
class FollowupListDestinations(unittest.TestCase):
    def test_same_title_shows_words_after_24_character_step_prefix(self):
        self.compare('next_step')

    def test_same_step_shows_words_after_56_character_title_prefix(self):
        self.compare('text')

    def compare(self, field):
        from tkinter.font import Font
        prefix = '按交接清单逐一清点并复核接收记录；' * (2 if field == 'next_step' else 5)
        self.assertGreater(len(prefix), 24 if field == 'next_step' else 56)
        places = ('东库', '西库')
        db = Path(self.enterContext(TemporaryDirectory())) / 'agenda.sqlite'
        with closing(AssistantStore(db)) as store:
            rows = [store.new_followup('交接样品', prefix + p + '接收')
                    if field == 'next_step' else store.new_followup(prefix + p + '入库', '核对记录')
                    for p in places]
        req, calls = AssistantAPI.request, []
        def observe(api, path, data=None, **kwargs):
            calls.append((path, data is not None))
            return req(api, path, data, **kwargs)
        def drive(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, reader = app.panels['followups']
            app.root.geometry('700x500')
            app.tabs.select(frame)
            app.root.update()
            app.compose.insert('1.0', '保持草稿')
            baseline = list(calls)
            measure = Font(root=app.root, font=box.cget('font')).measure
            for n, row in enumerate(rows):
                i = box._row_ids.index(row['id'])
                label = box.get(i)
                place = places[n]
                self.assertIn(place, label, 'the list should identify the destination, not just two arbitrary IDs')
                self.assertNotIn(places[1-n], label)
                self.assertLess(measure(label[:label.index(place)+len(place)]), box.winfo_width() - 8)
                self.assertIn(row['id'][:8], label)
                box.selection_clear(0, 'end')
                box.selection_set(i)
                box.activate(i)
                box.event_generate('<<ListboxSelect>>')
                app.root.update()
                self.assertEqual(app.selected_record('followups')['id'], row['id'])
                self.assertIn(row[field], reader.get('1.0', 'end-1c'))
                app.fill_panel('followups')
                self.assertEqual(app.selected_record('followups')['id'], row['id'])
                self.assertEqual(box.get(i), label)
            self.assertEqual(calls, baseline)
            self.assertEqual(app.compose.get('1.0', 'end-1c'), '保持草稿')
            return True
        with patch.object(AssistantAPI, 'request', observe):
            native.OrdinaryMemoryNative().run_app(db, drive, discard_verified_text=True)
        self.assertFalse(any(write for _, write in calls))
