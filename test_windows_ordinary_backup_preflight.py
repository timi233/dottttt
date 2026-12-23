"""No user profile, recovery, network or hosted job. Synthetic acceptance only."""
from contextlib import closing, contextmanager
from dataclasses import asdict
import os
from pathlib import Path
import ctypes as C
from types import SimpleNamespace
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from evidence.desktop import test_windows_ordinary_fresh_storage as store_fixture
import windows_ordinary_backup_preflight as preflight
from windows_ordinary_fresh_storage import _ordinary_stores


class ReadOnlySelection(unittest.TestCase):
    def setUp(self):
        self.profile = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.vendor = self.profile / 'Dottttt'
        self.source = self.profile / 'disposable' / 'fixture.sqlite'
        self.source.parent.mkdir()
        self.leaf = 'backup-test'
        self.selected = self.vendor / self.leaf
        self.selected.mkdir(parents=True)
        self.main = self.selected / 'assistant.sqlite'
        with _ordinary_stores(self.source, lambda: None) as (w, assistant, _actions):
            for ident, message in [('a', 'private synthetic first'), ('b', 'private synthetic second')]:
                w.db.execute('INSERT INTO assistant_threads VALUES(?,?,?)', (ident, 'same title', 'synthetic'))
                w.db.execute('INSERT INTO assistant_messages(id,thread_id,role,text,created_at) VALUES(?,?,?,?,?)',
                             (ident, ident, 'user', message, 'synthetic'))
            with closing(sqlite3.connect(self.main)) as copy:
                w.db.backup(copy)
        self.sid = store_fixture._SID

    def check(self, image=None):
        return preflight._check_image(self.main.read_bytes() if image is None else image, lambda: None)

    def test_frozen_schema_of_real_producer_and_redacted_aggregate(self):
        self.assertEqual(asdict(self.check()), {'conversations': 2, 'messages': 2})

    def test_previous_backup_is_still_readable_but_same_name_inexact_table_is_not(self):
        before = self.main.read_bytes()
        self.assertEqual(asdict(self.check(before)), {'conversations': 2, 'messages': 2})
        with closing(sqlite3.connect(':memory:')) as db:
            from windows_ordinary_backup_schema import V1, V2, V3
            db.deserialize(before)
            self.assertEqual(preflight._schema(db), V3)
            # Dropping just the V2 Word table from a V3 producer never existed as an official schema.
            db.execute('DROP TABLE workbench_word_pairs')
            with self.assertRaisesRegex(ValueError, 'unsupported ordinary schema'):
                self.check(db.serialize())
            db.deserialize(before)
            db.execute('DROP TABLE assistant_native_turn_origins')
            self.assertEqual(preflight._schema(db), V2)
            self.assertEqual(asdict(self.check(db.serialize())), {'conversations': 2, 'messages': 2})
            db.execute('DROP TABLE workbench_word_pairs')
            self.assertEqual(preflight._schema(db), V1)
            self.assertEqual(asdict(self.check(db.serialize())), {'conversations': 2, 'messages': 2})
            db.execute('CREATE TABLE workbench_word_pairs(task_id TEXT PRIMARY KEY, first BLOB)')
            with self.assertRaises(ValueError):
                self.check(db.serialize())

    def test_exact_schema_not_just_table_names(self):
        with closing(sqlite3.connect(self.main)) as db:
            db.execute('CREATE INDEX additional_local_index ON assistant_threads(title)')
        with self.assertRaises(ValueError):
            self.check()

    def test_newer_format_marker_not_silently_adopted(self):
        with closing(sqlite3.connect(self.main)) as db:
            db.execute('PRAGMA user_version=1')
        with self.assertRaises(ValueError):
            self.check()

    def test_full_schema_does_not_excuse_nonempty_excluded_table(self):
        with closing(sqlite3.connect(self.main)) as db:
            db.execute("INSERT INTO workbench_feishu_jobs(id,scope) VALUES ('ignored','synthetic-local-route')")
            db.commit()
        with self.assertRaises(ValueError):
            self.check()

    def test_dangling_reference_not_verified(self):
        with closing(sqlite3.connect(self.main)) as db:
            db.execute("UPDATE assistant_messages SET thread_id='not-a-thread'")
            db.commit()
        with self.assertRaises(ValueError):
            self.check()

    def test_incomplete_trailing_or_nonrollback_image_rejected(self):
        raw = self.main.read_bytes()
        for image in [b'', raw[:100], raw + b'additional', raw[:18] + b'\x02\x02' + raw[20:]]:
            with self.subTest(size=len(image)), self.assertRaises((ValueError, sqlite3.Error)):
                self.check(image)

    def test_no_closeover_or_returned_authority_with_deadline(self):
        with self.assertRaises(TimeoutError):
            preflight._check_image(self.main.read_bytes(), lambda: (_ for _ in ()).throw(TimeoutError()))

    def test_explicit_real_local_selection_before_native_calls(self):
        with patch.object(preflight, '_local_vendor', side_effect=AssertionError('unexpected profile read')):
            for name, confirmed in [('data', True), ('backup-new', False), ('backup-new', 1),
                                    ('../backup-a', True), ('C:\\data\\backup-a', True), (None, True)]:
                self.assertIsNone(preflight.inspect_selected_ordinary_backup(name, confirmed=confirmed))
            if os.name != 'nt':
                self.assertIsNone(preflight.inspect_selected_ordinary_backup('backup-a', confirmed=True))

    def test_native_open_only_read_shared_no_write_no_create(self):
        native = preflight._BackupReader.__new__(preflight._BackupReader)
        native._open = Mock(return_value=123)
        self.assertEqual(native.open_selected('selected'), 123)
        native._open.assert_called_once_with('selected', 0x80020000, 1, None, 3, 0x00200000, None)

    @contextmanager
    def mounted(self):
        if os.name == 'nt':
            self.skipTest('POSIX fd stand-in is not an NTFS custody test')
        ops = store_fixture._PortableOperations()
        api = Mock(wraps=ops)
        api.open_selected = Mock(side_effect=ops.open_app)
        api.read_image = Mock(side_effect=lambda h, budget: os.read(h, preflight._MAX_BYTES + 1))

        @contextmanager
        def anchor(_api, path, **kwargs):
            self.assertIn(path, [self.profile, self.vendor])
            self.assertEqual(kwargs, {'checked_close': True, 'create_right': 4})
            yield self.sid, path.stat().st_dev, lambda: None

        with patch.object(preflight, '_local_shape'), patch.object(preflight, '_held_creation_parent', anchor), \
                patch.object(preflight, '_held_vendor', anchor):
            yield api, ops
        self.assertFalse(ops.paths)

    def test_held_identity_until_after_validation_no_disk_sql_or_content_release(self):
        before = (self.main.read_bytes(), self.main.stat().st_ino, self.main.stat().st_mtime_ns)
        check = preflight._check_image
        connect = sqlite3.connect
        observed = []
        with self.mounted() as (api, ops):
            def inspect(image, budget):
                self.assertEqual(set(ops.paths.values()), {self.selected, self.main})
                observed.append('both held')
                return check(image, budget)

            def only_memory(path, *args, **kwargs):
                self.assertEqual(path, ':memory:')
                return connect(path, *args, **kwargs)

            with patch.object(preflight, '_check_image', side_effect=inspect), \
                    patch.object(sqlite3, 'connect', side_effect=only_memory):
                self.assertEqual(asdict(preflight._selected(api, self.vendor, self.leaf)),
                                 {'conversations': 2, 'messages': 2})
            api.open_selected.assert_called_once_with(str(self.main))
            self.assertEqual(observed, ['both held'])
        self.assertEqual(list(self.selected.iterdir()), [self.main])
        self.assertEqual(before, (self.main.read_bytes(), self.main.stat().st_ino, self.main.stat().st_mtime_ns))

    def test_unexpected_companion_never_read_or_removed(self):
        unexpected = self.selected / 'assistant.sqlite-wal'
        unexpected.write_bytes(b'synthetic companion')
        with self.mounted() as (api, _):
            with self.assertRaises(ValueError):
                preflight._selected(api, self.vendor, self.leaf)
            api.open_selected.assert_not_called()
        self.assertEqual(unexpected.read_bytes(), b'synthetic companion')

    def test_wrong_acl_aborts_before_any_content_read(self):
        with self.mounted() as (api, _):
            api.sddl.return_value = ''
            with self.assertRaises(ValueError):
                preflight._selected(api, self.vendor, self.leaf)
            api.read_image.assert_not_called()

    def test_extra_hard_link_refused_without_read(self):
        os.link(self.main, self.profile / 'synthetic-link')
        with self.mounted() as (api, _):
            with self.assertRaises(ValueError):
                preflight._selected(api, self.vendor, self.leaf)
            api.read_image.assert_not_called()

    def test_no_selection_when_candidate_missing_and_nothing_created(self):
        with self.mounted() as (api, _):
            with self.assertRaises(FileNotFoundError):
                preflight._selected(api, self.vendor, 'backup-not-present')
            api.read_image.assert_not_called()
        self.assertEqual(list(self.vendor.iterdir()), [self.selected])

    def test_companion_appearing_after_read_invalidates_summary(self):
        extra = self.selected / 'unexpected'
        with self.mounted() as (api, _):
            def read_and_change(handle, budget):
                raw = os.read(handle, preflight._MAX_BYTES + 1)
                extra.touch()
                return raw
            api.read_image.side_effect = read_and_change
            with self.assertRaises(ValueError), \
                    patch.object(preflight, '_check_image', side_effect=AssertionError('not reached')):
                preflight._selected(api, self.vendor, self.leaf)

    def test_held_handle_identity_final_recheck_disagrees(self):
        check = preflight._check_image
        with self.mounted() as (api, ops):
            def change_after_check(image, budget):
                result = check(image, budget)
                real = ops.identity
                api.identity.side_effect = lambda h: ((real(h)[0], 42) if ops.paths[h] == self.main else real(h))
                return result
            with patch.object(preflight, '_check_image', side_effect=change_after_check), self.assertRaises(ValueError):
                preflight._selected(api, self.vendor, self.leaf)

    def test_public_selection_reads_only_requested_sibling(self):
        other = self.vendor / 'backup-other'
        other.mkdir()
        (other / 'no-consent').write_bytes(b'synthetic decoy')
        with self.mounted() as (api, _), patch.object(preflight, 'os', SimpleNamespace(name='nt', scandir=os.scandir)), \
                patch.object(preflight, '_local_vendor', return_value=self.vendor), \
                patch.object(preflight, '_BackupReader', return_value=api):
            self.assertEqual(asdict(preflight.inspect_selected_ordinary_backup(self.leaf, confirmed=True)),
                             {'conversations': 2, 'messages': 2})
            api.open_selected.assert_called_once_with(str(self.main))

    def native_reader(self, raw, *, size=None, short=False):
        native = preflight._BackupReader.__new__(preflight._BackupReader)
        reads = []

        def info(h, output):
            self.assertEqual(h, 101)
            output._obj.size_high, output._obj.size_low = divmod(len(raw) if size is None else size, 2**32)
            return True

        def read(h, buf, want, output, _unused):
            self.assertEqual(h, 101)
            start = sum(reads)
            read = len(raw[start:start + want]) - int(short and bool(reads))
            C.memmove(buf, raw[start:start + read], read)
            output._obj.value = read
            reads.append(read)
            return True

        native._info, native._read = info, read
        return native, reads

    def test_native_read_uses_held_handle_for_header_and_bounded_chunks(self):
        image = self.main.read_bytes() + bytes(2 * 1024 * 1024)
        native, reads = self.native_reader(image)
        self.assertEqual(native.read_image(101, lambda: None), image)
        self.assertEqual(reads[:3], [100, 1024 * 1024, 1024 * 1024])
        self.assertEqual(sum(reads), len(image))

    def test_native_read_refuses_oversize_before_and_partial_during_read(self):
        native, reads = self.native_reader(b'', size=preflight._MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            native.read_image(101, lambda: None)
        self.assertEqual(reads, [])
        native, reads = self.native_reader(self.main.read_bytes(), short=True)
        with self.assertRaises(ValueError):
            native.read_image(101, lambda: None)
        self.assertEqual(reads[0], 100)
