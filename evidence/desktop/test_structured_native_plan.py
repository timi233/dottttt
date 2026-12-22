"""Synthetic plan controls. No model, endpoint or sealed benchmark material."""
import json
from hashlib import sha256
from unittest import TestCase

from evidence.desktop import heldout_native_supervisor as v2
from evidence.desktop import structured_native_supervisor as new
from openqa_slot_gbnf_profile import VERSION


def encode(x):
    return json.dumps(x,separators=(',',':'),ensure_ascii=False).encode()


class Plan(TestCase):
    def setUp(self):
        self.cases=[dict(id='repair-'+str(i),question='Revision '+str(i)+' lacquer code?',
                        files=[dict(name='job.txt',text=s) for s in ('Acrylic sample','Tide-790','Bench sign-off')])
                    for i in range(18)]

    def test_valid_plan_distinct_logical_and_wire_from_previous(self):
        old=encode(dict(cases=self.cases))
        prev=v2.prepare(old,expected_inputs_sha256=sha256(old).hexdigest())
        fresh=encode(dict(profile=VERSION,cases=self.cases))
        now=new.prepare(fresh,expected_inputs_sha256=sha256(fresh).hexdigest())
        self.assertEqual(len(set(w for _,w in now)),18)
        for (r,w),o in zip(now,prev,strict=True):
            self.assertEqual((r.manifest_pin,r.originals),(o.manifest_pin,o.originals))
            self.assertNotEqual(r.request_pin,w)
            self.assertNotEqual(r.request_pin,o.request_pin)
        with self.assertRaises(ValueError):v2.prepare(fresh,expected_inputs_sha256=sha256(fresh).hexdigest())

    def test_no_old_deck_bad_version_truncated_duplicate_or_changed_file(self):
        for public in [dict(cases=self.cases),dict(profile='slot-line-v2',cases=self.cases),
                       dict(profile=VERSION,cases=self.cases[:-1]),dict(profile=VERSION,cases=[self.cases[0]]*18)]:
            raw=encode(public)
            with self.assertRaises(ValueError):new.prepare(raw,expected_inputs_sha256=sha256(raw).hexdigest())
        raw=encode(dict(profile=VERSION,cases=self.cases))
        with self.assertRaises(ValueError):new.prepare(raw.replace(b'Tide-790',b'Tide-791'),
                                                      expected_inputs_sha256=sha256(raw).hexdigest())
