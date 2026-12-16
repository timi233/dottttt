"""Executable offline tests for the source pack envelope, not answer quality."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
import unittest

from openqa_source_pack import (
    SourceBytes, SourcePackError, SourceReceipt, SourceScopeIncomplete,
    build_evidence_pack, manifest_identity, normalize_upload_manifest,
)


def fixture(*pairs):
    receipts, blobs = [], []
    for slot, (name, payload) in enumerate(pairs, 1):
        receipts.append(SourceReceipt(slot, name, len(payload), sha256(payload).hexdigest()))
        blobs.append(SourceBytes(slot, payload))
    return tuple(receipts), tuple(blobs)


class SourcePackTest(unittest.TestCase):
    def setUp(self):
        self.sealed, self.blobs = fixture(
            ("brief.txt", "🧭 检修记录\n本次代号：K17\n".encode()),
            ("permit.txt", "仅复测合格后开始\n".encode()),
            ("notes.txt", "例外：停运期间\n".encode()),
        )
        self.pin = manifest_identity(self.sealed)

    def build(self, *, sealed=None, blobs=None, per_source=2048, total=4096):
        return build_evidence_pack(
            self.sealed if sealed is None else sealed, self.blobs if blobs is None else blobs,
            expected_manifest_sha256=self.pin, per_source=per_source, total=total, enabled=True)

    def test_default_never_admits_or_prepares_input(self):
        with self.assertRaisesRegex(SourcePackError, "explicit offline"):
            build_evidence_pack(
                object(), object(), expected_manifest_sha256=None, per_source=None, total=None)
        with self.assertRaisesRegex(SourcePackError, "explicit offline"):
            build_evidence_pack(
                self.sealed, self.blobs, expected_manifest_sha256=self.pin, per_source=99,
                total=999, enabled=1)

    def test_complete_when_both_limits_fit_exact_originals_in_order(self):
        lengths = [len(b.payload) for b in self.blobs]
        result = self.build(per_source=max(lengths), total=sum(lengths))
        self.assertEqual((result.state, result.payload_bytes, result.manifest_sha256),
                         ("complete", sum(lengths), self.pin))
        self.assertEqual(result.complete_sources(),
                         tuple((r, b.payload) for r, b in zip(self.sealed, self.blobs, strict=True)))
        self.assertEqual([s.unavailable for s in result.sources], [(), (), ()])

    def test_partial_or_omitted_scope_is_diagnostic_only(self):
        limit = sum(r.byte_length for r in self.sealed) - 1
        result = self.build(total=limit)
        self.assertEqual(result.state, "incomplete")
        self.assertIn("truncated", [s.state for s in result.sources])
        self.assertTrue(any(src.unavailable for src in result.sources))
        with self.assertRaisesRegex(SourceScopeIncomplete, "truncated or omitted"):
            result.complete_sources()
        none = self.build(total=0)
        self.assertEqual((none.state, none.payload_bytes), ("incomplete", 0))
        self.assertEqual([s.state for s in none.sources], ["omitted_by_budget"] * 3)
        self.assertEqual([s.unavailable for s in none.sources],
                         [((0, r.byte_length),) for r in self.sealed])
        with self.assertRaises(SourceScopeIncomplete):
            none.complete_sources()

    def test_sweep_keeps_valid_utf8_and_never_copies_or_compacts_gaps(self):
        tight = self.build(per_source=3, total=9)
        self.assertEqual(tight.sources[0].unavailable, ((0, self.sealed[0].byte_length - 1),))
        for cap in range(1, 26):
            for total in range(40):
                result = self.build(per_source=cap, total=total)
                self.assertLessEqual(result.payload_bytes, total)
                for source, blob in zip(result.sources, self.blobs, strict=True):
                    self.assertLessEqual(sum(len(w.payload) for w in source.windows), cap)
                    self.assertLessEqual(len(source.windows), 2)
                    for w in source.windows:
                        self.assertEqual(w.payload.decode("utf-8").encode("utf-8"), w.payload)
                        self.assertEqual(blob.payload[w.start:w.end], w.payload)
                    covered = sum(len(w.payload) for w in source.windows)
                    excluded = sum(b - a for a, b in source.unavailable)
                    self.assertEqual(covered + excluded, source.original.byte_length)

    def test_manifest_pin_rejects_retarget_after_equal_length_edit(self):
        original = self.blobs[0].payload
        edited = original.replace(b"K17", b"K18")
        new_receipt = replace(self.sealed[0], sha256=sha256(edited).hexdigest())
        with self.assertRaisesRegex(SourcePackError, "since pre-run pin"):
            self.build(sealed=(new_receipt, *self.sealed[1:]),
                       blobs=(replace(self.blobs[0], payload=edited), *self.blobs[1:]))
        with self.assertRaisesRegex(SourcePackError, "sealed receipt"):
            self.build(blobs=(replace(self.blobs[0], payload=edited), *self.blobs[1:]))

    def test_swapped_duplicate_and_missing_slots_are_not_silent_retrieval_losses(self):
        with self.assertRaisesRegex(SourcePackError, "sealed receipt"):
            self.build(blobs=tuple(reversed(self.blobs)))
        with self.assertRaisesRegex(SourcePackError, "sealed receipt"):
            self.build(blobs=(self.blobs[0], self.blobs[0], self.blobs[2]))
        with self.assertRaisesRegex(SourcePackError, "missing or extra"):
            self.build(blobs=self.blobs[:-1])
        bad_receipt = replace(self.sealed[1], slot=1)
        with self.assertRaisesRegex(SourcePackError, "wrong slot"):
            self.build(sealed=(self.sealed[0], bad_receipt, self.sealed[2]))
        # Identical content is allowed and remains explicitly separate by slot.
        repeated = (("first.txt", b"same bytes"), ("second.txt", b"same bytes"))
        m, b = fixture(*repeated)
        result = build_evidence_pack(m, b, expected_manifest_sha256=manifest_identity(m),
                                     per_source=32, total=64, enabled=True)
        self.assertEqual([p.original.slot for p in result.sources], [1, 2])
        self.assertEqual(result.sources[0].original.sha256, result.sources[1].original.sha256)

    def test_unsupported_or_corrupt_sources_fail_even_when_budget_would_omit_them(self):
        for name, data in (("test.pdf", b"valid body"), ("../test.txt", b"body"),
                           ("test.txt", b"\xff"), ("test.txt", b"a\r\nb"),
                           ("test.txt", b" "), ("test.txt", b"a\x00"),
                           ("test.txt", b"\xef\xbb\xbfbody")):
            with self.subTest(name=name, data=data):
                try:
                    m, b = fixture((name, data))
                    pin = manifest_identity(m)
                    build_evidence_pack(m, b, expected_manifest_sha256=pin,
                                        per_source=1, total=0, enabled=True)
                except SourcePackError:
                    continue
                self.fail("invalid original was admitted")

    def test_nulled_authority_and_boolean_or_unbounded_caps_are_rejected(self):
        with self.assertRaisesRegex(SourcePackError, "since pre-run pin"):
            build_evidence_pack(self.sealed, self.blobs, expected_manifest_sha256=None,
                                per_source=1, total=0, enabled=True)
        for per, total in ((0, 2), (True, 1), (1, True), (8193, 1), (3, 16385), (1, -1)):
            with self.subTest(per=per, total=total), self.assertRaisesRegex(SourcePackError, "budget"):
                self.build(per_source=per, total=total)


class UploadManifestTest(unittest.TestCase):
    def encode(self, rows):
        return json.dumps({"files": rows}, ensure_ascii=False).encode()

    def setUp(self):
        self.receipts, self.blobs = fixture(
            ("同名.txt", b"first version\n"), ("同名.txt", b"second version\n"), ("同名.TXT", b"third\n"))
        self.rows = [asdict(r) for r in self.receipts]

    def test_same_names_keep_all_upload_slots_in_order(self):
        raw = self.encode(self.rows)
        normalized = normalize_upload_manifest(raw)
        self.assertEqual(normalized, self.receipts)
        self.assertEqual([r.label for r in normalized],
                         ["附件 1 · 同名.txt", "附件 2 · 同名.txt", "附件 3 · 同名.TXT"])
        result = build_evidence_pack(
            normalized, self.blobs, expected_manifest_sha256=manifest_identity(self.receipts),
            per_source=64, total=64, enabled=True)
        self.assertEqual([b for _, b in result.complete_sources()], [b.payload for b in self.blobs])
        # Re-issuing slot numbers around a reorder is still a different manifest.
        reordered = [dict(row, slot=i) for i, row in enumerate(reversed(self.rows), 1)]
        second = normalize_upload_manifest(self.encode(reordered))
        self.assertNotEqual(manifest_identity(second), manifest_identity(normalized))
        with self.assertRaisesRegex(SourcePackError, "pre-run pin"):
            build_evidence_pack(second, self.blobs, expected_manifest_sha256=manifest_identity(normalized),
                                per_source=64, total=64, enabled=True)

    def test_near_order_wrong_type_duplicate_and_unknown_slot_fail(self):
        variants = (
            self.rows[1::-1] + [self.rows[2]],
            [self.rows[0], dict(self.rows[1], slot=1), self.rows[2]],
            [self.rows[0], dict(self.rows[1], slot=4), self.rows[2]],
            [self.rows[0], self.rows[2]],
            [dict(self.rows[0], slot=0)],
            [dict(self.rows[0], slot=True)],
            [dict(self.rows[0], slot=1.0)],
            [dict(self.rows[0], slot="01")],
        )
        for rows in variants:
            with self.subTest(rows=rows), self.assertRaisesRegex(SourcePackError, "wrong slot"):
                normalize_upload_manifest(self.encode(rows))

    def test_exact_argument_shape_and_duplicate_json_fields(self):
        row = self.rows[0]
        raw = self.encode([row])
        extra = b'{"files":[],' + raw[1:]
        duplicate = raw.replace(b'"slot": 1', b'"slot": 2, "slot": 1')
        for bad in (extra, duplicate):
            with self.assertRaisesRegex(SourcePackError, "duplicate field"):
                normalize_upload_manifest(bad)
        for bad in (b'{"items":[]}', b'{"files":{}}', b'{"files":[], "unknown":1}',
                    self.encode([dict(row, path="/tmp/secret")]),
                    self.encode([{k: v for k, v in row.items() if k != "slot"}])):
            with self.assertRaises(SourcePackError):
                normalize_upload_manifest(bad)
        with self.assertRaisesRegex(SourcePackError, "invalid number"):
            normalize_upload_manifest(raw.replace(b'"slot": 1', b'"slot": NaN'))
        for bad in (b"\xff", b"\xef\xbb\xbf" + raw):
            with self.assertRaisesRegex(SourcePackError, "UTF-8 JSON"):
                normalize_upload_manifest(bad)
        with self.assertRaises(SourcePackError):
            normalize_upload_manifest(b"[" * 1000 + b"]" * 1000)

    def test_wire_cap_and_both_payload_caps_on_exact_boundaries(self):
        one, two = ("重复.txt", b"x" * 8192), ("重复.txt", b"y" * 8192)
        receipts, originals = fixture(one, two)
        raw = self.encode([asdict(r) for r in receipts]).ljust(4096, b" ")
        normalized = normalize_upload_manifest(raw)
        self.assertEqual(normalized, receipts)
        for malformed in (raw + b" ", b"", raw.decode()):
            with self.assertRaisesRegex(SourcePackError, "byte size"):
                normalize_upload_manifest(malformed)
        pin = manifest_identity(receipts)
        for per, total, state in ((8192, 16384, "complete"), (8191, 16384, "incomplete"),
                                  (8192, 16383, "incomplete")):
            result = build_evidence_pack(
                normalized, originals, expected_manifest_sha256=pin, per_source=per, total=total,
                enabled=True)
            self.assertEqual(result.state, state)
            self.assertLessEqual(result.payload_bytes, min(per * 2, total))
        with self.assertRaises(SourcePackError):
            normalize_upload_manifest(self.encode([dict(asdict(receipts[0]), byte_length=8193)]))

    def test_visible_name_codepoints_are_not_normalized(self):
        receipts, _ = fixture(("Cafe\u0301.txt", b"a"), ("Caf\u00e9.txt", b"b"))
        normalized = normalize_upload_manifest(self.encode([asdict(r) for r in receipts]))
        self.assertEqual(normalized, receipts)
        self.assertNotEqual(normalized[0].name.encode(), normalized[1].name.encode())


if __name__ == "__main__":
    unittest.main(verbosity=2)
