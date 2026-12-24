"""Draft admission/receipt invariants using only synthetic local SQLite rows."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from uuid import uuid4

from assistant_store import AssistantStore


class DraftRequestIdTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / 'drafts.sqlite'
        self.ident = uuid4().hex

    def store(self):
        return self.enterContext(closing(AssistantStore(self.db)))

    def test_same_canonical_text_is_exact_row_without_additional_mutation(self):
        store = self.store()
        text = '  合成草稿\n  保留正文间距  \n'
        saved = store.draft(text, request_id=self.ident)
        self.assertEqual((saved['id'], saved['text'], saved['state']),
                         (self.ident, text.strip(), 'pending'))
        before = store._db.total_changes
        self.assertEqual(store.draft('\t' + text.strip(), request_id=self.ident), saved)
        self.assertEqual(store.draft_receipt(self.ident), saved)
        with self.assertRaises(ValueError):
            store.draft(text.strip().replace('  保留', ' 保留'), request_id=self.ident)
        self.assertEqual(store._db.total_changes, before)
        self.assertEqual(store.drafts(), [saved])
        # Text is not a global idempotency key; a deliberate separate request
        # for the same text, with a different ID, remains a new draft.
        second = store.draft(text, request_id=uuid4().hex)
        self.assertNotEqual(second['id'], saved['id'])
        self.assertEqual(len(store.drafts()), 2)

    def test_exact_id_and_text_validation_never_admit_or_reveal_other_rows(self):
        store = self.store()
        saved = store.draft('Synthetic owner text', request_id=self.ident)
        before = store._db.total_changes
        malformed = (None, 12, True, b'a'*32, '', 'a'*31, 'a'*33,
                     'A'*32, 'g'*32, ' ' + self.ident, self.ident + '\n', self.ident + '\x00',
                     str(uuid4()))
        for raw in malformed:
            with self.subTest(request_id=raw):
                with self.assertRaises(ValueError):
                    store.draft(saved['text'], request_id=raw)
                with self.assertRaises(ValueError):
                    store.draft_receipt(raw)
        missing = uuid4().hex
        with self.assertRaises(ValueError):
            store.draft_receipt(missing)
        for text in ('', ' \t\n', 'a\x00', 'x'*65537, 42):
            with self.subTest(invalid_text_type=type(text), size=len(text) if isinstance(text, str) else 0):
                with self.assertRaises(ValueError):
                    store.draft(text, request_id=missing)
        self.assertEqual(store._db.total_changes, before)
        self.assertEqual(store.drafts(), [saved])

    def test_decided_draft_receipt_and_replay_survive_restart_without_approval(self):
        for approve in (True, False):
            with self.subTest(approve=approve):
                ident = uuid4().hex
                text = 'Separate synthetic draft'
                with closing(AssistantStore(self.db)) as initial:
                    saved = initial.draft(text, request_id=ident)
                    self.assertEqual(saved['state'], 'pending')
                    decided = initial.decide(ident, approve)
                    self.assertEqual(decided, {**saved, 'state': 'approved' if approve else 'rejected'})
                with closing(AssistantStore(self.db)) as reopened:
                    before = reopened._db.total_changes
                    # Read and creation replay are never authorization for a
                    # change in a decision or creation of a new pending copy.
                    self.assertEqual(reopened.draft_receipt(ident), decided)
                    self.assertEqual(reopened.draft('  ' + text, request_id=ident), decided)
                    with self.assertRaises(ValueError):
                        reopened.draft(text + ' changed', request_id=ident)
                    with self.assertRaises(ValueError):
                        reopened.decide(ident, not approve)
                    self.assertEqual(reopened._db.total_changes, before)
                    self.assertEqual(reopened.draft_receipt(ident), decided)

    def test_corrupt_stored_timestamp_never_returns_exact_receipt_or_recreates(self):
        store = self.store()
        saved = store.draft('synthetic text', request_id=self.ident)
        for value in ('2020-02-30T12:00:00.000000+00:00',
                      '2020-12-24T12:00:00+00:00',
                      '2020-12-24T12:00:00.000000Z',
                      '2020-12-24T12:00:00.000000+01:00'):
            store._db.execute("UPDATE assistant_drafts SET created_at=? WHERE id=?", (value, self.ident))
            before = store._db.total_changes
            self.assertEqual(store.drafts(), [{**saved, 'created_at': value}])
            with self.assertRaises(ValueError):
                store.draft_receipt(self.ident)
            with self.assertRaises(ValueError):
                store.draft(saved['text'], request_id=self.ident)
            self.assertEqual(store._db.total_changes, before)

    def test_legacy_creation_keeps_original_text_and_independent_rows(self):
        store = self.store()
        text = '  legacy whitespace  '
        a, b = store.draft(text), store.draft(text)
        self.assertNotEqual(a['id'], b['id'])
        self.assertEqual(a['text'], text)
        self.assertEqual(b['text'], text)
        self.assertEqual(store.draft_receipt(a['id']), a)
        self.assertEqual(store.drafts(), [b, a])

    def concurrent(self, texts):
        # Separate SQLite connections, not merely a Python RLock or the same
        # object's serialized method. The existing busy timeout remains intact.
        stores = [self.store() for _ in texts]
        ready = Barrier(len(stores))
        def send(store, text):
            before = store._db.total_changes
            ready.wait(timeout=5)
            try:
                row = store.draft(text, request_id=self.ident)
            except ValueError:
                row = None
            return row, store._db.total_changes - before
        with ThreadPoolExecutor(len(stores)) as pool:
            futures = [pool.submit(send, store, text) for store, text in zip(stores, texts)]
            outcomes = [f.result(timeout=10) for f in futures]
        return stores[0].drafts(), outcomes

    def test_concurrent_equal_admission_commits_exactly_one_row(self):
        rows, outcomes = self.concurrent((' synthetic text ', '\tsynthetic text', 'synthetic text'))
        [saved] = rows
        self.assertEqual(saved['id'], self.ident)
        self.assertEqual(saved['state'], 'pending')
        self.assertEqual([r for r, _ in outcomes], [saved, saved, saved])
        self.assertEqual(sorted(n for _, n in outcomes), [0, 0, 1])

    def test_concurrent_conflicting_admission_never_replaces_winner(self):
        texts = ('Synthetic draft alpha', 'Synthetic draft beta')
        rows, outcomes = self.concurrent(texts)
        [saved] = rows
        self.assertIn(saved['text'], texts)
        winner = texts.index(saved['text'])
        self.assertEqual(outcomes[winner], (saved, 1))
        self.assertEqual(outcomes[1-winner], (None, 0))
