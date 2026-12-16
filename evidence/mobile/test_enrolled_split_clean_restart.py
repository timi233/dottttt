"""Independent normal restart: two real sealed child PIDs, one synthetic app."""
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from hashlib import sha256
import json
import os
from select import select
import socket
from subprocess import PIPE, Popen
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from evidence.mobile.enrolled_text_evidence_fixture import CURRENT_MOBILE_OPERATION, snapshot
from evidence.mobile.run_enrolled_pairing_provisional_wire import HANDSET_HOST, tls_client, tls_server
from evidence.mobile.run_enrolled_text_pre_send_control import fresh_request
from evidence.mobile.test_enrolled_relay_split_independent import IndependentSplit
from evidence.mobile.test_outbound_transport_acceptance import _HOST, _der
from evidence.mobile.enrolled_relay_independent_fixture import assert_desktop_completed_only_original
from mobile_coordinator_service import open_loopback_coordinator
from mobile_enrolled_conversation_scope import open_split_enrolled_conversation_owner
from mobile_enrolled_pairing import CONFIRM_ROUTE, ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, open_enrolled_pairing
from mobile_enrolled_pairing_listener import open_enrolled_pairing_listener
from mobile_enrolled_phone_identity import approve_enrolled_phone_listener, bind_enrolled_phone_sni, open_enrolled_phone_verifier
from mobile_enrolled_relay_text import open_enrolled_mailbox_text_channel
from mobile_enrolled_text import REPLY_ROUTE, TEXT_HEADER
from mobile_native_child_bootstrap import NativeChildBootstrap, seal_native_child_bootstrap
from mobile_native_child_supervisor import own_prelaunched_native_child, prepare_native_child_channels
from mobile_outbound_owner import DesktopOutboundPeer
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE, TrustedMobileEndpoint
from mobile_sessions import MobileSessionStore
from evidence.mobile.run_enrolled_pairing_confirm_wire import decode_complete
import evidence.mobile.test_enrolled_relay_split_independent as independent
import test_mobile_enrolled_mailbox_split as fixture


def _sha(path):
    return sha256(_der(path)).hexdigest()


