"""A previously opened native attachment result remains bound to its sealed batch."""
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

from assistant_desktop import (AssistantAPI, BASE, ChatAttachment, ChatAttachmentBatch,
                               submit_chat_attachments, thread_path)
from evidence.desktop import test_ordinary_memory_native as native

QUESTION = "每份附件的负责人是谁？"
DRAFT = "尚未发送的后续问题，不改动。"


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    original = AssistantAPI.request
    db = folder / "state.sqlite"
    phase = 0
    owners, tasks, writes, reads = [], [], [], []
    armed = False
    captured, release = Event(), Event()
    saved_digest = None
    shown = None
    selection = None

    def request(api, path, data=None, **kw):
        if armed:
            if data is None:
                reads.append(path)
            else:
                writes.append(path)
        result = original(api, path, data, **kw)
        if (armed and mode == "switch" and data is None and path == api.path(tasks[0])
                and result.get("state") == "failed" and not captured.is_set()):
            captured.set()
            case.assertTrue(release.wait(5))
        return result

    def seed(api, owner, field):
        items = []
        for i in range(3):
            raw = f"负责人：{field}{i + 1}".encode()
            items.append(ChatAttachment(str(i), "同名.txt", raw, sha256(raw).hexdigest()))
        return submit_chat_attachments(api, ChatAttachmentBatch(owner, QUESTION, uuid4().hex, tuple(items)), [])[0]

    def pick(app, target):
        ix = next(i for i, row in enumerate(app.thread_rows) if row["id"] == target)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def card(app):
        return app.attachment_card.get("1.0", "end-1c")

    def reading_view(app):
        # Tk's yview end is a function of the actual viewport height, not
        # just its scroll position. Finish pending geometry before measuring
        # and retain the physical top index and its pixel offset as witnesses.
        app.root.update_idletasks()
        w = app.attachment_card
        case.assertTrue(w.winfo_viewable())
        index = w.index("@0,0")
        line = w.dlineinfo(index)
        case.assertIsNotNone(line)
        total = int(w.tk.call(w._w, "count", "-update", "-ypixels", "1.0", "end"))
        first, last = w.yview()
        case.assertGreater(total, 0)
        case.assertTrue(0 < first < last < 1)  # no clamping at the end
        return (w.winfo_width(), w.winfo_height(), index, line[1], total, first, last)

    def damage(task, restore=None):
        with closing(sqlite3.connect(db)) as connection:
            seq, digest = connection.execute("SELECT seq,digest FROM files WHERE batch_id=? ORDER BY seq LIMIT 1",
                                             (task,)).fetchone()
            connection.execute("UPDATE files SET digest=? WHERE seq=?",
                               (restore or "f" * 64, seq))
            connection.commit()
            return digest

    def driver(app):
        nonlocal phase, armed, saved_digest, shown, selection
        if not app.snapshot or (phase not in (4, 5, 8) and app.active):
            return False
        if phase == 0:
            owners[:] = [original(app.api, BASE + "/threads", {"title": "同名会话"})["id"] for _ in range(2)]
            tasks[:] = [seed(app.api, owner, field) for owner, field in zip(owners, ("原批", "另一批"))]
            app.refresh(explicit=True)
        elif phase == 1:
            if any(app.api.task(t)["state"] != "complete" for t in tasks):
                return False
            if app.chat_id != owners[0]:
                if not any(row["id"] == owners[0] for row in app.thread_rows):
                    return False
                pick(app, owners[0])
                return False
            if app.attachment_history_rows != ((tasks[0], "complete"),):
                app.refresh(explicit=True)
                return False
            app.attachment_history_button.invoke()
            app.attachment_read.invoke()
        elif phase == 2:
            shown = card(app)
            case.assertIn("原文核对", shown)
            case.assertIn("原批1", shown)
            case.assertIn("原批3", shown)
            app.compose.insert("1.0", DRAFT)
            # Explicit refresh of an unchanged seal must not rewrite the reading widget.
            app.attachment_card.tag_add("sel", "2.0", "3.0")
            app.attachment_card.yview_moveto(.65)
            selection = (app.attachment_card.tag_ranges("sel"), reading_view(app))
            armed = True
            app.refresh(explicit=True)
        elif phase == 3:
            case.assertEqual(card(app), shown)
            case.assertEqual(app.attachment_card.tag_ranges("sel"), selection[0])
            previous = selection[1]
            current = reading_view(app)
            # Unchanged document wrapping, total line pixels, physical
            # reading position and first yview fraction are required.
            case.assertEqual(current[0], previous[0])
            case.assertEqual(current[2:6], previous[2:6])
            # If the layout expands from two to four visible lines, a
            # larger tail fraction is not scrolling. Require its exact
            # pixel displacement to correspond solely to the height change.
            if current[1] == previous[1]:
                case.assertEqual(current[6], previous[6])
            else:
                case.assertAlmostEqual((current[6] - previous[6]) * current[4],
                                       current[1] - previous[1], delta=1)
            if mode == "healthy":
                case.assertIn(app.api.path(tasks[0]), reads)
                case.assertNotIn(app.api.path(tasks[1]), reads)
                case.assertEqual(writes, [])
                return True
            saved_digest = damage(tasks[0])
            case.assertEqual(original(app.api, app.api.path(tasks[0]))["state"], "failed")
            case.assertEqual(original(app.api, thread_path(owners[0]) + "/task-links")["tasks"][0]["state"], "complete")
            app.refresh(explicit=True)
        elif phase == 4:
            if mode == "switch":
                if not captured.is_set():
                    if not app.active:
                        case.fail("opened result was never revalidated")
                    return False
                pick(app, owners[1])
            else:
                if app.active:
                    return False
                case.assertNotIn("原批1", card(app))
                case.assertIn("未显示", card(app))
                case.assertEqual(app.compose.get("1.0","end-1c"), DRAFT)
                case.assertEqual(writes, [])
                damage(tasks[0], restore=saved_digest)
                # Restoring a seal should not silently re-open the old result.
                app.refresh(explicit=True)
        elif phase == 5:
            if mode == "switch":
                if app.chat_id != owners[1] or app.attachment_history_rows != ((tasks[1],"complete"),):
                    return False
                if not app.attachment_history_open:
                    app.attachment_history_button.invoke()
                app.attachment_read.invoke()
                phase = 8
                return False
            if app.active:
                return False
            case.assertNotIn("原批1", card(app))
            app.attachment_read.invoke()
        elif phase == 6:
            case.assertEqual(card(app), shown)
            case.assertEqual(app.chat_id, owners[0])
            case.assertEqual(app.compose.get("1.0","end-1c"), DRAFT)
            case.assertEqual(writes, [])
            return True
        elif phase == 8:
            # Do not require the held prior visit's GET to finish before opening B.
            if "另一批1" not in card(app):
                return False
            case.assertTrue(captured.is_set())
            case.assertFalse(release.is_set())
            case.assertIn(("attachment-card-check", owners[0], tasks[0]), app.active)
            release.set()
            phase = 9
            return False
        else:
            case.assertIn("另一批1",card(app))
            case.assertNotIn("原批1",card(app))
            case.assertNotIn("未显示",card(app))
            case.assertEqual(app.typed[owners[0]], DRAFT)
            case.assertEqual(writes, [])
            return True
        phase += 1
        return False

    with patch.object(AssistantAPI, "request", request), patch("server.ask_model", side_effect=AssertionError):
        try:
            case.run_app(db, driver, discard_verified_text=True)
        finally:
            release.set()


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
                     "private native display and isolated service required")
class NativeAttachmentCardRefresh(unittest.TestCase):
    def check(self, mode):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable,"-B",__file__,"--fixture",directory,mode],
                                    text=True,capture_output=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3000:])

    def test_stale_visible_result_retires_and_restore_starts_with_explicit_read(self):
        self.check("damage")

    def test_healthy_read_leaves_visible_text_scroll_and_selection_unchanged(self):
        self.check("healthy")

    def test_old_validation_does_not_retire_the_next_same_title_threads_result(self):
        self.check("switch")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main()
