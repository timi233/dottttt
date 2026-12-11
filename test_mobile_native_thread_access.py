"""On-disk synthetic owner selection; no display, service, socket, or provider."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_model_owner_control import open_mobile_model_owner_control
from mobile_native_thread_access import open_native_thread_access
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import TrustedMobileEndpoint
from server import Workbench


class NativeOwnerSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.directory = directory
        db = directory / "synthetic.sqlite"
        self.data = AssistantStore(db)
        self.addCleanup(self.data.close)
        work = Workbench(db)
        self.addCleanup(work.close)
        self.owner = open_mobile_owner_workspace(
            enabled=True, assistant=self.data, workbench=work, private_transport_ready=lambda: True,
            verify_private_directory=lambda p: p.parent.samefile(directory))
        self.addCleanup(self.owner.stop)
        guard = MobileModelLiveConsent(self.owner._grants, endpoint=TrustedMobileEndpoint("https://127.0.0.1:45132"),
                                       binding_key=bytes(range(32)), enabled=True)
        self.control = open_mobile_model_owner_control(enabled=True, workspace=self.owner, consent=guard)
        self.access = open_native_thread_access(enabled=True, assistant=self.data, controls=self.control)
        invitation = self.owner.pairing.new_invitation(confirmed=True)
        claim = self.owner.transport.claim(invitation.secret, origin_acceptable=True)
        self.assertTrue(self.owner.pairing.approve(self.owner.pairing.snapshot().comparison, claim.comparison_code))
        self.assertIsNotNone(self.owner.transport.redeem(claim.claim_secret, origin_acceptable=True))
        self.phone, = self.owner.pairing.snapshot().phones
        self.thread = self.data.new_thread("周末约饭")["id"]

    def share(self, *threads):
        self.assertTrue(self.owner.replace_status_scope(self.phone.device_id, thread_ids=frozenset(threads), confirmed=True))

    def test_default_off_wrong_store_and_unshared_scope_fail_closed(self):
        self.assertIsNone(open_native_thread_access(controls=object(), assistant=object()))
        self.assertIsNone(open_native_thread_access(enabled=1, controls=object(), assistant=object()))
        other = AssistantStore(self.directory / "foreign.sqlite")
        self.addCleanup(other.close)
        with self.assertRaises(ValueError):
            open_native_thread_access(enabled=True, controls=self.control, assistant=other)
        for chosen, thread in ((None, self.thread), (self.phone, None),
                               (self.phone, self.thread), (self.phone, "a" * 32)):
            self.assertIsNone(self.access.select(chosen, thread))
        self.assertEqual(self.control.snapshot(self.phone, self.thread).state, "not_shared")

    def test_select_reads_only_scoped_title_never_grants_even_after_prior_revoke(self):
        self.share(self.thread)
        with patch.object(self.data, "history", side_effect=AssertionError("read history")), \
             patch.object(self.data, "threads", side_effect=AssertionError("enumerated all threads")):
            controls, choice = self.access.select(self.phone, self.thread)
        self.assertIs(controls, self.control)
        self.assertEqual((choice.device, choice.thread_id, choice.thread_label, choice.phone_label),
                         (self.phone, self.thread, "周末约饭", self.phone.label))
        self.assertEqual(controls.snapshot(self.phone, self.thread).state, "available")
        self.assertEqual(controls.allow(self.phone, self.thread, confirmed=True).state, "allowed")
        self.assertTrue(controls.revoke(self.phone, self.thread, confirmed=True))
        self.assertIsNotNone(self.access.select(self.phone, self.thread))
        self.assertEqual(controls.snapshot(self.phone, self.thread).state, "available")
        self.assertTrue(self.owner.pairing.revoke(self.phone, confirmed=True))
        self.assertIsNone(self.access.select(self.phone, self.thread))

    def test_duplicate_unsafe_or_clipped_labels_are_not_substituted(self):
        duplicate = self.data.new_thread("周末约饭")["id"]
        unsafe = self.data.new_thread("假标题\u202eABC")["id"]
        clipped = self.data.new_thread("长标题" * 30)["id"]
        self.share(self.thread, duplicate, unsafe, clipped)
        for candidate in (self.thread, duplicate, unsafe, clipped):
            self.assertIsNone(self.access.select(self.phone, candidate))
            self.assertEqual(self.control.snapshot(self.phone, candidate).state, "available")
        self.share()
        self.assertIsNone(self.access.select(self.phone, self.thread))
