"""Start the ordinary Unix desktop; drive the actual offline workbench using Tk keys."""
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import gc
import os
import sys
import unittest
from weakref import ref
from evidence.desktop import test_ordinary_memory_native as native


@unittest.skipUnless(sys.platform == 'linux' and os.getenv('DISPLAY') and os.getenv('DOT_TEST_REVIEW_PARENT_NETNS_FD'),
                     'private Linux Tk/X11 and loopback required')
class WorkbenchTaskKeyboard(unittest.TestCase):
    def test_keyboard_author_then_read_without_changing_the_draft(self):
        sample = '展签核对\n只收齐文件'
        step = 0
        owners = []

        def retire():
            # This launcher fixture runs a complete Tk lifetime. Keep its
            # interpreter alive through HTTP/worker shutdown; a later XLSX
            # request must not be the thread that collects the old widget graph.
            closed = [ref(root) for root in owners]
            owners.clear()
            gc.collect()
            self.assertTrue(all(w() is None for w in closed),
                            "closed keyboard fixture still holds its Tk owner")

        self.addCleanup(retire)
        with TemporaryDirectory(prefix='native-workbench-keys-') as work:
            def drive(app):
                nonlocal step
                if not owners:
                    owners.append(app.root)
                if not app.snapshot or app.active:
                    return False
                if step == 0:
                    app.root.tk.call('font','configure','TkDefaultFont','-size',16)
                    app.root.tk.call('font','configure','TkTextFont','-size',16)
                    native.OrdinaryMemoryNative().click(app.root,'多文件工作台 ↗')
                    app.files_window.geometry('650x480')
                else:
                    v = app.files_view
                    if v.busy or not app.files_window.winfo_ismapped():
                        return False
                    if step == 1:
                        app.files_window.focus_force()
                        v.prompt.focus_set()
                        v.prompt.insert('1.0', sample.partition('\n')[0])
                        v.prompt.event_generate('<Return>')
                        v.prompt.insert('insert', sample.partition('\n')[2])
                        self.assertEqual(v.prompt.get('1.0','end-1c'),sample)
                        self.assertEqual((app.files_window.winfo_width(),app.files_window.winfo_height()),(650,480))
                        self.assertTrue(v.new_btn.winfo_ismapped())
                        self.assertTrue(v.output.winfo_ismapped())
                        v.prompt.event_generate('<Tab>')
                    elif step == 2:
                        self.assertEqual(v.prompt.get('1.0','end-1c'),sample)
                        check = app.files_window.focus_get()
                        self.assertEqual(check.winfo_class(),'TCheckbutton')
                        check.event_generate('<Shift-Tab>')
                        self.assertIs(app.files_window.focus_get(),v.prompt)
                        v.prompt.event_generate('<Tab>')
                        check.event_generate('<Tab>')
                        self.assertIs(app.files_window.focus_get(),v.count)
                        v.count.insert(0,'1')
                        v.count.event_generate('<Tab>')
                        self.assertIs(app.files_window.focus_get(),v.new_btn)
                        self.assertEqual(v.api.tasks(),[])
                        v.new_btn.event_generate('<KeyPress-space>')
                        v.new_btn.event_generate('<KeyRelease-space>')
                    elif step == 3:
                        if not v.selected:
                            return False
                        t, = v.api.tasks()
                        self.assertEqual((t['instruction'],t['expected'],t['state']), (sample,1,'collecting'))
                        self.assertEqual(v.items[v.selected]['batch_id'],t['batch_id'])
                        self.assertIn(sample,v.output.get('1.0','end-1c'))
                        v.output.focus_set()
                        v.output.event_generate('<Shift-Tab>')
                        self.assertIsNot(app.files_window.focus_get(),v.output)
                        app.files_window.focus_get().event_generate('<Tab>')
                        self.assertIs(app.files_window.focus_get(),v.output)
                        v.output.event_generate('<Tab>')
                        self.assertIsNot(app.files_window.focus_get(),v.output)
                        self.assertIn(sample,v.output.get('1.0','end-1c'))
                        # Upload only this disposable synthetic original, to exercise
                        # the actual source viewer and its keyboard return to the form.
                        source = Path(work) / 'synthetic.txt'
                        source.write_text('First slip\nSecond slip\n',encoding='utf-8')
                        with patch('tkinter.filedialog.askopenfilenames', return_value=(str(source),)):
                            v.add_btn.invoke()
                    elif step == 4:
                        if not v._source_set or v.source_btn.instate(['disabled']):
                            return False
                        v.source_btn.invoke()
                    elif step >= 5:
                        readers = [w for w in app.files_window.winfo_children()
                                   if w.winfo_class() == 'Toplevel' and w.title() == '原始附件']
                        if not readers:
                            return False
                        pop, = readers
                        def inside(w):
                            for child in w.winfo_children():
                                yield child
                                yield from inside(child)
                        source, = [w for w in inside(pop) if w.winfo_class() == 'Text']
                        self.assertEqual(source.get('1.0','end-1c'),'First slip\nSecond slip\n')
                        # A Tk object can exist before X maps its window. There is
                        # no window manager on the private display to activate the
                        # popup as a click would; never put synthetic keys into
                        # whatever workbench control happened to have focus.
                        if not pop.winfo_viewable() or not source.winfo_viewable():
                            return False
                        if step == 5:
                            pop.focus_force()
                            source.focus_set()
                        elif step == 6:
                            if pop.focus_get() is not source:
                                return False
                            source.event_generate('<Tab>')
                        elif step == 7:
                            target = source.tk_focusNext()
                            self.assertIsNot(target, source)
                            self.assertIs(target.winfo_toplevel(), pop)
                            if pop.focus_get() is not target:
                                return False
                            target.event_generate('<Shift-Tab>')
                        else:
                            if pop.focus_get() is not source:
                                return False
                            self.assertEqual(source.get('1.0','end-1c'),'First slip\nSecond slip\n')
                            source.event_generate('<Escape>')
                            self.assertFalse(pop.winfo_exists())
                            return True
                step += 1
                return False
            native.OrdinaryMemoryNative().run_app(Path(work).resolve()/'keys.sqlite',drive)
