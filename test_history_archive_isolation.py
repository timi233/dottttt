"""An owner's read-only display copy is not backup/recovery or model authority."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import stat
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from ordinary_native_text_owner import NativeTextOwner, NativeWorkspacePin
from windows_ordinary_fresh_storage import _ordinary_stores
from windows_ordinary_backup_preflight import _check_image
from mobile_model_context import SelectedPriorUserText, TrustedTurnSelection, read_mobile_model_context
from hashlib import sha256


@unittest.skipUnless(sys.platform == "linux", "Linux private local filesystem required")
class HistoryArchiveIsolation(unittest.TestCase):
    def test_real_completed_native_turn_remains_local_after_viewer_roundtrip(self):
        import ordinary_history_archive as archive
        from ordinary_history_snapshot import NativeHistorySnapshotSource

        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        source_dir, exports = base / "source", base / "exports"
        for d in (source_dir, exports):
            d.mkdir(mode=0o700)
        dbpath, file = source_dir / "assistant.sqlite", exports / "picked.json"
        dbpath.touch(mode=0o600)
        pin = self.enterContext(closing(NativeWorkspacePin(dbpath)))
        _, store, _ = self.enterContext(_ordinary_stores(dbpath, lambda: None))
        store._ordinary_native_text_pin = pin
        owner = self.enterContext(closing(NativeTextOwner(dbpath, store, service_port=8765, alive=lambda: True)))
        title = "同名记录"
        a, b = [store.new_thread(title)["id"] for _ in range(2)]
        memory = "SYNTHETIC-MEMORY-NEVER-ON-DISK-EXPORT"
        sibling = "PRIVATE-SYNTHETIC-SECOND-CHAT"
        store.save_memory(memory)
        store.append(b, "user", sibling)
        op, binding = str(uuid4()), b'payload-side-authority-test-only'
        self.assertEqual(len(binding), 32)
        question = "示例：下次看见这句话就设一个提醒。只记录原文。"
        answer = '第一行\n{"kind":"reminder","data":"inactive"}\n第二行'
        store.begin_native_model_turn(a, op, question, origin_binding=binding)
        claim = store.claim_native_model_turn(a, op, origin_binding=binding)
        self.assertEqual(store.complete_native_model_turn(a, op, claim["attempt_id"], answer,
                         origin_binding=binding)["state"], "complete")
        rows = store.history(a)
        visible = tuple((row["role"], row["text"]) for row in rows)
        chosen = [a, 7, title, visible]
        source = self.enterContext(closing(NativeHistorySnapshotSource(owner, selected=lambda: tuple(chosen))))
        before_db = dbpath.read_bytes()
        before_writes = store._db.total_changes
        with (patch("socket.socket", side_effect=AssertionError("archive opened a network socket")),
              patch.object(store, "memory", side_effect=AssertionError("archive read global memory"))):
            snap = source.capture()
            self.assertIsNotNone(snap)
            self.assertTrue(source.current(snap))
            self.assertEqual(snap.title, title)
            self.assertEqual(snap.messages, visible)
            archive.write_archive(file, archive.encode_history(snap.title, snap.messages))
            self.assertEqual(archive.read_archive(file), (title, visible))
        # The owner can accidentally pick the workspace in either native picker.
        # It is neither an archive to read nor an eligible destination to replace.
        with self.assertRaises((ValueError, OSError)):
            archive.read_archive(dbpath)
        with self.assertRaises((ValueError, OSError)):
            archive.write_archive(dbpath, file.read_bytes())
        same = exports / "old-name.json"
        os.link(file, same)
        with self.assertRaises((ValueError, OSError)):
            archive.read_archive(same)
        same.unlink()
        self.assertEqual(archive.read_archive(file), (title, visible))
        self.assertEqual(store._db.total_changes, before_writes)
        self.assertEqual(dbpath.read_bytes(), before_db)
        self.assertEqual(stat.S_IMODE(file.lstat().st_mode), 0o600)
        doc = json.loads(file.read_bytes())
        self.assertEqual(doc, {"format":"dottttt-chat-history", "version":1, "title":title,
                              "messages":[{"role":role, "text":text} for role,text in visible]})
        for sentinel in (a, b, rows[0]["id"], rows[1]["id"], op, claim["attempt_id"],
                         binding.decode(), binding.hex(), sibling, memory):
            self.assertNotIn(sentinel, file.read_bytes().decode())
        # Neither an exported transcript nor a valid but native-bound original
        # becomes an acceptable workspace backup.
        for image in (file.read_bytes(), before_db):
            with self.assertRaises(ValueError):
                _check_image(image, lambda: None)
        self.assertEqual(store.model_history(a), [])
        self.assertFalse(store.turn_status(a, op)["retryable"])
        # Even an explicitly selected prior user message is unavailable to the
        # later phone-model context, despite having been displayed in an archive.
        mobile, mb = str(uuid4()), b'M'*32
        store.begin_mobile_model_turn(a, mobile, "phone current", origin_binding=mb)
        token = store.claim_mobile_model_turn(a, mobile, origin_binding=mb, expected_attempts=0)["attempt_id"]
        digest = lambda text: sha256(text.encode()).hexdigest()
        choice = TrustedTurnSelection(a, mobile, token, digest("phone current"),
                  (SelectedPriorUserText(rows[0]["id"], digest(question)),))
        self.assertIsNone(read_mobile_model_context(store, choice, enabled=True))
