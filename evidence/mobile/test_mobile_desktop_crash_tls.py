r"""Process-loss gate for the actual phone pages and server.serve().

Run from the repository (Linux, existing Playwright, OpenSSL and Chromium):
    timeout -k 5s 90s env -i PATH="$PATH" LANG=C.UTF-8 HOME="$(mktemp -d)" PYTHONPATH="$PWD" \
        CHROME="$CHROME" DOT_TEST_PARENT_NETNS="$(readlink /proc/self/ns/net)" \
        unshare -Urn /bin/sh -ec '
            python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
            exec python3 -B evidence/mobile/test_mobile_desktop_crash_tls.py'

Only the spawned temporary desktop is killed. Browser and model connections
are real HTTP(S) on isolated loopback. Native decisions are made via a private
test control pipe. No remote identity, real phone, Safari or model inference.
"""
from contextlib import closing, contextmanager
import json
import multiprocessing
import os
from pathlib import Path
from queue import Queue
import signal
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest

from playwright.sync_api import expect

from assistant_store import AssistantStore
from mobile_first_party_chat import SEND_ROUTE, REPLY_ROUTE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE, BROWSER_CSRF_HEADER
from server import DesktopMobileLoopback, serve
import test_mobile_first_party_host_tls as phone
import test_mobile_first_party_pair_page_tls as pair
import test_mobile_first_party_pair_reset_tls as reset
from test_mobile_local_provider_composed import _ANSWER, _synthetic_provider
from test_mobile_rejoin_tls import require_loopback
from test_server_first_party_mobile_tls import BASE, desktop


FIRST = "第一次在电脑重启之前发送。"
SECOND = "第二次在重新授权之后发送。"
PRIVATE = "未共享的测试会话。"


def _desktop(control, db, shared, cert, key, port):
    """Exercise the opt-in service, not a reimplementation of its routes."""
    require_loopback()
    owner, ready = Queue(), Queue()
    config = DesktopMobileLoopback(shared, cert, key, owner.put)
    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    worker = Thread(target=serve, args=(db, 0, "synthetic", url),
                    kwargs={"on_ready": ready.put, "mobile_loopback": config}, daemon=True)
    worker.start()
    httpd = ready.get(timeout=20)
    host = owner.get(timeout=2)
    try:
        control.send((os.getpid(), httpd.server_port, host.origin))
        while control.poll(30):
            command, arg = control.recv()
            if command == "stop":
                return
            if command == "invite":
                value = host.pairing.new_invitation(confirmed=True).secret
            elif command == "approve":
                value = host.pairing.approve(host.pairing.snapshot().comparison, arg)
            elif command == "count":
                value = len(host.pairing.snapshot().phones)
            else:
                device, = host.pairing.snapshot().phones
                if command == "share":
                    value = host.allow_status_for_thread(device, confirmed=True)
                elif command == "allow":
                    value = host.owner_controls.allow(device, shared, confirmed=True).state
                elif command == "revoke":
                    value = host.owner_controls.revoke(device, shared, confirmed=True)
                else:
                    raise AssertionError("unknown fixture-only control command")
            control.send(value)
        raise AssertionError("desktop owner control timed out")
    finally:
        httpd.shutdown()
        worker.join(10)
        if worker.is_alive():
            raise AssertionError("test desktop did not stop")
        control.close()