class CleanRestart(IndependentSplit):
    @contextmanager
    def _new_pair_and_child(self, prior):
        """Same enrolled leaf + app, with new separately confirmed pair and controls."""
        assets, old = self.assets, self.phone.pairing
        with ExitStack() as owned:
            sock = owned.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", self.phone.port))
            sock.listen(4)
            server = owned.enter_context(open_loopback_coordinator(enabled=True,confirmed=True,enrolled_only=True,
                    desktop_pin=old._desktop._pin, enrollment_directory=old._desktop._directory, server_name=_HOST,
                    certfile=assets / "primary.pem", keyfile=assets / "primary.key",
                    client_ca_pem=(assets / "client.pem").read_text(encoding="ascii")))
            desktop = server.desktop_verifier_for_enrolled_pairing(confirmed=True)
            fresh_tls = tls_server(assets, "phone-server", "phone-root")
            self.assertTrue(bind_enrolled_phone_sni(enabled=True, confirmed=True,
                                                    expected=old._phone._pin, tls_context=fresh_tls))
            profile = approve_enrolled_phone_listener(enabled=True, confirmed=True, expected=old._phone._pin,
                 tls_context=fresh_tls, desktop_issuer_sha256=_sha(assets / "client.pem"))
            self.assertIsNotNone(profile)
            phone = open_enrolled_phone_verifier(enabled=True, directory=old._phone._directory, listener=profile)
            self.assertIsNotNone(phone)
            self.assertIsNotNone(desktop)
            opts = dict(enabled=True, confirmed=True, endpoint=TrustedMobileEndpoint(self.phone.origin),
                        phone_verifier=phone, phone_listener=profile, desktop_verifier=desktop)
            self.assertIsNone(open_enrolled_pairing(**opts, sessions=MobileSessionStore(self.phone.path, "workspace")))
            pair = owned.enter_context(open_enrolled_pairing(**opts, sessions=MobileSessionStore(
                                                    self.root / "fresh-pair.sqlite", "workspace")))
            listener = owned.enter_context(open_enrolled_pairing_listener(enabled=True, confirmed=True, listener=sock,
                    pairing=pair, fixed_port=self.phone.port, trusted_name_binding=(HANDSET_HOST, ("127.0.0.1",)),
                    probe_tls=tls_client(assets, "different"), expected_server_leaf_sha256=_sha(assets / "phone-server.pem"),
                    expected_server_issuer_sha256=_sha(assets / "server.pem")))
            handset = SimpleNamespace(origin=self.phone.origin, port=self.phone.port, right=tls_client(assets,"phone-client"))

            def boot(value):
                return fresh_request(handset, ENROLLED_BOOTSTRAP_ROUTE, {}, cookie=value,
                                     header=(ENROLLED_BOOTSTRAP_HEADER, "v1"))
            def text(value, operation=None):
                return decode_complete(fresh_request(handset, REPLY_ROUTE,
                    {} if operation is None else {"operation_id": operation}, cookie=value, header=(TEXT_HEADER, "v1")))
            self.assertEqual(boot(prior), b"")
            invite = pair.new_invitation(confirmed=True)
            claimed = decode_complete(fresh_request(handset, CLAIM_ROUTE, {"invite": invite.secret}))
            self.assertTrue(pair.approve(pair.pending_comparison(), claimed[1]["code"], confirmed=True))
            offered = decode_complete(fresh_request(handset, REDEEM_ROUTE, {"claim": claimed[1]["claim"]}))
            attempt = claimed[1]["attempt"]
            self.assertEqual(offered[1], {"state": "provisional", "attempt": attempt})
            token = offered[2][b"set-cookie"].split(b";", 1)[0].split(b"=",1)[1].decode("ascii")
            self.assertNotEqual(token, prior)
            confirmed = decode_complete(fresh_request(handset, CONFIRM_ROUTE, {"attempt": attempt}, cookie=token))
            self.assertEqual(confirmed[1], {"state": "paired", "attempt": attempt})
            owner = owned.enter_context(open_split_enrolled_conversation_owner(enabled=True,confirmed=True,
                    listener=listener, workspace_db=self.path, confirmed_thread_id=self.thread))
            self.assertEqual(boot(token), b"")
            target = owner.phone()
            scope = owner.grant(owner.review(target,self.thread), confirmed=True)
            self.assertEqual(decode_complete(boot(token))[1]["thread_id"], self.thread)
            peer = DesktopOutboundPeer(old._desktop._pin.deployment,old._desktop._pin.desktop,target.device_id,uuid4().hex)
            relay = open_enrolled_mailbox_text_channel(enabled=True,confirmed=True,owner=owner,
                                                        coordinator=server,peer=peer,scope=scope)
            self.assertIsNotNone(relay)
            owned.callback(relay.close)
            stage = relay.stage(expires=monotonic()+45,confirmed=True)
            channels = owned.enter_context(prepare_native_child_channels(enabled=True,confirmed=True,stage=stage))
            cfg = NativeChildBootstrap(peer.deployment,peer.desktop,peer.device,peer.session,"workspace",self.thread,
                   server.desktop_origin,_sha(assets / "primary.pem"),old._desktop._pin.client_sha256,stage.expires)
            record = self.root / "new-child-config.json"
            path = self.path.stat()
            record.write_text(json.dumps(dict(profile=asdict(cfg),db=str(self.path),assets=str(assets),
                             verified_file=[path.st_dev,path.st_ino],model_port=self.model_port)), encoding="utf-8")
            record.chmod(0o600)
            gen, op = [x.fileno() for x in channels.child_endpoints]
            descriptor = seal_native_child_bootstrap(enabled=True,confirmed=True,expected=cfg,generation_fd=gen,operation_fd=op)
            self.assertIsNotNone(descriptor)
            try:
                proc=Popen(["/usr/bin/python3","-BS",fixture.__file__,"--test-native-child",str(record),
                             str(descriptor),str(gen),str(op),"normal"], close_fds=True, pass_fds=(descriptor,gen,op),
                           stdin=PIPE,stdout=PIPE,bufsize=0)
            finally:
                os.close(descriptor)
            received_owner = []

            def cleanup():
                if not received_owner and proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)
                proc.stdin.close()
                proc.stdout.close()
            owned.callback(cleanup)
            def observe(mark):
                self.assertTrue(select([proc.stdout],[],[],5)[0])
                self.assertEqual(proc.stdout.readline(128), mark+b"\n")
            def command(value):
                proc.stdin.write(value+b"\n")
                proc.stdin.flush()
            observe(b"sealed")
            custody = own_prelaunched_native_child(enabled=True,confirmed=True,process=proc,channels=channels)
            self.assertIsNotNone(custody)
            received_owner.append(custody)
            owned.callback(custody.close)
            self.assertTrue(relay.bind_inherited_operations(channels,custody,confirmed=True))
            command(b"begin")
            observe(b"ready")
            command(b"approve")
            observe(b"approved")
            self.wait(lambda: server._seen,"second genuine desktop TLS poll")
            self.assertIsNone(text(token,CURRENT_MOBILE_OPERATION))
            self.assertIsNotNone(relay.allow_send(scope,confirmed=True))
            self.assertEqual(self.wait(lambda: text(token),"new native SEND selector")[1]["state"],"send_ready")
            self.assertIsNone(text(token,CURRENT_MOBILE_OPERATION))
            self.assertIsNone(text(prior,CURRENT_MOBILE_OPERATION))
            yield proc
            command(b"exit")
            self.assertEqual(proc.wait(timeout=5),0)

    def test_completed_durable_original_and_fresh_lifetime_no_reexecution(self):
        first_pair = fixture.JoinedPairFixture
        real_provider = independent.controlled_http_intake

        class KeepSyntheticAuthority(first_pair):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                self.sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)

        @contextmanager
        def fixture_port(**flags):
            with real_provider(**flags) as result:
                self.model_port = result[0]
                yield result

        with patch.object(fixture,"JoinedPairFixture",KeepSyntheticAuthority), \
             patch.object(independent,"controlled_http_intake",fixture_port):
            self._start_exact()
        _, review = self._admit_prepared_once()
        self.assertTrue(self._queue(review))
        self.assertEqual(self.observed_http.get(timeout=5)[0],"/v1/chat/completions")
        self.release_http.set()
        self.wait(lambda: (response := self._normal(REPLY_ROUTE,{"operation_id": CURRENT_MOBILE_OPERATION}))
                  and response[1].get("state")=="complete","first completed original reply")
        self.assertTrue(self.relay.retire_inherited(confirmed=True))
        self.send(b"exit")
        self.assertEqual(self.desktop_child.wait(timeout=5),0)
        committed_before = snapshot(self.path)
        assert_desktop_completed_only_original(self.stores)
        first_stat = self.path.stat()
        self.assertTrue(self.phone.handle.close())
        self.coordinator.close()
        with self._new_pair_and_child(self.session_secret) as second:
            self.assertNotEqual(second.pid,self.desktop_child.pid)
            self.assertIsNone(second.poll())
            self.assertEqual(snapshot(self.path),committed_before)
        after = self.path.stat()
        self.assertEqual((after.st_dev,after.st_ino),(first_stat.st_dev,first_stat.st_ino))
        self.assertEqual(snapshot(self.path),committed_before)
        self.assertTrue(self.observed_http.empty())
        print(json.dumps({"real_distinct_clean_children":2,"same_app_original_result_preserved":True,
                    "fresh_phone_pair_share_and_send_required":True,"old_phone_reply_not_released":True,
                    "first_local_synthetic_http":1,"second_lifetime_http":0,
                    "coordinator_crash_or_physical_phone_or_model":False}),flush=True)


def load_tests(loader,_,__):
    return unittest.TestSuite([CleanRestart("test_completed_durable_original_and_fresh_lifetime_no_reexecution")])
