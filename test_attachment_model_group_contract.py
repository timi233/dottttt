"""Public, invented print-shop examples; no model weights or evaluation inputs."""
import hashlib
import json
import unittest

from attachment_model_transport import LocalModelConfig, prepare_grouped_request
from evidence.office.docx_fixture import document


def rows(typed=False):
    blobs = [("batch.txt", b"Paper stock: Loom-72\n")]
    blobs.append(("batch.docx", document("Paper stock: Loom-72")) if typed
                 else ("batch.txt", b"Paper stock: Loom-72\n"))
    return tuple((n, b, hashlib.sha256(b).hexdigest()) for n, b in blobs)


class GroupContract(unittest.TestCase):
    def wire(self, question, *, typed=False, grammar=True):
        docs = rows(typed)
        req = prepare_grouped_request(LocalModelConfig("local-test", 9981, grammar), question, docs,
                              sealed_manifest=tuple((n, h) for n, _, h in docs))
        return json.loads(req._body)

    def test_common_answer_has_exactly_one_claim_and_per_slot_witnesses(self):
        for typed in (False, True):
            with self.subTest(typed=typed):
                field = self.wire('What is "Paper stock" across all attachments?', typed=typed)
                generic = self.wire('Which stock and trim marks are supported?', typed=typed)
                def rules(wire):
                    return dict(line.split(" ::= ", 1) for line in wire["grammar"].splitlines())
                common, multi = rules(field), rules(generic)
                self.assertEqual(common["answer"], r'"{\"status\":\"answer\",\"claims\":[" common-claim "]}"')
                self.assertEqual(common["common-claim"], r'"{\"value\":\"" char{1,256} "\",\"citations\":[" '
                                 'common-slot-1 "," common-slot-2 "]}"')
                self.assertIn(r'"{\"slot\":" "1" ', common["common-slot-1"])
                self.assertIn(r'"{\"slot\":" "2" ', common["common-slot-2"])
                if typed:
                    self.assertIn("text_line", common["common-slot-1"])
                    self.assertIn("word_paragraph", common["common-slot-2"])
                else:
                    self.assertNotIn("locator", common["common-slot-1"] + common["common-slot-2"])
                self.assertEqual(common["conflict"], multi["conflict"])
                self.assertEqual(common["missing"], multi["missing"])
                self.assertNotIn("common-claim", multi)
                for wire in (field, generic):
                    system = wire["messages"][0]["content"]
                    self.assertIn("One claim per distinct value, not per original", system)
                    self.assertIn("same subject and conditions", system)
                    for private in ("Paper stock", "Loom-72", "batch.txt"):
                        self.assertNotIn(private, wire["grammar"])
                        self.assertNotIn(private, system)
                self.assertNotIn("one common field", generic["messages"][0]["content"])
                self.assertIn("one common field", field["messages"][0]["content"])

    def test_untrusted_output_cannot_convert_missing_or_unresolved_to_a_verified_fact(self):
        from attachment_model_projection import project_reply
        docs = tuple(("bins.txt", b, hashlib.sha256(b).hexdigest()) for b in
                     (b"Card stock: Teal\nTray: 7\n", b"Card stock: Flax\nTray: 7\n"))
        pins = tuple((n, h) for n, _, h in docs)
        question = b'What is "Card stock" in the attachments?'
        def claim(val, slot, line):
            return {"value": val, "citations": [{"slot": slot, "line": line}]}
        def project(status, claims):
            return project_reply(question, docs, json.dumps({"status": status, "claims": claims}),
                                 sealed_manifest=pins, question_sha256=hashlib.sha256(question).hexdigest())
        teal, flax = claim("Teal", 1, 1), claim("Flax", 2, 1)
        # Even literal-complete conflict across BOTH files does not prove a
        # common value. Neither an unsupported winner nor a fake duplicate
        # from another field is repaired, leaked or turned into a conclusion.
        for status, claims in (("answer", [teal]), ("answer", [teal, flax]),
                               ("conflict", [teal, flax]), ("missing", [teal]),
                               ("conflict", [claim("7", 1, 2), claim("7", 2, 2)])):
            view = project(status, claims)
            self.assertEqual(view.kind, "unavailable")
            self.assertNotIn("Teal", view.owner_text)
            self.assertNotIn("Flax", view.owner_text)
        missing = project("missing", [])
        self.assertEqual(missing.kind, "candidate_insufficient")
        self.assertIn("不代表所选原件中没有答案", missing.owner_text)

    def test_versioned_synthetic_wire_pins_are_distinct_from_legacy_transport(self):
        from attachment_model_transport import prepare_request
        # New invented, fixed inputs, not re-pins of a prior benchmark. The
        # independent legacy eight-arity fixtures keep their original hashes.
        expected = {
            'What is "Paper stock" across all attachments?': (
                "328197962f6feec7aab4473f9ef9ab2ab5f0bf993f5e570f1311f59b87a59659", "8767639cb3fd1099b3444c4475093073e2acdb9b6f29141b05ced3cae4db45fb"),
            "Which stock and trim marks are supported?": (
                "c4ce3ca4d3484b032991015e80d1d6d6f76ef446981f0f7c9de99fe1216f5fee",
                "f3aafe919a024ec32a17601617f7cd550d189ce48caecef3f02c4b03fba55f82"),
        }
        for question, pins in expected.items():
            for grammar, want in zip((False, True), pins, strict=True):
                cfg = LocalModelConfig("local-test", 9981, grammar)
                active = prepare_grouped_request(cfg, question, rows()).intent
                legacy = prepare_request(cfg, question, rows()).intent
                self.assertEqual(active.request_sha256, want)
                self.assertNotEqual(active.request_sha256, legacy.request_sha256)
                self.assertEqual((active.question_sha256, active.sources), (legacy.question_sha256, legacy.sources))

    def test_not_a_new_interpretation_of_other_questions_or_default_grammar(self):
        for question in ('What are "Paper stock" and "Trim" in the attachments?',
                         'What is "Paper stock" across all three attachments?',
                         'Compare the current and old stock for this purchase.',
                         'Who signed off on the change?'):
            with self.subTest(question=question):
                wire = self.wire(question)
                self.assertNotIn("common-slot-", wire["grammar"])
                self.assertNotIn("one common field", wire["messages"][0]["content"])
        wire = self.wire('What is "Paper stock" in the attachments?', grammar=False)
        self.assertNotIn("grammar", wire)
        self.assertIn("one common field", wire["messages"][0]["content"])
