"""Exact local draft/Markdown-preview admission and receipt routing.

These are API contract tests (the stores have independent persistence tests).
Calls are intentionally observed instead of granting authority via a fixture
preview, and neither the model nor an actual file action is run.
"""
from unittest import TestCase
from unittest.mock import Mock, call, patch

from pathlib import Path
from tempfile import TemporaryDirectory

from assistant_api import AssistantAPI, ROOT
from test_proposal_http import request
from test_task_alerts import running_httpd

KEY = "ab0123456789" * 2 + "abcdef01"


class LocalCreationReceiptAPI(TestCase):
    def setUp(self):
        self.store = Mock(spec=["draft", "draft_receipt", "decide"])
        self.actions = Mock(spec=["propose", "action_receipt", "decide"])
        self.api = AssistantAPI(self.store, actions=self.actions)
        self.draft = {"id": KEY, "state": "pending", "text": "synthetic draft"}
        self.action = {"id": KEY, "state": "pending", "title": "synthetic title",
                       "text": "synthetic body", "kind": "write_local_markdown_v1"}
        self.store.draft.return_value = self.draft
        self.store.draft_receipt.return_value = self.draft
        self.actions.propose.return_value = self.action
        self.actions.action_receipt.return_value = self.action

    def test_legacy_forms_preserve_original_validation_and_method(self):
        self.assertEqual(self.api.handle("POST", ROOT + "/drafts", {"text": " synthetic draft "}), self.draft)
        self.assertEqual(self.api.handle("POST", ROOT + "/actions",
                                         {"title": " synthetic title ", "text": "synthetic body\r\n"}), self.action)
        self.store.draft.assert_called_once_with("synthetic draft")
        self.actions.propose.assert_called_once_with(" synthetic title ", "synthetic body\r\n")
        self.store.decide.return_value = {"state": "approved"}
        self.actions.decide.return_value = {"state": "rejected"}
        self.assertEqual(self.api.handle("POST", ROOT + "/drafts",
                                         {"id": KEY, "approve": True}), {"state": "approved"})
        self.assertEqual(self.api.handle("POST", ROOT + "/actions",
                                         {"id": KEY, "binding": "f"*64, "approve": False}), {"state": "rejected"})
        self.store.decide.assert_called_once_with(KEY, True)
        self.actions.decide.assert_called_once_with(KEY, "f"*64, False)

    def test_exact_creation_and_readback_delegates_without_deciding_or_listing(self):
        draft_body = {"text": " synthetic draft ", "request_id": KEY}
        action_body = {"title": "synthetic title", "text": "synthetic body", "request_id": KEY}
        self.assertEqual(self.api.handle("POST", ROOT + "/drafts", draft_body), self.draft)
        self.assertEqual(self.api.handle("POST", ROOT + "/actions", action_body), self.action)
        self.assertEqual(self.api.handle("GET", ROOT + "/drafts/" + KEY), self.draft)
        self.assertEqual(self.api.handle("GET", ROOT + "/actions/" + KEY), self.action)
        self.assertEqual(self.store.mock_calls, [call.draft("synthetic draft", request_id=KEY),
                                                 call.draft_receipt(KEY)])
        self.assertEqual(self.actions.mock_calls, [call.propose("synthetic title", "synthetic body", request_id=KEY),
                                                   call.action_receipt(KEY)])

    def test_malformed_creation_keys_and_extra_decision_fields_never_dispatch(self):
        bad = (None, True, 1, 1.0, [], {}, "", KEY[:-1], KEY+"0", KEY.upper(),
               " "+KEY, KEY+" ", KEY+"\n", KEY[:-1]+"/", KEY[:-1]+"ａ", KEY[:-1]+"-")
        for key in bad:
            with self.subTest(key=key):
                for route, body in (("drafts", {"text": "synthetic", "request_id": key}),
                                    ("actions", {"title": "synthetic", "text": "synthetic", "request_id": key})):
                    with self.assertRaises(ValueError):
                        self.api.handle("POST", ROOT + "/" + route, body)
        for route, body in (
            ("drafts", {"text": "synthetic", "request_id": KEY, "approve": True}),
            ("drafts", {"id": KEY, "approve": True, "request_id": KEY}),
            ("drafts", {"text": " ", "request_id": KEY}),
            ("drafts", {"text": "a"*8001, "request_id": KEY}),
            ("actions", {"title": "synthetic", "text": "draft", "request_id": KEY, "binding": "a"*64}),
            ("actions", {"id": KEY, "binding": "a"*64, "approve": True, "request_id": KEY}),
            ("actions", {"title": "synthetic", "request_id": KEY}),
        ):
            with self.assertRaises(ValueError):
                self.api.handle("POST", ROOT + "/" + route, body)
        self.assertEqual(self.store.mock_calls, [])
        self.assertEqual(self.actions.mock_calls, [])

    def test_receipt_path_is_exact_read_only_and_no_other_transport_or_action(self):
        for kind in ("drafts", "actions"):
            exact = ROOT + "/" + kind + "/" + KEY
            variants = (exact+"/", exact+"?force=1", exact+"#fragment", exact.upper(),
                        exact[:-1]+"%30", "/api/mobile/" + kind + "/" + KEY,
                        ROOT + "/" + kind, exact[:-(len(KEY))]+KEY.upper())
            for route in variants:
                with self.subTest(route=route), self.assertRaises(ValueError):
                    self.api.handle("GET", route)
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                with self.subTest(method=method), self.assertRaises(ValueError):
                    self.api.handle(method, exact, {"approve": True, "id": KEY})
        disabled = AssistantAPI(self.store)
        with self.assertRaises(ValueError):
            disabled.handle("GET", ROOT + "/actions/" + KEY)
        with self.assertRaises(ValueError):
            disabled.handle("POST", ROOT + "/actions", {"title": "t", "text": "b", "request_id": KEY})
        self.assertEqual(self.store.mock_calls, [])
        self.assertEqual(self.actions.mock_calls, [])

    def test_conflict_or_missing_error_is_not_retried_as_legacy_creation(self):
        for route, owner, create, read, data in (
            ("drafts", self.store, "draft", "draft_receipt", {"text": "different", "request_id": KEY}),
            ("actions", self.actions, "propose", "action_receipt",
             {"title": "different", "text": "different", "request_id": KEY}),
        ):
            got = ValueError("synthetic exact lookup refused")
            getattr(owner, create).side_effect = got
            getattr(owner, read).side_effect = got
            with self.assertRaises(ValueError) as pending:
                self.api.handle("POST", ROOT + "/" + route, data)
            self.assertIs(pending.exception, got)
            with self.assertRaises(ValueError) as missing:
                self.api.handle("GET", ROOT + "/" + route + "/" + KEY)
            self.assertIs(missing.exception, got)
            self.assertEqual(len(owner.mock_calls), 2)

    def test_local_http_owner_origin_guard_applies_to_new_routes(self):
        with TemporaryDirectory() as folder, running_httpd(Path(folder) / "fixtures.db") as server:
            # Probe actual HTTP/Host/Origin routing; fake the *new store*
            # signatures only so this lane doesn't depend on merged schema.
            port = server.server_port
            with (patch.object(server.assistant.store, "draft", return_value=self.draft) as draft,
                  patch.object(server.assistant.store, "draft_receipt", return_value=self.draft, create=True) as receipt):
                path = ROOT + "/drafts"
                body = {"text": "synthetic draft", "request_id": KEY}
                self.assertEqual(request(port, path, body, origin="https://unrelated.invalid")[0], 403)
                self.assertEqual(request(port, path+"/"+KEY, origin="https://unrelated.invalid")[0], 403)
                draft.assert_not_called()
                receipt.assert_not_called()
                self.assertEqual(request(port, path, body), (200, self.draft))
                self.assertEqual(request(port, path+"/"+KEY), (200, self.draft))
                draft.assert_called_once_with("synthetic draft", request_id=KEY)
                receipt.assert_called_once_with(KEY)
                receipt.side_effect = ValueError("missing exact receipt")
                self.assertEqual(request(port, path+"/"+KEY)[0], 400)
