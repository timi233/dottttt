"""Real private Tk, enrolled mTLS and SQLite witness of exact invitation retirement.

Generated synthetic certificates only; no real device, provider call or installed entry.
"""
from contextlib import closing
from unittest import TestCase, main
import json
import sqlite3
from unittest.mock import patch
import test_mobile_native_enrolled_desktop as native
from test_mobile_enrolled_text import _Synthetic
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_enrolled_text import open_enrolled_text_channel
from mobile_native_enrolled_desktop import attach_enrolled_desktop_trial
from mobile_sessions import INVITE_TTL_S
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_enrolled_pairing import CONFIRM_ROUTE
from unix_launcher import _window
from evidence.browser.measure_offline_first_turn_webkit import private_display


class Review(TestCase):
    setUpClass=classmethod(native.EnrolledDesktopPilotNative.setUpClass.__func__)
    open_listener=native.EnrolledDesktopPilotNative.open_listener
    open_scope=native.EnrolledDesktopPilotNative.open_scope
    make_root=native.EnrolledDesktopPilotNative.make_root
    _destroy_owned_root=staticmethod(native.EnrolledDesktopPilotNative._destroy_owned_root)
    clean=native.EnrolledDesktopPilotNative.clean
    pump=native.EnrolledDesktopPilotNative.pump
    select_thread=native.EnrolledDesktopPilotNative.select_thread

    # Borrow the genuine fixture class rather than emulating backend identity.
    def setUp(self):
        for name in ("server","digest","client_for","connection","wire","challenge","approved",
                     "candidate","active_rows","provisional","assert_confirmed","approve","native_revoke"):
            setattr(self,name,getattr(native.EnrolledDesktopPilotNative,name).__get__(self,type(self))
                    if hasattr(getattr(native.EnrolledDesktopPilotNative,name),"__get__") else getattr(native.EnrolledDesktopPilotNative,name))
        actual=native._OwnedService
        with patch.object(native,"_OwnedService",new=lambda *a,**k:actual(*a,ordinary_text=True,**k)):
            native.EnrolledDesktopPilotNative.setUp(self)

    def start(self):
        self.listener_handle=self.open_listener(presenter_confirmed=True,readiness_confirmed=True,text_presenter_confirmed=True)
        self.assertIsNotNone(self.listener_handle);self.addCleanup(self.listener_handle.close)

    def open_trial(self):
        stub=_Synthetic();self.addCleanup(stub.close)
        provider=LoopbackMobileTextProvider("fixture-only",stub.server_port,enabled=True,timeout_seconds=4)
        channel=open_enrolled_text_channel(enabled=True,confirmed=True,owner=self.owner,local_model=provider)
        self.assertIsNotNone(channel);self.addCleanup(channel.close)
        root=self.make_root()
        app=_window(root,self.service.server.server_port,_owned_service=self.service,_text_service=self.service)
        self.addCleanup(self.clean,root,app)
        self.addCleanup(self.service.close_text)
        root.geometry("900x800+0+0");root.update()
        self.pump(root,lambda:len(app.thread_rows)==2 and not app.active)
        self.select_thread(app,self.selected["id"]);root.update()
        def attach():
            with patch.object(sqlite3,"connect",side_effect=AssertionError("mount opened SQLite")):
                return attach_enrolled_desktop_trial(enabled=True,confirmed=True,app=app,service=self.service,
                    owner=self.owner,pairing_listener=self.listener_handle,send_channel=channel)
        return root,app,stub,channel,attach

    def issue(self,root,app,first):
        app.mobile_button.invoke();root.update()
        dialog=first._pairing_view
        self.assertIsNotNone(dialog);self.assertTrue(dialog.winfo_viewable())
        dialog._make_invite.invoke();root.update()
        invite=self.pairer._invite
        secret=dialog._invite_box.get()
        self.assertEqual(len(secret),43);self.assertIsNotNone(invite)
        self.assertIsNone(self.pairer._claim);self.assertIsNone(self.pairer._candidate)
        return dialog,invite,secret

    def detach(self,root,app,first,channel):
        with patch.object(sqlite3,"connect",side_effect=AssertionError("retirement opened SQLite")):
            first._detach_button.invoke()
        root.update()
        self.assertIsNone(app._outbound_ui)
        self.assertIsNone(self.owner._grant);self.assertIsNone(channel._permission)
        self.assertTrue(self.service.worker.is_alive());self.assertTrue(root.winfo_viewable())

    def test_exact_unclaimed_invite_retires_on_explicit_detach_even_if_pairing_view_already_closed(self):
        root,app,stub,channel,attach=self.open_trial()
        for expired in (False,True):
            first=attach()
            dialog,invite,secret=self.issue(root,app,first)
            dialog._leave.invoke();root.update()
            self.assertIs(self.pairer._invite,invite,"ordinary pairing-window close is not whole trial exit")
            if expired:
                self.wall[0]+=INVITE_TTL_S+1
                self.assertGreater(self.wall[0],invite[1])
            self.detach(root,app,first,channel)
            self.assertIsNone(self.pairer._invite,"explicit detach must retire its exact unused invitation")
            self.assertEqual(self.wire(CLAIM_ROUTE,secret),b"","same enrolled TLS peer cannot use retired invite")
            self.assertEqual(self.candidate(),((None,None,None),0))
        fresh=attach();fresh.close()
        self.assertEqual(stub.requests,[])

    def test_replacement_invitation_is_not_retired(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach();dialog,prior,old_secret=self.issue(root,app,first)
        dialog._leave.invoke();root.update()
        external=self.pairer.new_invitation(confirmed=True)
        other=self.pairer._invite
        self.assertIsNot(other,prior)
        self.detach(root,app,first,channel)
        self.assertIs(self.pairer._invite,other)
        with self.assertRaises(ValueError):attach()
        self.assertEqual(self.wire(CLAIM_ROUTE,old_secret),b"")
        response=self.wire(CLAIM_ROUTE,external.secret)
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK"))
        self.assertEqual(stub.requests,[])

    def test_claimed_invitation_is_not_retired(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach();dialog,invite,secret=self.issue(root,app,first)
        response=self.wire(CLAIM_ROUTE,secret)
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK"))
        claim=self.pairer._claim;shown=self.pairer._shown
        self.assertIsNotNone(claim);self.assertIsNotNone(shown)
        self.detach(root,app,first,channel)
        self.assertIs(self.pairer._invite,invite)
        self.assertIs(self.pairer._claim,claim);self.assertIs(self.pairer._shown,shown)
        with self.assertRaises(ValueError):attach()
        self.assertEqual(stub.requests,[])

    def test_approved_or_provisional_pairing_is_not_retired(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach();dialog,invite,secret=self.issue(root,app,first)
        response=self.wire(CLAIM_ROUTE,secret)
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK"))
        req=json.loads(response.partition(b"\r\n\r\n")[2])
        self.pump(root,dialog._comparison_frame.winfo_viewable)
        dialog._code_entry.insert(0,req["code"]);dialog._approve.invoke();root.update()
        self.assertTrue(self.pairer._approved)
        self.detach(root,app,first,channel)
        self.assertTrue(self.pairer._approved)
        self.assertIs(self.pairer._invite,invite)
        with self.assertRaises(ValueError):attach()
        response=self.wire(REDEEM_ROUTE,req["claim"])
        self.assertTrue(response.startswith(b"HTTP/1.1 200 OK"))
        candidate=self.pairer._candidate
        self.assertIsNotNone(candidate);self.assertEqual(self.candidate()[1],0)
        with self.assertRaises(ValueError):attach()
        self.assertIs(self.pairer._candidate,candidate)
        cookie=next(line for line in response.partition(b"\r\n\r\n")[0].splitlines() if line.startswith(b"Set-Cookie:"))
        value=cookie.split(b": ",1)[1].split(b";",1)[0].decode("ascii")
        self.assert_confirmed(self.wire(CONFIRM_ROUTE,req["attempt"],Cookie=value),req["attempt"])
        fresh=attach();fresh.close()
        self.assertIsNone(self.owner._grant);self.assertIsNone(channel._permission)
        self.assertEqual(stub.requests,[])

    def test_own_ticket_survives_dialog_reopen_and_window_hide(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach()
        dialog,prior,secret=self.issue(root,app,first)
        dialog._leave.invoke();root.update()
        self.assertIs(first._invite_ticket,prior)
        app.mobile_button.invoke();root.update()
        second_dialog=first._pairing_view
        self.assertIsNot(second_dialog,dialog)
        self.assertTrue(second_dialog.winfo_viewable())
        self.assertEqual(second_dialog._invite_box.get(),"")
        self.assertIs(self.pairer._invite,prior)
        self.assertIs(first._invite_ticket,prior)
        root.withdraw();root.update()
        self.assertIsNone(first._pairing_view)
        self.assertIs(self.pairer._invite,prior)
        self.assertIs(first._invite_ticket,prior)
        root.deiconify();root.update()
        app.mobile_button.invoke();root.update()
        self.assertTrue(first._pairing_view.winfo_viewable())
        self.assertIs(first._invite_ticket,prior)
        self.detach(root,app,first,channel)
        self.assertIsNone(self.pairer._invite)
        self.assertEqual(self.wire(CLAIM_ROUTE,secret),b"")
        self.assertEqual(stub.requests,[])

    def test_reopen_then_new_invitation_owns_latest_ticket_only(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach()
        dialog,prior,secret=self.issue(root,app,first)
        dialog._leave.invoke();root.update()
        new_dialog,replacement,new_secret=self.issue(root,app,first)
        self.assertIsNot(new_dialog,dialog)
        self.assertIsNot(replacement,prior)
        self.assertIs(first._invite_ticket,replacement)
        self.assertNotEqual(new_secret,secret)
        self.assertEqual(self.wire(CLAIM_ROUTE,secret),b"")
        self.assertIs(self.pairer._invite,replacement)
        self.detach(root,app,first,channel)
        self.assertEqual(self.wire(CLAIM_ROUTE,new_secret),b"")
        self.assertIsNone(self.pairer._invite)
        self.assertEqual(stub.requests,[])

    def test_implicit_detach_preserves_own_ticket_and_mount_does_not_prune(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach()
        dialog,prior,secret=self.issue(root,app,first)
        app.close_outbound_controls();root.update()  # ordinary programmatic lifecycle close, not explicit button
        self.assertIsNone(app._outbound_ui)
        self.assertIs(self.pairer._invite,prior)
        self.wall[0]+=INVITE_TTL_S+1
        self.assertGreater(self.wall[0],prior[1])
        with self.assertRaises(ValueError):
            attach()  # helper forbids sqlite3.connect at mount
        self.assertIs(self.pairer._invite,prior)
        # Only caller's own established expiry housekeeping may clear it.
        self.assertIsNone(self.pairer.pending_comparison())
        self.assertIsNone(self.pairer._invite)
        second=attach()
        self.assertIsNone(second._invite_ticket)
        second.close()
        self.assertEqual(stub.requests,[])

    def test_busy_private_database_cannot_overwrite_ticket_and_explicit_exit_is_memory_only(self):
        root,app,stub,channel,attach=self.open_trial()
        first=attach()
        dialog,prior,secret=self.issue(root,app,first)
        # A real competing SQLite writer exercises the normal unavailable
        # refresh / failed reissue path without mocking provider or pairing state.
        with closing(sqlite3.connect(self.sessions._path,isolation_level=None,timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            dialog._make_invite.invoke();root.update()
            self.assertIs(self.pairer._invite,prior)
            self.assertIs(first._invite_ticket,prior)
            self.assertTrue(dialog._make_invite.instate(["disabled"]))
            self.detach(root,app,first,channel)  # helper forbids sqlite3.connect during actual click
            self.assertIsNone(self.pairer._invite)
            db.rollback()
        self.assertEqual(self.wire(CLAIM_ROUTE,secret),b"")
        self.assertEqual(self.candidate(),((None,None,None),0))
        fresh=attach();fresh.close()
        self.assertEqual(stub.requests,[])


if __name__=="__main__":
    private_display();main(verbosity=2)
