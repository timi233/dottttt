"""Portable fixture checks, never execution of an installer or a Windows application."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from assistant_store import AssistantStore
from windows.installer_identity import candidate, EXE
from windows.transition_observer import Build, TransitionObserver


class TransitionObserverTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.a = self.build("a", b"installer one", b"payload one")
        self.b = self.build("b", b"installer two", b"payload two")

    def build(self, name, setup, exe):
        root = self.root / name
        (root / "windows").mkdir(parents=True)
        (root / "windows/Dottttt.iss").write_text("AppVersion=0.2.0-dev\n")
        bundle = root / "windows-output/bundle/Dottttt"
        bundle.mkdir(parents=True)
        (root / "windows-output" / EXE).write_bytes(setup)
        (bundle / "Dottttt.exe").write_bytes(exe)
        revision = name * 40
        candidate(root, revision)
        return Build(root, revision, sha256(setup).hexdigest(), sha256(exe).hexdigest())

    def start(self):
        self.probe = TransitionObserver(self.root, self.a, self.b)
        self.probe.app_dir.mkdir()
        self.image = self.probe.app_dir / "Dottttt.exe"
        self.image.write_bytes(b"payload one")
        self.db = self.probe.profile / "Dottttt/data/assistant.sqlite"
        self.db.parent.mkdir(parents=True)
        with closing(AssistantStore(self.db)) as store:
            t = store.new_thread(self.probe.title)
            store.append(t["id"], "user", self.probe.message)
            store.save_memory(self.probe.memory)
        self.probe.observe("A")

    def advance(self):
        self.image.write_bytes(b"payload two")
        with closing(AssistantStore(self.db)) as store:
            return store.save_memory(self.probe.marker)["id"]

    def test_exact_bytes_and_real_store_rows_across_three_ordered_snapshots(self):
        self.start()
        self.advance()
        self.probe.observe("B")
        self.image.write_bytes(b"payload one")
        before = self.db.read_bytes()
        self.probe.observe("A")
        self.assertTrue(self.probe.snapshots_complete)
        self.assertEqual(self.db.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.probe.observe("A")

    def test_different_wrapper_but_same_installed_payload_is_not_a_transition(self):
        repacked = self.build("c", b"different wrapper", b"payload one")
        with self.assertRaisesRegex(ValueError, "distinct"):
            TransitionObserver(self.root, self.a, repacked)

    def test_absent_pin_cannot_fall_back_to_candidate_staging(self):
        from dataclasses import replace
        from unittest.mock import patch
        with patch("windows.transition_observer.candidate") as stage:
            with self.assertRaisesRegex(ValueError, "pins"):
                TransitionObserver(self.root, replace(self.a, installer_sha=None), self.b)
            stage.assert_not_called()

    def test_original_conversation_mutated_in_same_database_is_rejected(self):
        self.start()
        self.advance()
        with closing(AssistantStore(self.db)) as store:
            thread = store.threads()[0]
            store.append(thread["id"], "assistant", "unexpected extra row")
        with self.assertRaisesRegex(ValueError, "original records"):
            self.probe.observe("B")
        self.assertFalse(self.probe.snapshots_complete)

    def test_tampered_pinned_artifact_is_not_accepted(self):
        (self.a.root / "windows-output" / EXE).write_bytes(b"changed after build")
        with self.assertRaises(ValueError):
            TransitionObserver(self.root, self.a, self.b)

    def test_unchanged_installed_bytes_or_wrong_rollback_are_not_proof(self):
        self.start()
        self.advance()
        self.probe.observe("B")
        with self.assertRaisesRegex(ValueError, "installed"):
            self.probe.observe("A")
        self.assertFalse(self.probe.snapshots_complete)

    def test_duplicate_markers_are_not_continuity(self):
        self.start()
        self.advance()
        with closing(AssistantStore(self.db)) as store:
            store.save_memory(self.probe.marker)
        with self.assertRaisesRegex(ValueError, "marker"):
            self.probe.observe("B")
        self.assertFalse(self.probe.snapshots_complete)

    def test_rollback_to_a_copy_of_previous_or_recreated_database_is_rejected(self):
        self.start()
        self.advance()
        self.probe.observe("B")
        self.image.write_bytes(b"payload one")
        renamed = self.db.with_suffix(".old")
        self.db.rename(renamed)
        self.db.write_bytes(renamed.read_bytes())
        with self.assertRaisesRegex(ValueError, "workspace"):
            self.probe.observe("A")

    def test_b_only_marker_must_remain_the_same_record_on_rollback(self):
        self.start()
        marker_id = self.advance()
        self.probe.observe("B")
        self.image.write_bytes(b"payload one")
        with closing(AssistantStore(self.db)) as store:
            store.delete_memory(marker_id)
            store.save_memory(self.probe.marker)
        with self.assertRaisesRegex(ValueError, "marker"):
            self.probe.observe("A")

    def test_journal_is_not_silently_ignored(self):
        self.start()
        self.advance()
        self.db.with_name(self.db.name + "-wal").write_bytes(b"not closed")
        with self.assertRaisesRegex(ValueError, "sidecar"):
            self.probe.observe("B")

    def test_phase_order_is_enforced_even_if_wrong_file_matches(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "order"):
            self.probe.observe("A")
