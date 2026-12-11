"""Operator workflow tests: no SDK, tenant, model, credentials, network, or DB."""
import io
import json
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import feishu_pilot as pilot


ENV = {
    "DOT_FEISHU_PLATFORM": "feishu", "DOT_FEISHU_APP_ID": "cli_fixture",
    "DOT_FEISHU_TENANT_KEY": "tenant_fixture", "DOT_FEISHU_OWNER_OPEN_ID": "ou_fixture",
    "DOT_FEISHU_CHAT_ID": "oc_fixture",
}
PLAN = {
    "version": 1, "platform": "feishu", "app_id": "cli_fixture", "tenant_key": "tenant_fixture",
    "owner_open_id": "ou_fixture", "chat_id": "oc_fixture", "delivery": "sdk-websocket",
    "chat_type": "p2p", "events": ["im.message.receive_v1"],
    "scopes": ["im:message.p2p_msg:readonly", "im:message:readonly"],
}
SECRET = "SYNTHETIC_SECRET_DO_NOT_ECHO"


def stream(profile):
    return io.BytesIO(json.dumps(profile).encode("utf-8"))


class RoutePreflightTests(unittest.TestCase):
    def cli(self, args, payload, env=None):
        out, err = io.StringIO(), io.StringIO()
        never = Mock(side_effect=AssertionError("offline boundary exceeded"))
        with ExitStack() as stack:
            for name in ("_require_safe_environment", "_private_db", "_local_workbench", "run_transport"):
                stack.enter_context(patch.object(pilot, name, never))
            result = pilot.main(args, env=ENV if env is None else env, out=out, err=err,
                                plan_input=payload, sdk_loader=never, http_loader=never)
        never.assert_not_called()
        text = out.getvalue() + err.getvalue()
        for value in ("cli_fixture", "tenant_fixture", "ou_fixture", "oc_fixture", SECRET):
            self.assertNotIn(value, text)
        return result, out.getvalue(), err.getvalue()

    def test_no_secret_needed_or_read_even_when_live_flag_set(self):
        class NoSecretRead(dict):
            def __getitem__(self, key):
                assert key != "DOT_FEISHU_APP_SECRET"
                return super().__getitem__(key)

            def get(self, key, *default):
                assert key != "DOT_FEISHU_APP_SECRET"
                return super().get(key, *default)
        env = NoSecretRead(ENV, DOT_FEISHU_APP_SECRET=SECRET, DOT_FEISHU_ENABLE="1")
        for configured in (ENV, env):
            rc, out, err = self.cli(["--preflight"], stream(PLAN), configured)
            self.assertEqual((rc, err), (0, ""))
            for claim in ("1..32", ".csv", "262144", "im.message.receive_v1",
                          "im:message.p2p_msg:readonly", "im:message:readonly", "not a permission grant"):
                self.assertIn(claim, out)

    def test_each_independent_selector_must_match(self):
        for key, value in (("platform", "lark"), ("app_id", "cli_other"), ("tenant_key", "tenant_other"),
                           ("owner_open_id", "ou_other"), ("chat_id", "oc_other")):
            with self.subTest(key=key):
                rc, _, _ = self.cli(["--preflight"], stream(dict(PLAN, **{key: value})))
                self.assertEqual(rc, 2)
        self.assertEqual(self.cli(["--preflight"], stream(dict(PLAN, platform="lark")),
                                  dict(ENV, DOT_FEISHU_PLATFORM="lark"))[0], 0)

    def test_only_supported_delivery_event_and_scopes(self):
        for key, values in (("delivery", ["webhook"]), ("chat_type", ["group"]),
                            ("events", [[], ["im.message.receive_v1", "other"], "im.message.receive_v1"]),
                            ("scopes", [[], PLAN["scopes"][:1], PLAN["scopes"] * 2,
                                        ["im:message:readonly"]*2, PLAN["scopes"]+["im:message"],
                                        [PLAN["scopes"][0], "im:resource"], [1, {}]])):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertEqual(self.cli(["--preflight"], stream(dict(PLAN, **{key: value})))[0], 2)
        self.assertEqual(self.cli(["--preflight"], stream(dict(PLAN, scopes=PLAN["scopes"][::-1])))[0], 0)

    def test_malformed_extra_duplicate_oversized_secret_and_missing_rejected_quietly(self):
        malformed = (b"", b"\xff", b"["*5120, b" " * 8193, b"[]", b"{}", b'{"version":1,"version":1}',
                     json.dumps(dict(PLAN, token=SECRET)).encode(), json.dumps(dict(PLAN, version=True)).encode(),
                     json.dumps(PLAN).replace('"version": 1', '"version": 1, "version": 1').encode(),
                     json.dumps({k:v for k,v in PLAN.items() if k != "owner_open_id"}).encode())
        for payload in malformed:
            self.assertEqual(self.cli(["--preflight"], io.BytesIO(payload))[0], 2)
        tty = Mock()
        tty.isatty.return_value = True
        self.assertEqual(self.cli(["--preflight"], tty)[0], 2)
        tty.read.assert_not_called()

    def test_live_requires_enable_and_mismatch_stops_before_every_side_effect(self):
        good = stream(PLAN)
        self.assertEqual(self.cli(["--run", "--require-route-plan"], good)[0], 2)
        self.assertEqual(good.tell(), 0)
        configured = dict(ENV, DOT_FEISHU_ENABLE="1", DOT_FEISHU_APP_SECRET=SECRET)
        rc, _, err = self.cli(["--run", "--require-route-plan", "--db", "nonexistent/pilot.sqlite3"],
                              stream(dict(PLAN, chat_id="oc_other")), configured)
        self.assertEqual(rc, 2)
        self.assertIn("differs from the reviewed plan", err)
        self.assertEqual(self.cli(["--check-config", "--require-route-plan"], stream(PLAN))[0], 2)


if __name__ == "__main__":
    unittest.main()
