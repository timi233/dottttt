"""Synthetic, reference-only admission tests. No held-out keys or model calls."""
from dataclasses import fields
from hashlib import sha256
import json
import unittest

from openqa_physical_evidence import inspect_reply
from openqa_publication import withhold_attachment_draft, project_attachment_result


def h(raw):
    return sha256(raw).hexdigest()


def original(name, txt):
    raw = txt.encode() if type(txt) is str else txt
    return name, raw, h(raw)


def claim(value, *refs):
    return {"value":value, "citations":[{"slot":n,"line":i} for n,i in refs]}


def raw(status, *claims):
    return json.dumps({"status":status,"claims":list(claims)},ensure_ascii=False)


class PhysicalV2(unittest.TestCase):
    def setUp(self):
        self.q="Which route, if any, was actually approved?\n只核对引用。".encode()
        self.docs=(original("甲.txt","便笺：候选 A17\n尚待批准。\n"),
                   original("同名.txt","路线：B20\n条件未满足\n"),
                   original("同名.txt","批注：下午重新开会。\n尚无决定。"))
        self.seal=tuple((n,d) for n,_,d in self.docs)
        self.refs=[(1,1),(2,1),(3,2)]

    def run_raw(self, reply, **kwargs):
        args={"question_utf8":self.q,"originals":self.docs,"raw_reply":reply,
              "sealed_manifest":self.seal,"question_sha256":h(self.q)}
        args.update(kwargs)
        return inspect_reply(**args)

    def yes(self):
        return raw("answer",claim("A17",*self.refs))

    def withheld(self,r):
        self.assertEqual((r.kind,r.lines),("withheld",()))
        self.assertIn("未给出结论",r.label)

    def test_wrong_semantic_answer_can_never_leave_as_an_answer(self):
        # "A17" really occurs but the cited text only calls it a candidate.
        # We must not use the candidate's chosen value or affirm its relevance.
        out=self.run_raw(self.yes())
        self.assertEqual(out.kind,"source_lines_only")
        self.assertIn("未判断是否答对",out.label)
        self.assertEqual([f.name for f in fields(out)],["kind","lines"])
        self.assertFalse(hasattr(out,"status"))
        self.assertFalse(hasattr(out,"value"))
        self.assertEqual([x.text for x in out.lines],["便笺：候选 A17","路线：B20","尚无决定。"])
        self.assertEqual(out.lines[-1].line,2)
        for x in out.lines:
            name,data,pin=self.docs[x.slot-1]
            self.assertEqual((x.name,x.sha256),(name,pin))
            self.assertEqual(data[x.byte_start:x.byte_end],x.text.encode())

    def test_unseen_question_wording_not_mapped_to_gold(self):
        for q in ("What did the notes say, rather than establish?", "请找找原件里哪里提到安排，不必替我决策。"):
            qb=q.encode()
            out=self.run_raw(self.yes(),question_utf8=qb,question_sha256=h(qb))
            self.assertEqual(out.kind,"source_lines_only")
            self.assertEqual(out.lines[0].byte_start,0)

    def test_request_pin_or_original_order_cannot_be_inferred_from_reply(self):
        self.withheld(self.run_raw(self.yes(),question_sha256=h(b"different request")))
        self.withheld(self.run_raw(self.yes(),originals=self.docs[::-1]))
        self.withheld(self.run_raw(self.yes(),sealed_manifest=self.seal[::-1]))
        self.withheld(self.run_raw(self.yes(),originals=self.docs[:-1],sealed_manifest=self.seal[:-1]))
        changed=original("甲.txt","便笺：候选 A17\n多出一行\n")
        self.withheld(self.run_raw(self.yes(),originals=(changed,*self.docs[1:])))
        lied=(changed[0],changed[1],self.docs[0][2])
        self.withheld(self.run_raw(self.yes(),originals=(lied,*self.docs[1:])))

    def test_missing_is_not_proof_of_absence_even_when_well_formed(self):
        for candidate in (raw("missing"),raw("missing",claim("A17",*self.refs)),raw("answer"),
                          raw("conflict",claim("A17",*self.refs)),None,"","free answer"):
            self.withheld(self.run_raw(candidate))

    def test_conflicting_alternatives_not_disclosed_as_resolved_or_as_proven_conflict(self):
        out=self.run_raw(raw("conflict",claim("B20",self.refs[1]),claim("A17",*self.refs)))
        self.assertEqual([x.slot for x in out.lines],[1,2,3])
        self.assertEqual(out.kind,"source_lines_only")
        self.assertNotIn("冲突已证实",out.label)
        self.withheld(self.run_raw(raw("conflict",claim("A17",*self.refs),claim("Z77",self.refs[1]))))
        self.withheld(self.run_raw(raw("conflict",claim("A17",*self.refs),claim("A17",self.refs[0]))))

    def test_claims_cannot_borrow_each_others_support(self):
        swapped=raw("answer",claim("A17",self.refs[1]),claim("B20",self.refs[0],self.refs[2]))
        self.withheld(self.run_raw(swapped))
        out=self.run_raw(raw("answer",claim("A17",self.refs[0])))
        self.assertEqual([x.slot for x in out.lines],[1])
        self.assertIn("未列出的原件不代表",out.label)
        self.withheld(self.run_raw(raw("answer",claim("A17",*self.refs),claim("other",self.refs[1]))))

    def test_invalid_line_bad_slot_legacy_reference_or_extra_answer_disqualifies_everything(self):
        for ref in ({"slot":2,"line":True},{"slot":2,"line":0},
                    {"slot":True,"line":1},{"slot":3,"line":3},
                    {"file":"同名.txt","line":1},{"slot":2,"line":1,"quote":"free text"}):
            c=claim("A17",*self.refs)
            c["citations"].append(ref)
            self.withheld(self.run_raw(raw("answer",c)))
        c=claim("A17",*self.refs)
        self.withheld(self.run_raw(raw("answer",dict(c,reason="free prose"))))
        self.withheld(self.run_raw(raw("answer",claim("A17",*self.refs,self.refs[0]))))

    def test_no_markdown_or_json_repair_or_candidate_echo(self):
        s=self.yes()
        for bad in (s+"}",s+s,"\uFEFF"+s,"\x00"+s,"\x60\x60\x60json\n"+s+"\n\x60\x60\x60",
                    s.replace('"status":','"status":"answer","status":'),
                    s.replace('"status": "answer"','"status": []'),
                    s.replace('"line": 1','"line": NaN'),s.replace('"line": 1','"line": 1.0'),
                    "["*1500+"]"*1500,"a"*16385,"\udfff"):
            self.withheld(self.run_raw(bad))

    def test_equal_named_originals_use_only_their_physical_slot(self):
        identical=tuple(original("同名.txt", b) for _,b,_ in self.docs)
        pins=tuple((n,d) for n,_,d in identical)
        for slot,value in ((1,"A17"),(2,"B20")):
            out=self.run_raw(raw("answer",claim(value,(slot,1))),originals=identical,sealed_manifest=pins)
            self.assertEqual([(l.slot,l.name) for l in out.lines],[(slot,"同名.txt")])
            self.withheld(self.run_raw(raw("answer",claim(value,(3-slot,1))),
                                       originals=identical,sealed_manifest=pins))
        self.withheld(self.run_raw(self.yes(),originals=(identical[1],identical[0],identical[2]),sealed_manifest=pins))

    def test_unsupported_third_original_never_leaks_valid_partial_lines(self):
        for n,b in (("gamma.pdf",b"text"),("../gamma.md",b"text"),("gamma.txt",b"bad\xff"),
                    ("gamma.txt",b"x\r\ny"),("gamma.txt","wrong\u2028lines"),("gamma.txt","\0x"),
                    ("gamma.txt","x"*8193),("gamma.txt",b"\n"*129),("gamma.txt",b"  \n")):
            docs=(*self.docs[:2],original(n,b))
            self.withheld(self.run_raw(self.yes(),originals=docs,sealed_manifest=tuple((n,d) for n,_,d in docs)))

    def test_results_sorted_by_physical_slot_and_line_not_claim_order(self):
        c=claim("A17",self.refs[2],(1,2),self.refs[1],self.refs[0])
        out=self.run_raw(raw("answer",c))
        self.assertEqual([(l.slot,l.line) for l in out.lines],[(1,1),(1,2),(2,1),(3,2)])
        self.assertNotIn("\n",out.lines[-1].text)

    def test_duplicate_physical_locator_across_distinct_claims_shown_only_once(self):
        out=self.run_raw(raw("answer",claim("A17",*self.refs),claim("B20",self.refs[1],self.refs[2])))
        self.assertEqual(len(out.lines),3)


    def test_default_remains_exact_three_despite_valid_single_ref(self):
        for count in (1, 2, 4, 8):
            rows = tuple(original("label.txt", f"rev: AC-{i}") for i in range(count))
            pins = tuple((n, h) for n, _, h in rows)
            args = dict(originals=rows, sealed_manifest=pins)
            candidate = raw("answer", claim("AC-0", (1, 1)))
            self.withheld(self.run_raw(candidate, **args))
            self.assertEqual(self.run_raw(candidate, expected_count=count, **args).kind, "source_lines_only")
            self.withheld(self.run_raw(candidate, expected_count=3, **args))

    def test_explicit_expected_count_is_strict_and_independent_of_references(self):
        candidate = raw("answer", claim("A17",(1,1)))
        for count in (False, True, 0, 1, 2, 4, 9, 3.0, "3", None):
            self.withheld(self.run_raw(candidate, expected_count=count))
        self.assertEqual(self.run_raw(candidate).kind, "source_lines_only")
        self.withheld(self.run_raw(candidate, originals=self.docs[:1], sealed_manifest=self.seal[:1],
                                  expected_count=2))

    def test_original_only_widget_projection_is_not_a_workbench_result(self):
        o=self.run_raw(self.yes())
        manifest=[{"filename":x,"sha256":s} for x,s in self.seal]
        default=withhold_attachment_draft(manifest)
        self.assertEqual(project_attachment_result(default),default)
        with self.assertRaises(ValueError):
            project_attachment_result({"mode":o.kind,"text":"UNTRUSTED-CANDIDATE","files":manifest})
