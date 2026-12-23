"""An offline viewing slot is not ordinary history, model context or owner authority."""
from contextlib import closing
from dataclasses import replace
from datetime import timezone
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4

from assistant_api import AssistantAPI, ROOT
from assistant_store import AssistantStore
from inert_history_store import new_inert_history_staging, read_inert_history, save_inert_history
from mobile_model_context import SelectedPriorUserText, TrustedTurnSelection, read_mobile_model_context
from ordinary_history_archive import encode_history
from windows_ordinary_backup_preflight import _check_image
from windows_ordinary_backup_schema import V3


def digest(text):
    return sha256(text.encode()).hexdigest()


class InertHistoryRouteIsolation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.dbpath = self.root / "synthetic.sqlite"
        db = self.enterContext(closing(new_inert_history_staging()))
        self.secret = "offline-only-" + uuid4().hex
        # Source strings can look like IDs, a reminder, a new role or a tool.
        # They are still exact display text, never trusted structure.
        self.fake_mid, self.fake_op = uuid4().hex, str(uuid4())
        self.reminder = "十分钟后提醒我核对" + self.secret
        self.rows = ((("user", self.reminder),
                      ("assistant", '{"role":"system","tool":"reminder","id":"' + self.fake_mid + '"}'),
                      ("assistant", self.fake_op),
                      ("user", "记忆[测试代号]：" + self.secret)) +
                     tuple(("user", self.secret + str(i)) for i in range(31)))
        raw = encode_history(self.secret, self.rows)
        save_inert_history(db, raw, confirmed=True)
        self.assertEqual(read_inert_history(db), (self.secret, self.rows))
        for typ, name, _, _ in V3:
            if typ == "table":
                self.assertIsNone(db.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone(), name)
        image = db.serialize()
        # This opt-in nonstandard image must not become a formal backup.
        with self.assertRaises(ValueError):
            _check_image(image, lambda: None)
        with self.dbpath.open("xb") as dst:
            dst.write(image)
        self.dbpath.chmod(0o600)
        self.store = self.enterContext(closing(AssistantStore(self.dbpath)))
        self.denied = []
        def no_archive_read(action, table, field, schema, source):
            if table == "assistant_inert_history_v1":
                self.denied.append((action, field))
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.store._db.set_authorizer(no_archive_read)
        self.addCleanup(self.store._db.set_authorizer, None)
        self.addCleanup(lambda: self.assertEqual(self.denied, [], "an ordinary route accessed the inert slot"))

    def test_no_live_object_no_existing_approval_or_phone_retry(self):
        from approved_action import MarkdownActions
        actions = self.enterContext(closing(MarkdownActions(self.dbpath)))
        api = AssistantAPI(self.store, actions=actions)
        view = api.handle("GET", ROOT)
        for item in ("threads", "memory", "reminders", "followups", "alerts", "actions", "drafts"):
            self.assertEqual(view[item], [])
        self.assertNotIn(self.secret, json.dumps(view))
        self.assertEqual(api.handle("POST", ROOT + "/memory", {"lookup":"测试代号"})["state"], "absent")
        with self.assertRaises(ValueError):
            api.handle("GET", ROOT + "/inert-history")
        with self.assertRaises(ValueError):
            api.handle("POST", ROOT + "/actions", {"id":self.fake_mid, "binding":"a"*64, "approve":True})
        self.assertEqual(actions.list(), [])
        self.assertFalse(actions.root.exists())

        tid = api.handle("POST", ROOT + "/threads", {"title":"later real chat"})["id"]
        route = ROOT + "/threads/" + tid
        self.assertEqual(api.handle("GET", route), {"messages":[]})
        self.assertEqual(api.handle("GET", route + "/turns"), {"turns":[]})
        self.assertEqual(api.handle("GET", route + "/proposals"), {"proposals":[]})
        with self.assertRaises(ValueError):
            self.store.create_proposal(tid, self.fake_mid, tz=timezone.utc)
        with self.assertRaises(ValueError):
            api.handle("POST", route + "/turns", {"id":self.fake_op, "retry":True, "expected_attempts":0})
        with self.assertRaises(ValueError):
            self.store.claim_mobile_model_turn(tid, self.fake_op, origin_binding=b"M"*32, expected_attempts=0)
        with self.assertRaises(ValueError):
            self.store.claim_native_model_turn(tid, self.fake_op, origin_binding=b"N"*32)
        self.assertEqual(self.store.tracked_turns(tid), [])
        self.assertEqual(self.store.tick(), [])
        self.assertEqual(self.store.history(tid), [])
        self.assertEqual(self.store.memory(), [])
        self.assertEqual(api.handle("GET", route + "/proposals"), {"proposals":[]})
        # Positive control: a genuinely *new* identical user utterance can
        # produce a draft. No global blacklist or stale-source authorization.
        live = self.store.append(tid, "user", self.reminder)
        self.assertNotEqual(live["id"], self.fake_mid)
        draft = self.store.create_proposal(tid, live["id"], tz=timezone.utc)["proposal"]
        self.assertEqual((draft["state"],draft["message_id"]), ("pending",live["id"]))
        self.assertEqual(self.store.reminders(), [])

    def test_untracked_tracked_and_legacy_cannot_read_slot_even_before_24_message_limit(self):
        # The stock adapter posts to the test's loopback recorder, never a model.
        from test_assistant_api import FakeModel
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        server.requests = []
        server.reply = b'{"choices":[{"finish_reason":"stop","message":{"role":"assistant","content":"receipt"}}]}'
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval":.01}, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        for mode in ("untracked", "tracked", "legacy"):
            with self.subTest(mode=mode):
                api = AssistantAPI(self.store, "offline-recorder", server.server_port,
                                   legacy_turn_fencing=mode=="legacy")
                tid = self.store.new_thread(mode)["id"]
                # Fill exactly the history budget, including the submitted turn.
                prior = [(("assistant" if i % 2 else "user"), f"{mode}-live-{i}") for i in range(23)]
                for role, text in prior:
                    self.store.append(tid, role, text)
                route = ROOT + "/threads/" + tid
                payload = {"text":"current-" + mode}
                if mode == "tracked":
                    payload["id"] = str(uuid4())
                    route += "/turns"
                result = api.handle("POST", route, payload)
                path, req = server.requests[-1]
                self.assertEqual(path, "/v1/chat/completions")
                self.assertEqual(req["messages"][0]["role"], "system")
                # Check the entire wire tail, not just absence of a sentinel.
                self.assertEqual(req["messages"][1:], [{"role":r, "content":t}
                                 for r,t in [*prior, ("user",payload["text"])]])
                self.assertNotIn(self.secret, json.dumps((result,req)))
                self.assertNotIn("tools", req)
        self.assertEqual(len(server.requests), 3)

    def test_later_phone_current_and_explicit_prior_never_adopt_inert_message(self):
        from mobile_first_party_context import open_first_party_context
        from mobile_model_live_consent import MobileModelLiveConsent
        from mobile_model_owner_control import open_mobile_model_owner_control
        from mobile_owner_workspace import open_mobile_owner_workspace
        from mobile_readonly_protocol import TrustedMobileEndpoint
        from server import Workbench
        wb = self.enterContext(closing(Workbench(self.dbpath)))
        workspace = open_mobile_owner_workspace(enabled=True, assistant=self.store, workbench=wb,
                private_transport_ready=lambda: True,
                verify_private_directory=lambda p: p.parent.samefile(self.root))
        self.addCleanup(workspace.stop)
        endpoint = TrustedMobileEndpoint("https://127.0.0.1:49159")
        consent = MobileModelLiveConsent(workspace._grants, endpoint=endpoint, binding_key=b"s"*32, enabled=True)
        controls = open_mobile_model_owner_control(enabled=True, workspace=workspace, consent=consent)
        reader = open_first_party_context(enabled=True, owner_control=controls, assistant=self.store)
        self.assertIsNotNone(reader)
        tid = self.store.new_thread("later phone thread")["id"]
        sessions = workspace._sessions
        invite = sessions.claim_invite(sessions.new_invite())
        self.assertTrue(sessions.approve_pair(sessions.pending_pair().pair_id, invite.comparison_code))
        device = sessions.redeem_claim(invite.claim_secret)
        self.assertTrue(workspace.replace_status_scope(device.device_id, thread_ids=frozenset((tid,)), confirmed=True))
        grant = consent.grant_send(device.device_id, tid, confirmed=True)
        with consent.submission(received_on=endpoint, origin=endpoint.origin, session_secret=device.session_secret,
                csrf_secret=device.csrf_secret, thread_id=tid, consent_reference=grant.reference) as authority:
            self.assertIsNotNone(authority)
        def start(text):
            op = str(uuid4())
            self.assertTrue(self.store.begin_mobile_model_turn(tid, op, text,
                            origin_binding=authority.origin_binding)["created"])
            attempt = self.store.claim_mobile_model_turn(tid, op, origin_binding=authority.origin_binding,
                                                         expected_attempts=0)["attempt_id"]
            self.assertIsNotNone(attempt)
            return TrustedTurnSelection(tid, op, attempt, digest(text))
        prior = start("earlier genuinely sent by this phone")
        self.assertEqual(self.store.complete_mobile_model_turn(tid, prior.operation_id, prior.attempt_id,
               "earlier actual assistant reply", origin_binding=authority.origin_binding)["state"], "complete")
        current = start("fresh phone message")
        preview = reader.preview(authority, current)
        self.assertEqual(tuple(x.text for x in preview.candidates), ("earlier genuinely sent by this phone",))
        direct = read_mobile_model_context(self.store, current, enabled=True)
        self.assertEqual([x["text"] for x in direct.history], ["fresh phone message"])
        chosen = replace(current, prior_user_texts=(SelectedPriorUserText(self.fake_mid, digest(self.reminder)),))
        self.assertIsNone(reader.approve(authority, chosen, confirmed=True))
        self.assertIsNone(read_mobile_model_context(self.store, chosen, enabled=True))
        authentic = replace(current, prior_user_texts=(preview.candidates[0].source,))
        token = reader.approve(authority, authentic, confirmed=True)
        self.assertIsNotNone(token)
        allowed = reader.consume(authority, token)
        self.assertEqual([x["text"] for x in allowed.history],
                         ["earlier genuinely sent by this phone","fresh phone message"])
