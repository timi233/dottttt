"""Check the visible identity of same-name Excel sources in an ordinary native conversation.

In a private Linux display and fresh loopback-only namespace, run:
python -B -m evidence.desktop.check_same_name_excel_identity
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from test_attachment_typed_field import book, typed_row, word


class NativeSameNameExcelIdentity(unittest.TestCase):
    def exercise(self, folder, question, *, typed):
        loopback_only_linux()
        original = AssistantAPI.request
        source_reads = []
        stage, owner, task = 0, None, None
        draft = "不发送的草稿"
        items = (word("设备数量：4"), book(typed_row(7, "设备数量", "n", "12")),
                 book(typed_row(7, "设备数量", "n", "681")))
        self.assertEqual(items[1][0], items[2][0])
        self.assertNotEqual(items[1][2], items[2][2])
        paths = []
        for index, (name, raw, _) in enumerate(items):
            directory = folder / str(index)
            directory.mkdir()
            path = directory / name
            path.write_bytes(raw)
            paths.append(str(path))

        def request(api, path, data=None, **kwargs):
            result = original(api, path, data, **kwargs)
            if "/sources/" in path:
                source_reads.append((path, data, kwargs.get("source_preview", False)))
            return result

        def choose(app, slot):
            options = app.attachment_table_choice.cget("values")
            self.assertEqual(len(options), 2)
            picked, = [i for i, label in enumerate(options)
                       if label.startswith(f"附件 {slot} · ") and "项目!B7" in label]
            app.attachment_table_choice.current(picked)
            app.attachment_table_choice.event_generate("<<ComboboxSelected>>")

        def receipt(app, slot, value):
            text = app.attachment_card.get("1.0", "end-1c")
            name, _, digest = items[slot - 1]
            self.assertEqual(text.splitlines()[0], f"附件 {slot} · {name}")
            self.assertIn(f"项目!B7：{value}", text)
            self.assertIn("SHA-256：" + digest, text)
            self.assertEqual(app.compose.get("1.0", "end-1c"), draft)

        def drive(app):
            nonlocal stage, owner, task
            if not app.snapshot or app.active:
                return False
            if stage == 0:
                owner = original(app.api, BASE + "/threads", {"title": "盘点清单"})["id"]
                app.refresh(explicit=True)
            elif stage == 1:
                if app.chat_id != owner:
                    for index, record in enumerate(app.thread_rows):
                        if record["id"] == owner:
                            app.threads.selection_clear(0, "end")
                            app.threads.selection_set(index)
                            app.threads.event_generate("<<ListboxSelect>>")
                            break
                    return False
                with patch("tkinter.filedialog.askopenfilenames", return_value=tuple(paths)):
                    app.attach_button.invoke()
            elif stage == 2:
                self.assertEqual(app.attachment_list.size(), 3)
                app.compose.insert("1.0", question)
                app.send_button.invoke()
            elif stage == 3:
                tasks = original(app.api, thread_path(owner) + "/task-links")["tasks"]
                if not tasks or tasks[0]["state"] != "complete":
                    if tasks:
                        self.assertNotEqual(tasks[0]["state"], "failed")
                    app.refresh(explicit=True)
                    return False
                task = tasks[0]["task_id"]
                if app.attachment_history_rows != ((task, "complete"),):
                    app.refresh(explicit=True)
                    return False
                app.attachment_history_button.invoke()
                app.attachment_read.invoke()
            elif stage == 4:
                if not app.attachment_table_read.winfo_viewable():
                    return False
                self.assertEqual(source_reads, [])
                app.compose.insert("1.0", draft)
                choose(app, 3)
            elif stage in (5, 7):
                # Selecting a combobox row and clicking a button are separate
                # gestures. If selecting reflows the tray, the temporarily
                # unmapped button cannot receive a pointer click yet.
                button = app.attachment_table_read
                if not button.winfo_viewable() or button.instate(("disabled",)):
                    return False
                self.assertEqual(len(source_reads), 0 if stage == 5 else 1)
                button.invoke()
                self.assertIn(("attachment-table", owner, task), app.active)
            elif stage == 6:
                receipt(app, 3, "681")
                choose(app, 2)
            else:
                receipt(app, 2, "12")
                payload = {"sheet": "项目", "cell": "B7"}
                if typed:
                    payload.update(field="设备数量", cell_type="number")
                self.assertEqual(source_reads, [
                    (f"/api/tasks/{task}/sources/{index}/cell", payload, True) for index in (2, 1)])
                self.assertEqual(len(app.api.tasks()), 1)
                return True
            stage += 1
            return False

        with patch.object(AssistantAPI, "request", request), patch(
                "server.ask_model", side_effect=AssertionError("offline only")) as model:
            native.OrdinaryMemoryNative().run_app(folder / "ordinary.sqlite", drive, discard_verified_text=True)
            model.assert_not_called()

    def test_same_name_typed_field_at_the_same_address(self):
        with TemporaryDirectory() as folder:
            self.exercise(Path(folder), "逐份列出这三份附件中「设备数量」的原文值", typed=True)

    def test_same_name_numeric_total_at_the_same_address(self):
        with TemporaryDirectory() as folder:
            self.exercise(Path(folder), "这三份附件的设备数量合计是多少？", typed=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
