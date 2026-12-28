"""Click through an existing Word result; task notices alone confer no thread ownership."""
from base64 import b64encode
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.desktop import test_ordinary_memory_native as native
from test_proposal_http import local_app
import test_word_pair_workbench as wp


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"), "private Linux Tk display required")
class NoticeAttachmentReturn(unittest.TestCase):
    def test_restart_two_same_name_notices_only_offer_the_selected_chats_exact_result(self):
        fixture = wp.WordPairWorkbench()
        desktop = native.OrdinaryMemoryNative()
        db = Path(self.enterContext(TemporaryDirectory())) / "fixture.sqlite"
        with local_app(db) as port:
            chats = [fixture.thread(port) for _ in range(2)]
            tasks = {}
            for thread, tag in zip(chats, "ab"):
                rid = tag * 32
                docs = tuple(doc.replace("合成".encode(), ("合成" + tag).encode()) for doc in wp.DOCS)
                task, _ = fixture.batch(port, thread, rid=rid, docs=docs)
                tasks[thread] = task
                for i, doc in enumerate(docs):
                    code, _, _ = fixture.call(port, f"/api/tasks/{task}/files", {
                        "filename": wp.SAME_NAME, "event_id": f"{rid}:{i}", "data": b64encode(doc).decode()})
                    self.assertEqual(code, 200)
                fixture.result(port, task)
                # Newer collecting batch must not win when the notice is clicked.
                fixture.batch(port, thread, rid=tag * 30 + "cc")
        stage = [0]
        opened, writes, reads, revoke = [], [], [], []
        real = AssistantAPI.request

        def observe(api, path, data=None, **kw):
            (writes if data is not None else reads).append(path)
            result = real(api, path, data, **kw)
            if revoke and path == revoke[0] and data is None:
                return {"tasks": []}  # invalidate the completed, thread-scoped projection only
            return result

        def driver(app):
            if not app.snapshot or app.active:
                return False
            frame, _, box, detail = app.panels["alerts"]
            alerts = app.snapshot["alerts"]
            current = app.chat_id
            wanted = tasks[current]
            foreign = next(task for tid, task in tasks.items() if tid != current)
            entry = app._notice_attachment_button

            def select(task, *, repaint=True):
                i, = [i for i, r in enumerate(alerts) if r["task_id"] == task]
                box.selection_clear(0, "end")
                box.selection_set(i)
                if repaint:
                    box.event_generate("<<ListboxSelect>>")
                return i

            if stage[0] == 0:
                self.assertEqual(len(alerts), 2)
                self.assertTrue(all(r["state"] == "unread" and "thread_id" not in r for r in alerts))
                app.compose.insert("1.0", "当前会话未发送的草稿")
                app.tabs.select(frame)
            elif stage[0] == 1:
                # Ordinary task notices have exactly the same body, but
                # the visible task cue must distinguish them before opening.
                self.assertEqual(alerts[0]["text"], alerts[1]["text"])
                ids = [r["task_id"] for r in alerts]
                short_ids = [identifier[:8] for identifier in ids]
                labels = ids if short_ids[0] == short_ids[1] else short_ids
                self.assertEqual(list(box.get(0, "end")), [
                    f"任务 {label}    {r['text'][:56]}" for label, r in zip(labels, alerts)])
                self.assertNotEqual(box.get(0), box.get(1))
                reads.clear()
                select(foreign)
                self.assertEqual(detail.get("1.0", "end-1c"),
                                 f"{alerts[0]['text']}\n\n任务编号：{foreign}")
                self.assertEqual(reads, [])
                self.assertEqual(writes, [])
                self.assertFalse(entry.winfo_manager())
                desktop.click(frame, "打开任务")
                self.assertEqual(opened, [f"http://127.0.0.1:{app.api.port}/#task={foreign}"])
                select(wanted)
                self.assertEqual(detail.get("1.0", "end-1c"),
                                 f"{alerts[0]['text']}\n\n任务编号：{wanted}")
                self.assertTrue(entry.winfo_manager())
                # A queued selection can precede Tk's virtual select event.
                select(foreign, repaint=False)
                reads.clear()
                entry.invoke()
                self.assertEqual(app.tabs.select(), str(frame))
                self.assertFalse(entry.winfo_manager())
                self.assertEqual(reads, [])
                pos = select(wanted)
                # A stale notice identity also cannot route by its visible caption.
                alert = alerts[pos]
                with patch.dict(alert, id="task:" + foreign):
                    entry.invoke()
                    self.assertEqual(app.tabs.select(), str(frame))
                self.assertEqual(reads, [])
                select(wanted)
                self.assertGreater(app.attachment_history_rows.index((wanted, "complete")), 0)
                revoke.append(f"/api/assistant/threads/{current}/task-links")
                desktop.click(frame, "回到本会话查看附件结果")
            elif stage[0] == 2:
                self.assertIsNone(app.attachment_word_context)
                self.assertFalse(any(b.winfo_ismapped() for b in app.attachment_word_buttons))
                self.assertEqual(reads, revoke)
                reads.clear()
                revoke.clear()
                app.tabs.select(frame)
            elif stage[0] == 3:
                select(wanted)
                desktop.click(frame, "回到本会话查看附件结果")
            else:
                self.assertEqual(app.tabs.select(), str(app.chat_tab))
                self.assertEqual(app.attachment_word_context[:2], (current, wanted))
                self.assertIn("两份 Word 已就绪", app.attachment_card.get("1.0", "end-1c"))
                self.assertEqual(app.attachment_history_rows[app.attachment_choice.current()], (wanted, "complete"))
                # HTTP completion can arrive before Tk's idle geometry pass.
                # Check the real mapped controls after native event processing.
                app.root.update_idletasks()
                self.assertTrue(all(b.winfo_ismapped() for b in app.attachment_word_buttons))
                self.assertEqual(app.compose.get("1.0", "end-1c"), "当前会话未发送的草稿")
                self.assertEqual(writes, [])
                self.assertEqual(reads, [f"/api/assistant/threads/{current}/task-links", f"/api/tasks/{wanted}"])
                self.assertTrue(all(r["state"] == "unread" for r in alerts))
                return True
            stage[0] += 1

        with patch.object(AssistantAPI, "request", observe), patch(
                "assistant_desktop.webbrowser.open", side_effect=lambda url, **kw: opened.append(url) or True):
            desktop.run_app(db, driver, discard_verified_text=True)
        with local_app(db) as port:
            self.assertEqual([r["state"] for r in fixture.call(port, "/api/assistant")[1]["alerts"]],
                             ["unread", "unread"])