class MobileDesktopCrashTLS(unittest.TestCase):
    chromium = pair.ActualPairingPageTLS.chromium
    mobile = pair.ActualPairingPageTLS.mobile
    press_claim = pair.ActualPairingPageTLS.press_claim
    press_redeem = pair.ActualPairingPageTLS.press_redeem
    click_clear = reset.ActualInvalidCookieReset.click_clear
    send = phone.FirstPartyListenerTLS.send
    post = phone.FirstPartyListenerTLS.post

    def setUp(self):
        require_loopback()
        directory = Path(self.enterContext(TemporaryDirectory(prefix="dot-crash-"))).resolve()
        self.cert, self.key, self.pin = phone._make_tls_assets(directory)
        self.db = directory / "assistant.sqlite"
        with closing(AssistantStore(self.db)) as store:
            self.shared = store.new_thread("同一会话")["id"]
            self.other = store.new_thread("未选择")["id"]
            store.append(self.other, "user", PRIVATE)
            store.save_memory(PRIVATE)
        self.browser = self.chromium()

    @contextmanager
    def service(self, model_port):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        with parent, child:
            proc = context.Process(target=_desktop, args=(
                child, self.db, self.shared, self.cert, self.key, model_port))
            proc.start()
            child.close()
            try:
                self.assertTrue(parent.poll(25), "no desktop readiness")
                pid, port, origin = parent.recv()
                self.assertEqual(pid, proc.pid)
                self.assertNotEqual(pid, os.getpid())
                self.assertRegex(origin, r"^https://127\.0\.0\.1:[0-9]+$")

                def command(action, arg=None):
                    parent.send((action, arg))
                    self.assertTrue(parent.poll(5), "owner did not answer")
                    return parent.recv()

                yield SimpleNamespace(origin=origin, port=port, owner=command, process=proc)
            finally:
                if proc.is_alive():
                    try:
                        parent.send(("stop", None))
                        proc.join(15)
                    finally:
                        if proc.is_alive():
                            proc.kill()
                            proc.join(5)
                    self.assertEqual(proc.exitcode, 0)
                else:
                    self.assertEqual(proc.exitcode, -signal.SIGKILL)
                proc.close()

    def connect(self, host, page, *, repair=False):
        invitation = host.owner("invite")
        if repair:
            self.assertEqual(self.press_claim(page, host, invitation), (403, None))
            self.click_clear(page, host, 200)
            expect(page.get_by_role("status")).to_contain_text("已清除失效配对")
        self.assertEqual(self.press_claim(page, host, invitation)[0], 200)
        expect(page.locator("#redeem-action")).to_be_enabled()
        self.assertTrue(host.owner("approve", page.locator("#comparison-code").inner_text()))
        self.assertEqual(self.press_redeem(page, host), 200)
        page.wait_for_url(host.origin + pair.CHAT)
        expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
        self.assertTrue(host.owner("share"))
        with page.expect_response(host.origin + BOOTSTRAP_ROUTE) as limited:
            page.locator("#connection-action").tap()
        self.assertEqual(limited.value.status, 403)
        expect(page.get_by_role("textbox")).to_be_disabled()
        self.assertEqual(host.owner("allow"), "allowed")
        with page.expect_response(host.origin + BOOTSTRAP_ROUTE) as granted:
            page.locator("#connection-action").tap()
        self.assertEqual(granted.value.status, 200)
        expect(page.get_by_role("textbox")).to_be_enabled()
        return granted.value.json()

    def check_history(self, host, expected):
        for thread, rows in ((self.shared, expected), (self.other, [("user", PRIVATE)])):
            code, payload = desktop(host.port, BASE + "/" + thread)
            self.assertEqual(code, 200)
            self.assertEqual([(row["role"], row["text"]) for row in payload["messages"]], rows)

    def exercise(self, *, kill_during_call):
        started, release = Event(), Event()
        blocked_text = FIRST if kill_during_call else SECOND

        def respond(payload):
            if payload["messages"][-1]["content"] == blocked_text:
                started.set()
                return 200 if release.wait(12) else 503
            return 200

        expected = [("user", FIRST)]
        with _synthetic_provider(respond) as (port, calls):
            with self.service(port) as old:
                ctx, page, _, errors, requests, _ = self.mobile(self.browser, old, 390, 844)
                credentials = self.connect(old, page)
                stale, = ctx.cookies([old.origin])
                try:
                    with page.expect_request(old.origin + SEND_ROUTE) as sent:
                        self.send(page, FIRST)
                    packet = sent.value.post_data_json
                    self.assertEqual((packet["thread_id"], packet["prompt"]), (self.shared, FIRST))
                    if kill_during_call:
                        self.assertTrue(started.wait(6))
                    else:
                        expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                        expected.append(("assistant", _ANSWER))
                        # An intentional duplicate with the original grant must not cause a second call.
                        self.assertEqual(self.post(page, SEND_ROUTE, packet,
                            {BROWSER_CSRF_HEADER: credentials["send_csrf"]}), (200, {"state": "complete"}))
                    self.check_history(old, expected)
                    self.assertEqual(len(calls()), 1)
                    old.process.kill()
                    old.process.join(5)
                    self.assertEqual(old.process.exitcode, -signal.SIGKILL)
                finally:
                    if kill_during_call:
                        release.set()
                if kill_during_call:
                    expect(page.locator("[data-el=check]")).to_be_visible()
                    expect(page.locator("[data-el=reply]")).to_have_text("")

            with self.service(port) as new:
                self.check_history(new, expected)
                code, info = desktop(new.port, BASE + "/" + self.shared + "/turns/" + packet["operation_id"])
                self.assertEqual(code, 200)
                self.assertEqual(info["turn"]["attempts"], 1)
                self.assertFalse(info["turn"]["retryable"])
                if kill_during_call:
                    self.assertIn(info["turn"]["state"], ("running", "unknown"))
                    self.assertIsNone(info["turn"]["assistant_message"])
                else:
                    self.assertEqual(info["turn"]["state"], "complete")
                    self.assertEqual(info["turn"]["assistant_message"]["text"], _ANSWER)
                self.assertEqual(new.owner("count"), 0)
                self.assertTrue(ctx.cookies([new.origin]) == [stale], "stale cookie was not exercised")
                with page.expect_response(new.origin + BOOTSTRAP_ROUTE) as bootstrap:
                    page.goto(new.origin + pair.CHAT, wait_until="domcontentloaded")
                self.assertEqual(bootstrap.value.status, 403)
                expect(page.get_by_role("textbox")).to_be_disabled()
                page.locator("#connection-pair").tap()
                page.wait_for_url(new.origin + pair.PAIR)
                fresh = self.connect(new, page, repair=True)
                replacement, = ctx.cookies([new.origin])
                self.assertTrue(replacement["value"] != stale["value"], "old pairing reused")
                self.assertEqual(sum(r.url.endswith(SEND_ROUTE) for r in requests), 1 if kill_during_call else 2)
                for route, key in ((SEND_ROUTE, "send_csrf"), (REPLY_ROUTE, "reply_csrf")):
                    # Even new valid permissions must not rebind the original operation.
                    for proof in (credentials[key], fresh[key]):
                        self.assertEqual(self.post(page, route, packet,
                            {BROWSER_CSRF_HEADER: proof}), (403, phone.DENIED))
                self.check_history(new, expected)
                self.assertEqual(len(calls()), 1)
                try:
                    with page.expect_response(new.origin + SEND_ROUTE) as result:
                        self.send(page, SECOND)
                        if not kill_during_call:
                            self.assertTrue(started.wait(6))
                            self.assertTrue(new.owner("revoke"))
                            release.set()
                    followup = result.value.request.post_data_json
                    self.assertEqual(followup["thread_id"], self.shared)
                    self.assertNotEqual(followup["operation_id"], packet["operation_id"])
                    expected.append(("user", SECOND))
                    if kill_during_call:
                        self.assertEqual(result.value.status, 200)
                        expect(page.locator("[data-el=reply]")).to_have_text(_ANSWER)
                        expected.append(("assistant", _ANSWER))
                        self.assertTrue(new.owner("revoke"))
                    else:
                        self.assertEqual(result.value.status, 403)
                        self.assertEqual(result.value.headers["cache-control"], "no-store")
                        expect(page.get_by_role("textbox")).to_be_disabled()
                        expect(page.locator("[data-el=question]")).to_have_text("")
                        expect(page.locator("[data-el=reply]")).to_have_text("")
                    page.reload(wait_until="domcontentloaded")
                    expect(page.locator("#connection-title")).to_have_text("未获得续聊权限")
                    expect(page.get_by_role("textbox")).to_be_disabled()
                    expect(page.locator("[data-el=reply]")).to_have_text("")
                finally:
                    release.set()
                self.check_history(new, expected)
                self.assertFalse(errors)
                self.assertTrue(all(r.url.startswith((old.origin + "/", new.origin + "/")) for r in requests))

        with closing(AssistantStore(self.db)) as db:
            self.assertEqual([(r["role"], r["text"]) for r in db.history(self.shared)], expected)
            for entry in (packet, followup):
                state = db.turn_status(self.shared, entry["operation_id"])
                self.assertEqual(state["attempts"], 1)
                self.assertFalse(state["retryable"])
                self.assertEqual(state["user_message"]["text"], entry["prompt"])
                if entry["prompt"] == blocked_text:
                    self.assertIsNone(state["assistant_message"])
                else:
                    self.assertEqual(state["state"], "complete")
                    self.assertEqual(state["assistant_message"]["text"], _ANSWER)
        self.assertEqual([(path, req["messages"][1:]) for path, req in calls()],
                         [("/v1/chat/completions", [{"role": "user", "content": question}])
                          for question in (FIRST, SECOND)])
        print(json.dumps(dict(chromium=self.browser.version, synthetic=True, isolated=True,
                              desktop_processes=2, killed_during_call=kill_during_call,
                              revoked_during_second=not kill_during_call, provider_calls=2)))

    def test_crash_during_call_then_repair_and_continue(self):
        self.exercise(kill_during_call=True)

    def test_crash_after_receipt_then_repair_and_revoke_in_flight(self):
        self.exercise(kill_during_call=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
