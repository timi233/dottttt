"""Kernel write failure and a new explicit save from the ordinary local desktop."""
import hashlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop import LocalAPI
from evidence.desktop import test_ordinary_memory_native as native
from evidence.office.xlsx_fixture import synthetic_workbook


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY")
                     and os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"), "private Linux X11 required")
class WorkbookExportRecovery(unittest.TestCase):
    def test_partial_file_limit_failure_then_reopen_same_task_with_fresh_consent(self):
        import resource
        import signal
        with TemporaryDirectory(prefix="sheet-recovery-") as directory:
            folder = Path(directory)
            db = folder / "state.sqlite"
            src = folder / "source.xlsx"
            target = folder / "export.xlsx"
            original = synthetic_workbook(flat=True)
            src.write_bytes(original)
            self.assertGreater(len(original), 512)
            calls = []
            task = None
            download = LocalAPI.download_workbook

            def observe(api, *args):
                calls.append(args)
                return download(api, *args)

            def phase(restart):
                stage = 0
                prior = len(calls)
                limit = resource.getrlimit(resource.RLIMIT_FSIZE)
                action = signal.getsignal(signal.SIGXFSZ)
                limited = False
                def restore():
                    nonlocal limited
                    if limited:
                        resource.setrlimit(resource.RLIMIT_FSIZE, limit)
                        signal.signal(signal.SIGXFSZ, action)
                        limited = False

                def drive(app):
                    nonlocal stage, task, limited
                    if not app.snapshot or app.active:
                        return False
                    if stage == 0:
                        native.OrdinaryMemoryNative().click(app.root, "多文件工作台 ↗")
                    else:
                        view = app.files_view
                        if view.busy or not app.files_window.winfo_viewable():
                            return False
                        if stage == 1:
                            if not restart:
                                created = view.api.create("在工作表「项目」中筛选 B 列等于「通过」，列出 A 列", 1)
                                task = created["batch_id"]
                                view.api.upload(task, src)
                            view.refresh()
                        elif stage == 2:
                            if view.selected != task or not view.source_btn.winfo_viewable():
                                view.refresh()
                                return False
                            self.assertEqual(view.source_btn.cget("text"), "保存原始表格")
                            self.assertEqual(len(calls), prior, "selecting the task must not read workbook bytes")
                            if not restart:
                                signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
                                resource.setrlimit(resource.RLIMIT_FSIZE, (512, limit[1]))
                                limited = True
                            with patch("tkinter.filedialog.asksaveasfilename",
                                       return_value=str(target)) as choose:
                                view.source_btn.invoke()
                            choose.assert_called_once()
                        else:
                            restore()
                            self.assertEqual(calls[prior:], [(task, 0, hashlib.sha256(original).hexdigest())])
                            self.assertEqual(list(folder.glob(".dot-sheet-*")), [])
                            self.assertTrue(all(i["batch_id"] == task for i in view.api.tasks()))
                            if restart:
                                self.assertIn("已核对并保存", view.status.get())
                                self.assertEqual(target.read_bytes(), original)
                            else:
                                self.assertIn("未保存表格", view.status.get())
                                self.assertFalse(target.exists(), "a partial workbook must not occupy the target name")
                            return True
                    stage += 1
                    return False

                try:
                    native.OrdinaryMemoryNative().run_app(db, drive)
                finally:
                    restore()

            with patch.object(LocalAPI, "download_workbook", observe):
                phase(False)
                phase(True)
            self.assertEqual(len(calls), 2)
