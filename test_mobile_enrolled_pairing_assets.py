"""Actual isolated mTLS checks for optional, exact enrolled pairing assets."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mobile_enrolled_pairing import CONFIRM_ROUTE
from mobile_enrolled_pairing_assets import MAX_ASSET_WIRE, _ASSET_SPECS, _TEXT_ASSETS, _read_reviewed
from mobile_enrolled_pairing_listener import _PairingRelease
from mobile_enrolled_phone_request import PhoneRequestAction as Action, PhoneRequestPhase as Phase
from mobile_readonly_protocol import REDEEM_ROUTE
import test_mobile_enrolled_pairing_listener as fixture


@unittest.skipIf(getattr(fixture.RealEnrolledPairing, "__unittest_skip__", False), "native Linux mTLS fixture")
class MountedPairingAssets(unittest.TestCase):
    original = fixture.RealEnrolledPairing
    setUpClass = classmethod(original.setUpClass.__func__)
    setUp, digest, server, approve = original.setUp, original.digest, original.server, original.approve
    native_revoke, open_listener = original.native_revoke, original.open_listener
    client_for, connection = original.client_for, original.connection
    wire, challenge, approved = original.wire, original.challenge, original.approved

    def start(self, **options):
        self.handle = self.open_listener(**options)
        self.assertIsNotNone(self.handle)
        self.addCleanup(self.handle.close)

    def request(self, target, mode="navigate", dest="document", *, extra=None, client=None,
                method="GET", suffix=b"", duplicates=()):
        fields = {"Host":self.endpoint.authority, "Connection":"close", "Sec-Fetch-Mode":mode,
                  "Sec-Fetch-Dest":dest, "Sec-Fetch-Site":"none" if dest == "document" else "same-origin"}
        fields |= extra or {}
        data = (f"{method} {target} HTTP/1.1\r\n" +
                "".join(f"{k}: {v}\r\n" for k, v in (*fields.items(), *duplicates) if v is not None) +
                "\r\n").encode("ascii") + suffix
        out = bytearray()
        try:
            with closing(self.connection(client or self.client, self.host)) as stream:
                stream.sendall(data)
                while len(out) <= MAX_ASSET_WIRE:
                    block = stream.recv(4096)
                    if not block:
                        break
                    out.extend(block)
        except (ConnectionResetError, ssl.SSLError):
            pass
        return bytes(out)

    def unpack(self, wire):
        self.assertLessEqual(len(wire), MAX_ASSET_WIRE)
        head, sep, raw = wire.partition(b"\r\n\r\n")
        self.assertTrue(sep and head.startswith(b"HTTP/1.1 200 OK\r\n"))
        headers = dict(line.split(b": ", 1) for line in head.splitlines()[1:])
        self.assertEqual(int(headers[b"Content-Length"]), len(raw))
        return headers, raw

    def stored(self):
        with closing(sqlite3.connect(self.sessions._path)) as db:
            return [db.execute("SELECT * FROM main." + table).fetchall() for table in (
                "mobile_meta", "mobile_enrolled_binding", "mobile_pair", "mobile_device")]

    def test_default_posts_only_does_not_even_load_assets(self):
        with patch("mobile_enrolled_pairing_listener._load_pairing_assets", side_effect=AssertionError("asset read")):
            self.start()
        self.assertIsNone(self.handle.pairing_page())
        for action, _, _, _, mode, dest in _ASSET_SPECS:
            self.assertEqual(self.request(action.value, mode, dest), b"")
        self.assertEqual(self.request("/mobile/pair/"), b"")
        self.assertIn("claim", self.challenge())

    def test_opt_in_exact_assets_and_no_pair_rows_then_real_pairing(self):
        self.start(presenter_confirmed=True)
        before = self.stored()
        for action, filename, mime, digest, mode, dest in _ASSET_SPECS:
            response = self.request(action.value, mode, dest, extra={"Sec-Fetch-User":"?1"} if dest == "document" else {})
            headers, body = self.unpack(response)
            self.assertEqual(headers[b"Content-Type"], (mime + "; charset=utf-8").encode())
            self.assertEqual(headers[b"Cache-Control"], b"no-store")
            self.assertEqual(headers[b"Cross-Origin-Resource-Policy"], b"same-origin")
            self.assertIn(b"frame-ancestors 'none'", headers[b"Content-Security-Policy"])
            self.assertNotIn(b"Set-Cookie", headers)
            self.assertNotIn(b"Access-Control-Allow-Origin", headers)
            source = Path(__file__).with_name(filename).read_bytes()
            self.assertEqual(sha256(source).hexdigest(), digest)
            if dest == "document":
                source = source.replace(b'data-enrolled-origin=""',
                                        b'data-enrolled-origin="' + self.endpoint.origin.encode() + b'"')
            self.assertEqual(body, source)
        self.assertEqual(before, self.stored())
        self.assertEqual(self.request(Action.ENROLLED_PAIR_HISTORY.value,"cors","script"),b"")
        for action, _, _, _, mode, dest in _TEXT_ASSETS:
            self.assertEqual(self.request(action.value,mode,dest),b"")
        self.assertIsNone(self.handle.latest())
        head, body = self.unpack(self.wire(REDEEM_ROUTE, self.approved()))
        prepared = json.loads(body)
        self.assertEqual(prepared["state"], "provisional")
        cookie = head[b"Set-Cookie"].split(b";", 1)[0].decode("ascii")
        before = self.stored()
        self.assertTrue(self.request(Action.ENROLLED_PAIR_PAGE.value, extra={"Cookie":cookie}))
        self.assertEqual(before, self.stored())
        _, paired = self.unpack(self.wire(CONFIRM_ROUTE, prepared["attempt"], Cookie=cookie))
        self.assertEqual(json.loads(paired), {"state":"paired", "attempt":prepared["attempt"]})

    def test_loopback_text_assets_separately_confirmed_exact_certificate_only(self):
        self.start(presenter_confirmed=True,readiness_confirmed=True,text_presenter_confirmed=True)
        before=self.stored()
        _, page=self.unpack(self.request(Action.ENROLLED_PAIR_PAGE.value))
        self.assertIn(b'data-enrolled-text="on"',page)
        self.assertIn(b'data-enrolled-history="off"',page)
        for action, name, mime, digest, mode, dest in _TEXT_ASSETS:
            headers, body=self.unpack(self.request(action.value,mode,dest))
            self.assertEqual(body,Path(__file__).with_name(name).read_bytes())
            self.assertEqual(sha256(body).hexdigest(),digest)
            self.assertEqual(headers[b"Cache-Control"],b"no-store")
            self.assertNotIn(b"Set-Cookie",headers)
            self.assertEqual(self.request(action.value,mode,dest,client=self.probe),b"")
        self.assertEqual(before,self.stored())
        self.assertIsNone(self.handle.latest())

    @unittest.skipUnless(os.environ.get("DISPLAY"), "private native X11 desktop")
    def test_desktop_invitation_names_only_its_live_enrolled_page_then_retires_card(self):
        import gc
        import tkinter as tk
        from time import monotonic, sleep
        from urllib.parse import urlsplit

        from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
        from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
        from mobile_readonly_protocol import CLAIM_ROUTE
        from server import LoopbackPortUnavailable, serve
        from unix_launcher import _OwnedService

        def wait(pred):
            until = monotonic() + 5
            while not pred():
                self.assertLess(monotonic(), until)
                root.update()
                sleep(.015)

        self.start(presenter_confirmed=True)
        app_dir = Path(self.enterContext(TemporaryDirectory())).resolve()
        db = app_dir / "ordinary.sqlite"
        os.close(os.open(db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        svc = _OwnedService(db, 0, serve, LoopbackPortUnavailable)
        svc.worker.start()
        self.addCleanup(svc.close)
        self.assertTrue(svc.available.wait(8))
        owner = open_enrolled_conversation_owner(enabled=True, confirmed=True, listener=self.handle,
                    assistant=svc.server.assistant.store, workbench=svc.server.workbench)
        self.assertIsNotNone(owner)
        self.addCleanup(owner.close)
        root = tk.Tk()
        app = open_enrolled_desktop_pilot(enabled=True, root=root, service=svc, owner=owner,
                                         pairing_listener=self.handle)
        try:
            wait(lambda: root.winfo_viewable() and not app.active)
            root.clipboard_clear()
            root.clipboard_append("unchanged synthetic clipboard")
            app.mobile_button.invoke()
            panel = app._outbound_ui._pairing_view
            wait(panel.winfo_viewable)
            self.assertEqual(panel._pairing_page.get(), "")
            self.assertFalse(panel._address.winfo_viewable())
            self.assertIsNone(self.handle.latest())  # Opening the panel did not navigate.
            panel._make_invite.invoke()
            wait(panel._address.winfo_viewable)
            shown, secret = panel._pairing_page.get(), panel._invite.get()
            self.assertEqual(len(secret), 43)
            self.assertEqual(shown, self.endpoint.origin + Action.ENROLLED_PAIR_PAGE.value)
            self.assertNotIn(secret, shown)
            url = urlsplit(shown)
            self.assertEqual(url.netloc, self.endpoint.authority)
            self.assertEqual((url.query, url.fragment), ("", ""))
            self.assertEqual(root.clipboard_get(), "unchanged synthetic clipboard")
            self.assertIsNone(self.handle.latest())
            self.assertIsNone(owner.phone())
            panel._copy_page.invoke()
            self.assertEqual(root.clipboard_get(), shown)
            self.assertNotIn(secret, root.clipboard_get())
            self.assertEqual(panel._copy_page.cget("text"), "已复制地址")
            self.assertIsNone(self.handle.latest())
            before = self.stored()
            headers, body = self.unpack(self.request(url.path))
            self.assertEqual(headers[b"Cache-Control"], b"no-store")
            self.assertIn(b'data-enrolled-origin="' + self.endpoint.origin.encode("ascii") + b'"', body)
            self.assertNotIn(secret.encode(), body)
            self.assertNotIn(b"Set-Cookie", headers)
            self.assertEqual(self.stored(), before)
            self.assertEqual(self.request(url.path, client=self.client_for("probe")), b"")

            # An explicit handset claim is still not a completed pair. After
            # the claim the old card disappears; stale endpoints cannot linger.
            _, body = self.unpack(self.wire(CLAIM_ROUTE, secret))
            code = json.loads(body)["code"]
            wait(lambda: panel._comparison is not None)
            self.assertTrue(panel._desktop_code.get().endswith(code))
            self.assertFalse(panel._address.winfo_manager())
            self.assertEqual((panel._pairing_page.get(), panel._invite.get()), ("", ""))
            panel._decline.invoke()
            self.assertIsNone(owner.phone())
            self.assertIsNone(owner._grant)
            panel._make_invite.invoke()
            wait(panel._address.winfo_viewable)
            with closing(sqlite3.connect(self.sessions._path, isolation_level=None)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                wait(lambda: "暂时无法核对" in panel._state.get())
                self.assertEqual((panel._pairing_page.get(), panel._invite.get()), ("", ""))
                writer.rollback()
            wait(lambda: panel._state.get() == "尚未配对")
            self.assertFalse(panel._address.winfo_viewable())
            root.clipboard_clear()
            root.clipboard_append("preserve after invalidation")
            panel._copy_page.invoke()
            self.assertEqual(root.clipboard_get(), "preserve after invalidation")
            self.assertEqual(svc.server.assistant.store.threads(), [])
        finally:
            app.close_outbound_controls()
            for timer in root.tk.splitlist(root.tk.call("after", "info")):
                root.tk.call("after", "cancel", timer)
            root.destroy()
            app.release_native_view()
            gc.collect()

    def test_wrong_leaf_metadata_and_unreviewed_routes_send_zero_bytes(self):
        self.start(presenter_confirmed=True)
        page = Action.ENROLLED_PAIR_PAGE.value
        for extra in (
                {"Origin":"https://wrong.invalid"}, {"Sec-Fetch-Site":"cross-site"}, {"Sec-Fetch-Site":"same-site"},
                {"Sec-Fetch-Dest":"iframe"}, {"Sec-Fetch-Mode":None}, {"Sec-Fetch-User":"?0"},
                {"Referer":"https://wrong.invalid/"}, {"Range":"bytes=0-9"}, {"X-Dot-Mobile-CSRF":"x"}):
            self.assertEqual(self.request(page, extra=extra), b"")
        for target in (page+"?x=1", page+"%2e", "/mobile/pair/", "/mobile/chat/", page+"unreviewed.js"):
            self.assertEqual(self.request(target), b"")
        self.assertEqual(self.request(page, method="HEAD"), b"")
        self.assertEqual(self.request(page, duplicates=(("Host", self.endpoint.authority),)), b"")
        self.assertEqual(self.request(page, extra={"Content-Length":"1"}, suffix=b"a"), b"")
        self.assertEqual(self.request(page, client=self.probe), b"")  # Different leaf of the same CA.
        client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        client.load_verify_locations(self.assets / "server.pem")
        self.assertEqual(self.request(page, client=client), b"")
        self.assertTrue(self.request(page))  # Earlier negative cases did not break the valid listener.

    def test_durable_desktop_revoke_after_capture_blocks_final_asset_write(self):
        self.start(presenter_confirmed=True)
        real, committed = self.pairer._take, []

        @contextmanager
        def guarded(conn, proof, phase):
            if phase is Phase.FINALIZATION:
                committed.append(self.native_revoke("desktop"))
            with real(conn, proof, phase) as exact:
                yield exact

        with patch.object(self.pairer, "_take", guarded), patch.object(
                _PairingRelease, "write_once", side_effect=AssertionError("stale asset offered")):
            self.assertEqual(self.request(Action.ENROLLED_PAIR_PAGE.value), b"")
        self.assertEqual(committed, [True])
        self.assertEqual(self.request(Action.ENROLLED_PAIR_PAGE.value), b"")

    def test_readiness_option_is_exact_and_never_mounts_history_or_send_page(self):
        self.start(presenter_confirmed=True,readiness_confirmed=True)
        before = self.stored()
        _, body = self.unpack(self.request(Action.ENROLLED_PAIR_PAGE.value))
        self.assertEqual(body.count(b'data-enrolled-readiness="on"'), 1)
        self.assertNotIn(b'data-enrolled-readiness="off"', body)
        self.assertIn(b'id="scope-check"',body)
        self.assertIn(b'aria-labelledby="scope-check-title" hidden',body)
        self.assertEqual(self.request("/mobile/chat/"),b"")
        self.assertEqual(self.request("/mobile/enrolled/chat/"),b"")
        self.assertEqual(self.request("/api/mobile/history/bootstrap"),b"")
        self.assertEqual(self.stored(), before)

    def test_history_opt_in_adds_exact_pinned_asset_without_readiness_or_stock_page(self):
        from mobile_enrolled_pairing_assets import _HISTORY_ASSET
        self.start(presenter_confirmed=True,history_confirmed=True)
        before = self.stored()
        _, body = self.unpack(self.request(Action.ENROLLED_PAIR_PAGE.value))
        self.assertEqual(body.count(b'data-enrolled-history="on"'),1)
        self.assertIn(b'data-enrolled-readiness="off"',body)
        self.assertIn(b'id="enrolled-history" aria-labelledby="history-title" hidden',body)
        a, filename, mime, digest, mode, dest = _HISTORY_ASSET
        headers, raw = self.unpack(self.request(a.value,mode,dest))
        self.assertEqual(headers[b"Content-Type"],(mime+"; charset=utf-8").encode())
        self.assertEqual(headers[b"Cache-Control"],b"no-store")
        self.assertEqual(sha256(raw).hexdigest(),digest)
        self.assertEqual(raw,Path(__file__).with_name(filename).read_bytes())
        self.assertEqual(self.request(a.value,mode,dest,client=self.probe),b"")
        self.assertEqual(self.request("/mobile/chat/"),b"")
        self.assertEqual(self.stored(),before)

    def test_failed_opt_in_does_not_take_the_socket(self):
        addr = self.listener.getsockname()
        self.assertIsNone(self.open_listener(presenter_confirmed=1))
        self.assertIsNone(self.open_listener(readiness_confirmed=True))
        self.assertIsNone(self.open_listener(presenter_confirmed=True,history_confirmed=1))
        self.assertIsNone(self.open_listener(presenter_confirmed=True,readiness_confirmed=1))
        with patch("mobile_enrolled_pairing_listener._load_pairing_assets", return_value=None):
            self.assertIsNone(self.open_listener(presenter_confirmed=True))
        self.assertIsNone(self.pairer._transport)
        self.assertEqual(self.listener.getsockname(), addr)
        self.assertEqual(self.listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN), 1)


class AssetFixtureFiles(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "atomic nofollow required")
    def test_read_only_exact_pinned_regular_file(self):
        with TemporaryDirectory() as d:
            approved, alias = Path(d)/"approved", Path(d)/"alias"
            approved.write_bytes(b"fixed")
            fixture_hash = sha256(b"fixed").hexdigest()
            self.assertEqual(_read_reviewed(approved, fixture_hash), b"fixed")
            alias.symlink_to(approved)
            with self.assertRaises(OSError):
                _read_reviewed(alias, fixture_hash)
            approved.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                _read_reviewed(approved, fixture_hash)
