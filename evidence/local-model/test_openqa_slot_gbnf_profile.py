"""No providers, model weights, held-out cases, answer table, network or submissions."""
from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

from openqa_physical_evidence import inspect_reply
from openqa_source_pack import SourceBytes, SourceReceipt, manifest_identity
import openqa_slot_gbnf_profile as p
from openqa_slot_identity_v2 import prepare_case


class OfflineProfile(TestCase):
    def setUp(self):
        self.q = "What paint code was entered on the revised bench ticket?"
        samples = (b"Old stock: ochre\n", b"Notebook: replace the brush\n",
                   'Bench ticket\nRevision: \u9752\u8c46 "PB-901"\\mix\n'.encode())
        self.src = tuple(SourceBytes(i, s) for i, s in enumerate(samples, 1))
        self.man = tuple(SourceReceipt(o.slot, "repair.txt", len(o.payload), sha256(o.payload).hexdigest()) for o in self.src)
        self.pin = manifest_identity(self.man)
        self.d = self.preview()

    def preview(self):
        return p.preview(self.q, self.man, self.src, expected_manifest_sha256=self.pin)

    def wire(self, logical=None, wire=None):
        return p.frozen_bytes(self.q, self.man, self.src, expected_manifest_sha256=self.pin,
                              expected_logical_sha256=logical or self.d.logical_sha256,
                              expected_wire_sha256=wire or self.d.wire_sha256)

    def test_no_copyable_claim_value_or_answer_data_in_instructions(self):
        obj = json.loads(self.wire())
        req = json.loads(obj['messages'][1]['content'])
        self.assertNotIn('exact span', req['contract'])
        self.assertNotIn('"value":', req['contract'])
        for text in (obj['grammar'], req['contract'], obj['messages'][0]['content']):
            self.assertNotIn("PB-901", text)
        self.assertEqual(req['version'], p.VERSION)
        self.assertEqual(req['originals'][2]['lines'][1], 'Revision: \u9752\u8c46 "PB-901"\\mix')

    def test_bytes_and_budget(self):
        payload = json.loads(self.wire())
        self.assertEqual(set(payload), {'model','messages','seed','temperature','stream','max_tokens','grammar'})
        self.assertEqual((payload['seed'],payload['temperature'],payload['stream'],payload['max_tokens']),
                         (7,0,False,1536))
        self.assertEqual(payload['grammar'], p.GRAMMAR)
        self.assertEqual(self.d, self.preview())
        self.assertEqual(sha256(self.wire()).hexdigest(), self.d.wire_sha256)
        self.assertEqual(len(payload['messages']), 2)

    def test_v2_cannot_authorize_candidate_and_source_drift_refused(self):
        old = prepare_case(self.q,self.man,self.src,expected_manifest_sha256=self.pin)
        with self.assertRaises(ValueError): self.wire(logical=old['request_sha256'])
        with self.assertRaises(ValueError): self.wire(wire='0'*64)
        self.src = self.src[::-1]
        with self.assertRaises(ValueError): self.wire()

    def test_after_freeze_grammar_or_prompt_drift_refused(self):
        for name in ('GRAMMAR','SYSTEM','CONTRACT'):
            with patch.object(p,name,getattr(p,name)+' '), self.assertRaises(ValueError):
                self.wire()

    def test_unverified_raw_is_not_repaired_or_promoted(self):
        # Exercise the existing physical publication boundary, not a shadow scorer.
        originals = tuple((m.name, s.payload, m.sha256) for m,s in zip(self.man,self.src))
        seal = tuple((m.name,m.sha256) for m in self.man)
        def read(s):
            return inspect_reply(self.q.encode(), originals, s, sealed_manifest=seal,
                                 question_sha256=sha256(self.q.encode()).hexdigest())
        claim = {"value": 'PB-901', "citations":[{"slot":3,"line":2}]}
        raw = json.dumps({"status":"answer","claims":[claim]},ensure_ascii=False,separators=(',',':'))
        self.assertEqual(read(raw).kind, "source_lines_only")
        for bad in (raw[:-1], raw.replace('PB-901','absent'), raw.replace('"line":2','"line":1'),
                    '{"status":"missing","claims":[]}'):
            self.assertEqual(read(bad).kind, "withheld")
