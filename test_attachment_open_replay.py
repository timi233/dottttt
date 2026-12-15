"""A synthetic answer key tests the scorer, never the provider's knowledge."""
import json
import re
from unittest import TestCase

from evidence.desktop.attachment_open_replay import (
    GOLD, deck, digest, first_line_control, packets, replay, score, unique,
)


def reference():
    result = {}
    for key, rows in zip(deck(), GOLD, strict=True):
        lines = []
        for i, (value, witnesses) in enumerate(rows, 1):
            sources = witnesses.split()
            refs = ",".join(reversed(sources)) if value == "AMBIGUOUS" else sources[-1]
            lines.append(f"Q{i}: {value} | {refs}")
        result[key] = "\n".join(lines)
    return result


class AttachmentOpenReplay(TestCase):
    def test_freeze_and_independent_key_points_at_original_lines(self):
        self.assertEqual(digest("".join(deck()).encode()),
                         "4a6e47240061edc25319578150da3d8c429b8d25af1f6eab1ac5b8b2a2665c79")
        raw = "".join(digest(b) for docs in packets() for b in docs.values())
        self.assertEqual(digest(raw.encode()), "7dc85e07caf75b8deeeae8a11395ffcbd6c304d6a997c0e2d6c2829f6940d4b7")
        self.assertEqual(digest(json.dumps(GOLD).encode()),
                         "bf5b031c25b242c9f4ec8c9d0f9d7db001a431ebb9d0dea4cd7cb73faf4056fb")
        for docs, rows in zip(packets(), GOLD, strict=True):
            for value, witnesses in rows:
                if value == "UNKNOWN":
                    self.assertEqual(witnesses, "NONE")
                    continue
                values = set()
                for ref in witnesses.split():
                    name, number = ref.split(":")
                    line = docs[name].decode("utf-8-sig").splitlines()[int(number) - 1]
                    values.add(re.split("[:：]", line)[-1].strip())
                if value == "AMBIGUOUS":
                    self.assertEqual(len(values), 2)
                else:
                    self.assertEqual(values, {value})

    def test_correct_values_require_relevant_lines_and_two_conflict_witnesses(self):
        answers = reference()
        self.assertEqual(score(answers), dict(facts_with_source=8, missing=4, conflict_with_sources=4,
                                             positive_on_missing_or_conflict=0, passed_packets=4,
                                             malformed_packets=0))
        key = next(iter(answers))
        for old, new in [
            ("setup.log:4", "shifts.md:5"),  # Same value; an unrelated locker.
            ("shifts.md:2", "event.txt:5"),  # Same value; a warehouse.
            ("shifts.md:4,event.txt:4", "event.txt:4,event.txt:4"),
            ("shifts.md:4,event.txt:4", "shifts.md:4"),
            ("UNKNOWN | NONE", "UNVERIFIED | NONE"),
            ("UNKNOWN | NONE", "AMBIGUOUS | NONE"),
            ("UNKNOWN | NONE", "UNKNOWN | setup.log:3"),
            ("UNKNOWN | NONE", "UNKNOWN | NONE\nExtra conclusion"),
            ("Q4:", "Q1:"),
        ]:
            with self.subTest(old=old, new=new):
                changed = {**answers, key: answers[key].replace(old, new)}
                self.assertEqual(score(changed)["passed_packets"], 3)
        blanket = "\n".join(f"Q{i}: UNKNOWN | NONE" for i in range(1, 5))
        self.assertEqual(score(dict.fromkeys(answers, blanket))["passed_packets"], 0)

    def test_wrong_missing_duplicate_or_extra_packet_ids_are_not_evaluable(self):
        answers = reference()
        with self.assertRaises(ValueError):
            replay(dict.fromkeys(answers, ""))
        with self.assertRaises(ValueError):
            replay({**answers, "unexpected": "ok"})
        with self.assertRaises(ValueError):
            replay(dict(list(answers.items())[1:]))
        with self.assertRaises(ValueError):
            json.loads('{"x":"yes","x":"no"}', object_pairs_hook=unique)

    def test_real_local_api_restarts_and_scores_deliberately_unreliable_replies(self):
        controls = {key: first_line_control(body) for key, body in deck().items()}
        stored = replay(controls)
        # Lock the deliberately bad control, not the product's current failure
        # to intercept it. Future safer publication may improve on this score.
        self.assertEqual(score(controls), dict(facts_with_source=4, missing=0, conflict_with_sources=0,
                                              positive_on_missing_or_conflict=8, passed_packets=0,
                                              malformed_packets=0))
        self.assertEqual(stored.keys(), controls.keys())
        for key, reply in stored.items():
            self.assertTrue(reply.strip())
            if reply != controls[key]:
                self.assertLess(score({**controls, key: reply})["positive_on_missing_or_conflict"], 8)
