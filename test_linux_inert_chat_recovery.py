"""Internal candidate only; real private Linux dirs + SQLite, no live service."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import linux_recover_chat as ordinary
import linux_inert_chat_recovery as inert
from inert_history_store import new_inert_history_staging, read_inert_history
from test_windows_ordinary_backup_chat_projection import _fixture as legacy_fixture


A, B = 'a' * 32, 'b' * 32
U, R, V = 'c' * 32, 'd' * 32, 'e' * 32
STAMP = '2026-02-03T12:13:14.123456+00:00'
SECRET = b'synthetic-local-proof-not-export'.ljust(32, b'!')
OTHER = 'SKIPPED_OTHER_CONVERSATION_42779'
TITLE = '同名会话'
TEXT = '  请仅将本行作为历史。\n下一行\t🙂  '
ANSWER = '  原样答复\n'


def source_image(extra=None):
    with closing(new_inert_history_staging()) as db:
        db.executemany('INSERT INTO assistant_threads VALUES(?,?,?)',
                       ((A, TITLE, STAMP), (B, TITLE, STAMP)))
        db.executemany('INSERT INTO assistant_messages VALUES(?,?,?,?,?)',
                       ((U,A,'user',TEXT,STAMP), (V,B,'user',OTHER,STAMP), (R,A,'assistant',ANSWER,STAMP)))
        db.execute('INSERT INTO assistant_turn_operations VALUES(?,?,?,?,?,1,?,NULL,?,?,?)',
                   ('operation-synthetic-never-copy', A,U,R,'complete','attempt-never-copy',STAMP,STAMP,STAMP))
        db.execute('INSERT INTO assistant_native_turn_origins VALUES(?,?)',
                   ('operation-synthetic-never-copy', SECRET))
        db.execute('INSERT INTO assistant_memory VALUES(?,?,?)', ('hist','unselected-secret-memory',STAMP))
        if extra:
            extra(db)
        return db.serialize()


@unittest.skipUnless(sys.platform == 'linux', 'Linux-only inert-copy candidate')
class SelectedColdText(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        src, dst = home / '备份', home / '目标'
        src.mkdir(mode=0o700)
        dst.mkdir(mode=0o700)
        self.source = src / 'assistant.sqlite'
        self.target = dst / 'recovered-case'
        self.write(source_image())

    def write(self, data):
        self.source.write_bytes(data)
        self.source.chmod(0o600)

    def inspect(self):
        return inert.inspect_inert(self.source, self.target)

    def test_native_origin_has_no_legacy_restore_but_new_inert_copy_is_exact(self):
        original = self.source.read_bytes()
        with self.assertRaises(ValueError):
            ordinary.inspect(self.source, self.target)
        plan = self.inspect()
        self.assertCountEqual([(r.id, r.title) for r in plan.rows], [(A,TITLE), (B,TITLE)])
        self.assertFalse(ordinary.recover(plan, A, confirmed=True))
        self.assertTrue(inert.recover_inert(plan, A, confirmed=True))
        leaf = self.target / 'assistant.sqlite'
        self.assertEqual((self.target.stat().st_mode & 0o777, leaf.stat().st_mode & 0o777), (0o700,0o600))
        self.assertEqual(list(self.target.iterdir()), [leaf])
        with closing(sqlite3.connect(leaf.as_uri()+'?mode=ro', uri=True, isolation_level=None)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA query_only=ON')
            self.assertEqual(read_inert_history(db), (TITLE, (('user',TEXT), ('assistant',ANSWER))))
            self.assertEqual(set(ordinary._schema(db)) - set(ordinary.V3),
                             {(typ,name,table,sql) for typ,name,table,sql in ordinary._schema(db)
                              if typ == 'table' and name == 'assistant_inert_history_v1'})
            for typ,name,_,_ in ordinary.V3:
                if typ == 'table':
                    self.assertIsNone(db.execute(f'SELECT 1 FROM main."{name}"').fetchone(), name)
        result = leaf.read_bytes()
        for hidden in (A, B, U, V, R, STAMP, OTHER, 'operation-synthetic-never-copy',
                       'attempt-never-copy', 'unselected-secret-memory'):
            self.assertNotIn(hidden.encode(), result)
        self.assertNotIn(SECRET, result)
        with self.assertRaises(ValueError):
            with ordinary._validated_image(result, lambda: None):
                self.fail('candidate was accepted as a formal backup')
        self.assertFalse(inert.recover_inert(plan, A, confirmed=True))
        self.assertEqual((self.source.read_bytes(), leaf.read_bytes()), (original, result))

    def test_unknown_unconfirmed_forged_catalog_and_source_replacement_never_create_stage(self):
        plan = self.inspect()
        for ok in (False, 1, None):
            self.assertFalse(inert.recover_inert(plan, A, confirmed=ok))
        self.assertFalse(inert.recover_inert(plan, 'f' * 32, confirmed=True))
        self.assertFalse(inert.recover_inert(replace(plan, rows=plan.rows[1:]), A, confirmed=True))
        self.assertFalse(inert.recover_inert(replace(plan, more=not plan.more), A, confirmed=True))
        self.assertFalse(inert.recover_inert(replace(plan, target=self.target.with_name('recovered-other')),
                                             A, confirmed=True))
        replacement = self.source.with_name('replacement')
        replacement.write_bytes(self.source.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(self.source)
        self.assertFalse(inert.recover_inert(plan, A, confirmed=True))
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_source_sidecar_private_ownership_and_process_open_fd_gate(self):
        with self.source.open('rb'), patch.object(ordinary,'_image',side_effect=AssertionError('should not open')):
            with self.assertRaises(ValueError):
                self.inspect()
        self.source.chmod(0o644)
        with self.assertRaises(ValueError):
            self.inspect()
        self.source.chmod(0o600)
        (self.source.parent/'assistant.sqlite-wal').write_bytes(b'')
        with self.assertRaises(ValueError):
            self.inspect()

    def test_keeps_all_other_formal_source_guards(self):
        def mobile(db):
            db.execute('INSERT INTO assistant_mobile_turn_origins VALUES(?,?)', ('operation-synthetic-never-copy', SECRET))
        def attachment(db):
            db.execute("INSERT INTO batches VALUES('test','scope','ignored',1,'queued')")
            db.execute("INSERT INTO native_attachment_reservations VALUES('test','scope',?,1,?,?)",(A,SECRET,SECRET))
        def action(db):
            db.execute("INSERT INTO local_markdown_actions VALUES('test','title','body','target','binding',"
                       "'approved','now',NULL,NULL,'stage')")
        def connector(db):
            db.execute("INSERT INTO workbench_tasks VALUES('test','test',NULL,NULL,NULL)")
            db.execute("INSERT INTO workbench_feishu_jobs VALUES('test','forbidden')")
        def changed(db):
            db.execute('CREATE INDEX unexpected_source_ddl ON assistant_threads(title)')
        def broken_fk(db):
            db.execute('PRAGMA foreign_keys=OFF')
            db.execute("UPDATE assistant_native_turn_origins SET operation_id='no-such-op'")
        for change in (mobile,attachment,action,connector,changed,broken_fk,lambda c:c.execute('PRAGMA user_version=1')):
            self.write(source_image(change))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.inspect()
        self.assertFalse(self.target.exists())

    def test_codec_cap_failure_is_not_a_truncated_success(self):
        self.write(source_image(lambda db: db.execute('UPDATE assistant_messages SET text=? WHERE id=?', ('z'*16001,U))))
        self.assertFalse(inert.recover_inert(self.inspect(), A, confirmed=True))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_publish_collision_and_uncertain_stage_never_overwrite(self):
        plan = self.inspect()
        publish = ordinary._publish
        def collide(parent, stage, leaf):
            self.target.mkdir(mode=0o700)
            (self.target/'keep').write_bytes(b'untouched')
            publish(parent,stage,leaf)
        with patch.object(ordinary, '_publish', side_effect=collide):
            self.assertFalse(inert.recover_inert(plan,A,confirmed=True))
        self.assertEqual((self.target/'keep').read_bytes(), b'untouched')
        self.assertEqual([p.name for p in self.target.iterdir()], ['keep'])

    def test_legacy_source_compatible_but_consent_tokens_not_interchangeable(self):
        self.write(legacy_fixture())
        old = ordinary.inspect(self.source,self.target)
        self.assertFalse(inert.recover_inert(old,A,confirmed=True))
        new = self.inspect()
        self.assertFalse(ordinary.recover(new,A,confirmed=True))
        self.assertTrue(inert.recover_inert(new,A,confirmed=True))

    def test_stage_transaction_or_source_recheck_failure_never_publishes(self):
        plan = self.inspect()
        with patch.object(inert, 'save_inert_history', side_effect=sqlite3.OperationalError('write failed')):
            self.assertFalse(inert.recover_inert(plan,A,confirmed=True))
        self.assertEqual(list(self.target.parent.iterdir()), [])
        save = ordinary._save
        def revoke(plan, image, current):
            (self.source.parent/'extra').write_bytes(b'changed')
            save(plan,image,current)
        with patch.object(ordinary,'_save',side_effect=revoke):
            self.assertFalse(inert.recover_inert(plan,A,confirmed=True))
        self.assertFalse(self.target.exists())
