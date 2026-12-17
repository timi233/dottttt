"""Same-creation-call final custody only; no continuous guard through rename.

The unmodified product releases stage leaf references before its atomic,
no-replace rename; no durable restart identity or arbitrary same-SID defense.
Once the original final guards are pinned and marker verification succeeds,
keep our parallel no-delete anchors past actual Backend teardown. This
disposable fixture does not add an app route or phone authority.
"""
from contextlib import ExitStack
import os
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from evidence.desktop import test_private_workspace_native_first_open as first
import mobile_windows_private_workspace as creation
import test_mobile_windows_owned_sqlite_scope as scope


@unittest.skipUnless(os.name == "nt", "requires actual fixed NTFS")
class SameCallFinalGuard(first._OfflineNewWorkspace, unittest.TestCase):
    setUp = first.NativePublishFirstOpen.setUp

    def capture(self, custody, preopen):
        _, volume, parent_current = custody.enter_context(creation._held_vendor(self.api, self.vendor))
        verify, pair = creation._verify_published, creation._verify_pair
        observed = []

        def same_call(api, slot, ids, marker, sid, published_volume, parent):
            self.assertEqual(slot, self.root)
            self.assertEqual(published_volume, volume)
            self.assertEqual(len(ids), 3)
            self.assertEqual(len(set(ids)), 3)
            self.events.append("same-call verification entered")

            def while_original_final_handles_open(app, lease, received, current):
                # verify() reached its final check with its original
                # no-delete Win32 handles still open. None have closed yet.
                self.assertEqual((app, lease), (self.app, self.lease))
                self.assertIs(received, marker)
                self.assertEqual(len(observed), 0)
                pair(app, lease, received, current)
                # Put our parallel guard in place before those handles are
                # released, not after the creator returns its status string.
                # *_anchors checks named identities, final paths, links, ACL.
                expected = scope._Expected(slot, ids)
                _, identities = custody.enter_context(scope._anchors(slot, expected))
                with preopen(slot) as clean:
                    clean()
                    current()

                def review_runtime():
                    parent_current()
                    identities()

                review_runtime()
                observed.append(_FirstOpenExact(app, review_runtime))
                self.events.append("original verification and final guard overlapped")

            with patch.object(creation, "_verify_pair", while_original_final_handles_open):
                verify(api, slot, ids, marker, sid, published_volume, parent)

        with ExitStack() as patches:
            patches.enter_context(patch.object(creation, "_verify_published", same_call))
            patches.enter_context(patch.object(sqlite3, "connect", self.real_connect))
            status = creation.create_windows_private_workspace(confirmed=True)
        self.events.append(status)
        if status != "created_local_only" or len(observed) != 1:
            for claim in observed:
                claim.retire()
            return None
        return observed[0]

    def test_current_creation_first_open_and_second_open_denied(self):
        self.assertEqual(self._serve_new(self.capture)[0], 8765, self.events)
        self.assertEqual(self.events, ["same-call verification entered",
                                       "original verification and final guard overlapped", "created_local_only"])
        before = self._manifest()
        self.assertEqual(self._serve_new(self.capture), (None, ["capture attempted", "capture denied"]))
        self.assertTrue(before == self._manifest())

    def test_failed_constructor_closes_before_final_guard_leaves(self):
        outcome, _ = self._serve_new(self.capture, fail_workbench=True)
        self.assertIsNone(outcome)
        self.assertEqual(self.events, ["same-call verification entered",
                                       "original verification and final guard overlapped", "created_local_only"])
        self.assertEqual(self._serve_new(self.capture), (None, ["capture attempted", "capture denied"]))

    def test_byte_identical_pair_at_final_path_denied_before_credentials(self):
        original = creation._NativeCreation.publish
        originals = self.vendor / "retained-synthetic-publication"

        def replace_synthetic_publication(api, staged, final):
            self.assertEqual(final, str(self.root))
            original(api, staged, final)
            self.root.rename(originals)
            sid = api.user_sid()
            api.create_directory(final, sid)
            for path in (self.app, self.lease):
                api.close(api.create_file(str(path), sid))
                shutil.copyfile(originals / path.name, path)
                self.assertTrue(path.read_bytes() == (originals / path.name).read_bytes())

        with patch.object(creation._NativeCreation, "publish", replace_synthetic_publication):
            self.assertEqual(self._serve_new(self.capture), (None, ["capture attempted", "capture denied"]))
        self.assertEqual(self.events, ["same-call verification entered", "creation_incomplete"])


_FirstOpenExact = first._FirstOpen  # Exact test-only type, not a substitute policy.
