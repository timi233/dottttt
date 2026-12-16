"""Synthetic end-to-end tests; the only generator is an explicit local mock."""
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

from openqa_installed_seam import InstalledFixture
from openqa_negative_verifier import FILES
from openqa_slot_acceptance import FIXTURE
from openqa_source_pack import SourceBytes, SourceReceipt


LIMIT = {"per_source": 2048, "total": 4096}
WITHHELD = {"status": "withheld", "reason": "The complete answer could not be verified."}


def originals():
    return tuple((name, ("\n".join(lines) + "\n").encode("utf-8"))
                 for name, lines in FILES.items())


def seal(records):
    receipts = tuple(SourceReceipt(i, name, len(raw), sha256(raw).hexdigest())
                     for i, (name, raw) in enumerate(records, 1))
    return receipts, tuple(SourceBytes(i, raw) for i, (_, raw) in enumerate(records, 1))


def mock_reply(*, wrong=False):
    def span(file, line, value=True):
        text = FILES[file][line - 1]
        start = text.index("HARBOR-17") if value else 0
        return {"file": file, "line": line, "start": start,
                "end": start + len("HARBOR-17") if value else len(text)}

    return json.dumps({"fixture": FIXTURE, "answers": [
        {"slot": "rollout", "value_span": span("dispatch.txt", 2), "context_spans": []},
        {"slot": "transfer",
         "value_span": span("archive.txt", 1) if wrong else span("handoff.txt", 1),
         "context_spans": [span("handoff.txt", 2, False)]},
    ]})


