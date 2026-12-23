"""Disk-only, selection-only tests on fresh isolated POSIX directories."""
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
from threading import Barrier, Thread
import unittest
from unittest.mock import patch

from desktop_local_model_settings import (LocalModelPreferences, NativeTextEndpoint,
    NativeTextEndpointProfile, choose_model_launch, preview_model_setting)


@unittest.skipUnless(os.name == "posix", "private ordinary Unix desktop")
class NativeTextEndpointProfileTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = self.data / "sample.sqlite"
        self.db.write_bytes(b"private synthetic DB bytes; do not read or mutate")
        self.live = True
        self.profile = self.adapter()
        self.folder = self.data / "native-text-endpoint"
        self.leaf = self.folder / ("selection-v1-" + hashlib.sha256(os.fsencode(self.db.name)).hexdigest() + ".json")
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("selection made a connection")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("selection resolved a host")))

    def adapter(self, *, db=None, port=33519):
        return NativeTextEndpointProfile(self.data, workspace_db=self.db if db is None else db, assistant_port=port,
                                         alive=lambda: self.live)

    def put(self, name="fixture:alpha", port=10117, *, checked=None):
        return self.profile.save(name, port, checked=checked or self.profile.load(), confirmed=True)

    def test_explicit_save_reopen_clear_no_credential_no_authority(self):
        missing = self.profile.load()
        self.assertEqual((missing.status, missing.selection), ("missing", None))
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.profile.clear(checked=missing, confirmed=True), missing)
        self.assertFalse(self.folder.exists())
        with self.assertRaises(ValueError):
            self.profile.save("fixture", 10117, checked=missing, confirmed=1)
        self.assertFalse(self.folder.exists())
        saved = self.put(checked=missing)
        self.assertEqual((saved.status, saved.selection), ("saved", NativeTextEndpoint("fixture:alpha", 10117)))
        self.assertEqual(json.loads(self.leaf.read_bytes()), {"version": 1, "model": "fixture:alpha", "port": 10117})
        self.assertEqual(self.leaf.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        other = self.adapter()
        reopened = other.load()
        self.assertEqual((reopened.selection, reopened.revision), (saved.selection, saved.revision))
        self.assertEqual(other.clear(checked=reopened, confirmed=True).status, "cleared")
        self.assertEqual(json.loads(self.leaf.read_bytes()), {"version": 1})
        self.assertEqual(self.profile.load().selection, None)
        self.assertEqual(self.db.read_bytes(), b"private synthetic DB bytes; do not read or mutate")

    def test_other_settings_and_other_workspace_name_are_independent(self):
        prefs = LocalModelPreferences(self.data)
        global_model = preview_model_setting(enabled=True, name="other/attachment-only", port="18216",
                                             assistant_port=33519, attachment_review_mode="gbnf")
        prefs.save(global_model, checked=prefs.load(), confirmed=True)
        path = self.data / "model-preferences" / "startup-v1.json"
        previous = path.read_bytes()
        self.assertEqual(self.profile.load().status, "missing")
        self.put()
        self.assertEqual(path.read_bytes(), previous)
        alternative = self.data / "separate.sqlite"; alternative.touch(mode=0o600)
        second = self.adapter(db=alternative)
        self.assertEqual(second.load().status, "missing")
        second.save("separate", "18302", checked=second.load(), confirmed=True)
        self.assertEqual(self.profile.load().selection.name, "fixture:alpha")
        self.assertEqual(choose_model_launch(prefs, assistant_port=33519, cli_model=None, cli_url=None).name,
                         "other/attachment-only")
        prefs.save(None, checked=prefs.load(), confirmed=True)
        self.assertEqual(self.profile.load().selection.name, "fixture:alpha")
        self.assertIsNone(choose_model_launch(prefs, assistant_port=33519, cli_model=None, cli_url=None).name)

    def test_stale_rev_conflict_ABA_deleted_same_content_or_wrong_owner(self):
        first = self.put()
        second = self.adapter()
        second.save("fixture:beta", 17422, checked=second.load(), confirmed=True)
        second.save(first.selection.name, first.selection.port, checked=second.load(), confirmed=True)
        with self.assertRaises(ValueError):
            self.profile.clear(checked=first, confirmed=True)
        latest = self.profile.load()
        with self.assertRaises(ValueError):
            second.clear(checked=latest, confirmed=True)
        keep = self.leaf.with_name("old-choice")
        self.leaf.rename(keep); self.leaf.write_bytes(keep.read_bytes()); self.leaf.chmod(0o600)
        with self.assertRaises(ValueError):
            self.put("other", checked=latest)
        latest = self.profile.load()
        self.leaf.unlink()
        with self.assertRaises(ValueError):
            self.put("other", checked=latest)
        self.assertFalse(self.leaf.exists())

    def test_concurrent_normal_editors_cannot_both_overwrite_same_snapshot(self):
        self.put()
        editors, barrier, outcomes = [self.adapter(), self.adapter()], Barrier(2), []
        checks = [editor.load() for editor in editors]
        def write(index):
            try:
                barrier.wait(3)
                editors[index].save("v" + str(index), 25491, checked=checks[index], confirmed=True)
                outcomes.append(index)
            except ValueError:
                pass
        workers = [Thread(target=write, args=(i,)) for i in range(2)]
        for w in workers: w.start()
        for w in workers: w.join(4)
        self.assertFalse(any(w.is_alive() for w in workers))
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(self.profile.load().selection.name, "v" + str(outcomes[0]))

    def test_corrupt_unknown_mode_and_unavailable_permissions_are_never_overwritten(self):
        self.put()
        for raw in (b"{}", b"x", b"x"*513, b'{"version":1,"version":1}',
                    b'{"version":1,"mode":"local","model":"a","port":12}',
                    b'{"version":1,"model":"a","port":true}', b'{"version":2}',
                    b'{"version":1,"model":"fixture/sk-test-not-a-key","port":123}',
                    b'{"version":1,"model":"b","port":1,"send":true}'):
            with self.subTest(raw=raw):
                self.leaf.write_bytes(raw)
                check = self.profile.load()
                self.assertEqual(check.status, "invalid")
                with self.assertRaises(ValueError): self.profile.clear(checked=check, confirmed=True)
                self.assertEqual(self.leaf.read_bytes(), raw)
        self.leaf.chmod(0o644)
        self.assertEqual(self.profile.load().status, "unavailable")
        self.leaf.chmod(0o600); self.folder.chmod(0o755)
        self.assertEqual(self.profile.load().status, "unavailable")
        self.folder.chmod(0o700); self.data.chmod(0o755)
        try:
            self.assertEqual(self.profile.load().status, "unavailable")
        finally:
            self.data.chmod(0o700)

    def test_folder_and_leaf_symlinks_hardlinks_fifo_are_not_read_or_changed(self):
        correct = self.put()
        other = self.data / "test-destination"
        other.write_bytes(b"other synthetic bytes"); other.chmod(0o600)
        self.leaf.unlink()
        for kind in ("symlink", "hardlink", "fifo", "directory"):
            with self.subTest(kind=kind):
                if kind == "symlink": self.leaf.symlink_to(other)
                elif kind == "hardlink": os.link(other, self.leaf)
                elif kind == "fifo": os.mkfifo(self.leaf, 0o600)
                else: self.leaf.mkdir(mode=0o700)
                self.assertEqual(self.profile.load().status, "unavailable")
                with self.assertRaises(ValueError): self.put(checked=correct)
                self.assertEqual(other.read_bytes(), b"other synthetic bytes")
                self.leaf.rmdir() if kind == "directory" else self.leaf.unlink()
        moved = self.data / "moved"; self.folder.rename(moved); self.folder.symlink_to(moved, target_is_directory=True)
        self.assertEqual(self.profile.load().status, "unavailable")
        with self.assertRaises(ValueError): self.put(checked=correct)

    def test_missing_workspace_cancel_or_invalid_endpoint_cannot_create_anything(self):
        check = self.profile.load()
        for name, port in (("https://bad", 12), ("alias/hf_example", 12), ("fake", 33519),
                           ("fake", True), ("fake", "012"), ("org/model:ghp_example", 22)):
            with self.assertRaises(ValueError):
                self.put(name, port, checked=check)
        self.live = False
        self.assertEqual(self.profile.load().status, "unavailable")
        with self.assertRaises(ValueError): self.put(checked=check)
        self.assertFalse(self.folder.exists())

    def test_selection_conflicting_with_new_runtime_port_can_be_cleared_not_used(self):
        saved = self.put()
        conflicting = self.adapter(port=saved.selection.port)
        read = conflicting.load()
        self.assertEqual(read.selection, saved.selection)
        with self.assertRaises(ValueError):
            conflicting.save(read.selection.name, read.selection.port, checked=read, confirmed=True)
        self.assertEqual(conflicting.clear(checked=read, confirmed=True).status, "cleared")