class InstalledSeamTests(unittest.TestCase):
    def setUp(self):
        self.case = InstalledFixture()
        self.files = seal(originals())
        self.model = Mock(return_value=mock_reply())

    def install(self, **budget):
        return self.case.install(*self.files, enabled=True, **(LIMIT | budget))

    def dispatch(self, ticket, files=None, **budget):
        request = self.case.dispatch(ticket, *(self.files if files is None else files),
                                     **(LIMIT | budget))
        return request, self.model(request) if request is not None else None

    def accept(self, request, reply, files=None, **budget):
        return self.case.accept_response(
            request, *(self.files if files is None else files), reply, **(LIMIT | budget))

    def test_positive_passes_complete_originals_to_mock_and_both_verified_slots(self):
        ticket = self.install()
        self.assertIs(type(ticket), object)
        request, reply = self.dispatch(ticket)
        self.model.assert_called_once_with(request)
        self.assertEqual(request.fixture, FIXTURE)
        self.assertEqual([(r.name, raw) for r, raw in request.sources], list(originals()))
        accepted = self.accept(request, reply)
        self.assertEqual(accepted["status"], "verified_fixture")
        self.assertEqual([x["slot"] for x in accepted["answers"]], ["rollout", "transfer"])
        self.assertEqual(self.accept(request, reply), WITHHELD)
        self.assertEqual(self.dispatch(ticket), (None, None))

    def test_default_off_and_incomplete_budget_never_dispatch(self):
        for ticket in (self.case.install(*self.files, **LIMIT), self.install(total=0),
                       self.install(per_source=1), self.install(total=80)):
            with self.subTest(ticket=ticket):
                self.assertIsNone(ticket)
                self.assertEqual(self.dispatch(ticket), (None, None))
        ticket = self.install()
        self.assertEqual(self.dispatch(ticket, total=0), (None, None))
        self.assertEqual(self.dispatch(ticket), (None, None))
        self.model.assert_not_called()

    def test_source_drift_and_order_including_uncited_source_never_dispatch(self):
        original = originals()
        name, raw = original[-1]
        drift = original[:-1] + ((name, raw.replace(b"ARCHIVED", b"ARCHIVEd")),)
        self.assertNotEqual(drift, original)
        self.assertEqual(len(drift[-1][1]), len(raw))
        for files in (seal(drift), seal(original[::-1]),
                      (self.files[0], self.files[1][::-1]),
                      (self.files[0], self.files[1][:-1])):
            with self.subTest(files=files):
                ticket = self.install()
                self.assertEqual(self.dispatch(ticket, files), (None, None))
                self.assertEqual(self.dispatch(ticket), (None, None))
        self.model.assert_not_called()

    def test_drift_after_dispatch_before_acceptance_withholds_without_salvage(self):
        records = originals()
        name, raw = records[-1]
        drift = records[:-1] + ((name, raw.replace(b"ARCHIVED", b"ARCHIVEd")),)
        request, reply = self.dispatch(self.install())
        self.model.assert_called_once_with(request)
        self.assertEqual(self.accept(request, reply, seal(drift)), WITHHELD)
        self.assertEqual(self.accept(request, reply), WITHHELD)

    def test_scope_identity_and_supersession_reject_copied_or_old_requests(self):
        request, reply = self.dispatch(self.install())
        cloned = type(request)(*request)
        self.assertEqual(cloned, request)
        self.assertIsNot(cloned, request)
        self.assertEqual(self.accept(cloned, reply), WITHHELD)
        next_request, next_reply = self.dispatch(self.install())
        self.assertEqual(self.accept(request, reply), WITHHELD)
        self.assertEqual(self.accept(next_request, next_reply)["status"], "verified_fixture")

    def test_owner_revokes_after_mock_dispatch_even_when_reply_is_fully_valid(self):
        ticket = self.install()
        request, reply = self.dispatch(ticket)
        self.model.assert_called_once_with(request)
        # Trusted effective task state changes after dispatch while the
        # sources, budgets and returned evidence would still pass.
        self.assertTrue(self.case.revoke(ticket))
        self.assertFalse(self.case.revoke(ticket))
        self.assertEqual(self.accept(request, reply), WITHHELD)
        self.assertEqual(self.accept(request, reply), WITHHELD)
        self.assertEqual(self.dispatch(ticket), (None, None))

        fresh_ticket = self.install()
        fresh_request, fresh_reply = self.dispatch(fresh_ticket)
        self.assertEqual(fresh_request, request)
        self.assertIsNot(fresh_request, request)
        self.assertEqual(fresh_reply, reply)
        self.assertFalse(self.case.revoke(ticket))
        self.assertEqual(self.accept(request, reply), WITHHELD)
        self.assertEqual(self.accept(fresh_request, fresh_reply)["status"], "verified_fixture")
        self.assertEqual(self.accept(fresh_request, fresh_reply), WITHHELD)
        self.assertEqual(self.model.call_count, 2)

    def test_replacing_attempt_does_not_allow_its_late_verified_subset(self):
        old_ticket = self.install()
        old_request, _ = self.dispatch(old_ticket)
        new_ticket = self.install()
        new_request, new_reply = self.dispatch(new_ticket)
        self.assertEqual(new_request, old_request)
        self.assertIsNot(new_request, old_request)
        # One good slot, one wrong same-value reference; the public-shaped
        # result is exactly the neutral reason, not even the verified slot.
        self.assertEqual(self.accept(old_request, mock_reply(wrong=True)), WITHHELD)
        self.assertEqual(self.accept(old_request, new_reply), WITHHELD)
        self.assertFalse(self.case.revoke(old_ticket))
        self.assertEqual(self.accept(new_request, mock_reply(wrong=True)), WITHHELD)
        self.assertEqual(self.accept(new_request, new_reply), WITHHELD)
        self.assertEqual(self.model.call_count, 2)

    def test_revoking_pending_ticket_never_dispatches_the_mock(self):
        ticket = self.install()
        self.assertFalse(self.case.revoke(object()))
        self.assertTrue(self.case.revoke(ticket))
        self.assertEqual(self.dispatch(ticket), (None, None))
        self.model.assert_not_called()

    def test_wrong_second_slot_and_changed_budget_accept_neither_subanswer(self):
        request, _ = self.dispatch(self.install())
        self.assertEqual(self.accept(request, mock_reply(wrong=True)), WITHHELD)
        request, reply = self.dispatch(self.install())
        self.assertEqual(self.accept(request, reply, total=0), WITHHELD)

    def test_release_checks_quotes_against_snapshot_not_only_adapter_output(self):
        request, reply = self.dispatch(self.install())
        valid = self.accept(request, reply)
        for fault in ("incomplete", "repaired_quote"):
            with self.subTest(fault=fault):
                request, reply = self.dispatch(self.install())
                forged = json.loads(json.dumps(valid))
                if fault == "incomplete":
                    forged["answers"].pop()
                else:
                    forged["answers"][0]["sources"][0]["quote"] = "Reworded but same value HARBOR-17"
                # Fault in the nested adapter, not a provider or product hook.
                with patch("openqa_installed_seam.accept_slots",
                           side_effect=lambda raw: WITHHELD if raw is None else forged):
                    self.assertEqual(self.accept(request, reply), WITHHELD)


if __name__ == "__main__":
    unittest.main()
