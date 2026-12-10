"""Synthetic HTTPS bridge for exact mobile same-thread submission and reply.

No production mount, exposed consent endpoint, real provider, account or phone.
CLI control uses the test parent's private pipes, never an HTTP route. The pipe
returns only ephemeral synthetic browser credentials; never log or persist it.
Run tests from the checkout: PYTHONPATH=. python3 -B evidence/mobile/test_mobile_model_continuation_tls.py
"""
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from http.client import HTTPSConnection
import json
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import unittest
from uuid import uuid4

from assistant_store import AssistantStore, TURN_ID
from mobile_model_context import MAX_CONTEXT_BYTES, MAX_TEXT_CHARS
from mobile_model_coordinator import (
    MobileModelCoordinator, TrustedMobileCompletedReplyRequest, TrustedMobileModelRequest,
)
from mobile_model_live_consent import MobileModelLiveConsent
from mobile_owner_workspace import open_mobile_owner_workspace
from mobile_readonly_protocol import (
    COOKIE_NAME, TrustedMobileEndpoint, _fields, _fetch_fields,
    _reply, _same_origin_fetch, _unique_object,
)
from server import Workbench
from test_mobile_browser_origin_contract import OPENSSL, _make_tls_assets
from test_mobile_protocol_actual_tls_bridge import _Fixture as _ReadOnlyTLS, _Handler as _ReadOnlyHandler


PAGE = "/fixture/mobile-model"
SUBMIT = PAGE + "/submit"
REPLY_PATH = PAGE + "/reply"
CSRF_HEADER = "X-Dot-Mobile-Csrf"
REPLY = "一条合成的手机续聊答复。"
DENIED = {"status": "denied"}
_THREAD = re.compile(r"[a-f0-9]{32}")
_CONSENT = re.compile(r"[a-f0-9]{64}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_COOKIE = re.compile(COOKIE_NAME + r"=([A-Za-z0-9_-]{43})")
_LENGTH = re.compile(r"[1-9][0-9]{0,4}")
_MAX_BODY = MAX_CONTEXT_BYTES + 1024
_INPUT = frozenset({"thread_id", "operation_id", "prompt", "consent_reference"})
_ACK = frozenset({"pending", "running", "complete", "failed", "unknown", "superseded", "expired"})
_HTML = b"<!doctype html><title>Mobile follow-up rehearsal</title><main>Sealed synthetic fixture</main>"


def _select(body):
    try:
        row = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        if type(row) is not dict or set(row) != _INPUT or any(type(v) is not str for v in row.values()):
            return None
        thread, operation, prompt, ref = (row[name] for name in
                                          ("thread_id", "operation_id", "prompt", "consent_reference"))
        if (not _THREAD.fullmatch(thread) or not TURN_ID.fullmatch(operation) or not _CONSENT.fullmatch(ref)
                or not prompt.strip() or "\0" in prompt or len(prompt) > MAX_TEXT_CHARS
                or len(prompt.encode("utf-8")) > MAX_CONTEXT_BYTES):
            return None
        return thread, operation, prompt, ref
    except (UnicodeError, ValueError, RecursionError):
        return None


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _deny():
    return _reply(403, _encode(DENIED))


@dataclass(frozen=True, repr=False)
class FixtureDevice:
    # Only the private test control process sees these. Never returned by HTTP.
    device_id: str
    thread_id: str
    consent_reference: str | None
    session_secret: str
    csrf_secret: str


class _Handler(_ReadOnlyHandler):
    def _request(self):
        self.close_connection = True
        bridge = self.server.bridge
        words = self.requestline.split(" ")
        if (len(words) != 3 or words[0] != self.command or words[2] != "HTTP/1.1"
                or self.client_address[0] != "127.0.0.1"):
            return self._deny()
        target = words[1]  # Use raw target, not BaseHTTPRequestHandler's normalized path.
        fields = _fields(tuple(self.headers.raw_items()))
        if fields is None or fields.get("host") != bridge.endpoint.authority:
            return self._deny()

        if self.command == "GET" and target == PAGE and fields.get("content-length") in (None, "0"):
            return self._respond(200, (
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(_HTML))), ("Cache-Control", "no-store"),
                ("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                                            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
            ), _HTML)
        if self.command != "POST" or target not in (SUBMIT, REPLY_PATH):
            return self._deny()

        origin = fields.get("origin")
        fetch = _fetch_fields(fields)
        length = fields.get("content-length", "")
        cookie = _COOKIE.fullmatch(fields.get("cookie", ""))
        csrf = fields.get(CSRF_HEADER.lower(), "")
        if (origin != bridge.origin or fetch and not _same_origin_fetch(
                fields, fetch, allowed_modes=("same-origin", "cors"))
                or fields.get("content-type") != "application/json"
                or not cookie or not _TOKEN.fullmatch(csrf)
                or not _LENGTH.fullmatch(length) or int(length) > _MAX_BODY):
            return self._deny()
        wanted = int(length)
        body = self.rfile.read(wanted)
        selected = _select(body) if len(body) == wanted else None
        actual = bridge.dispatch(target, selected, origin, cookie[1], csrf)
        return self._respond(actual.status, actual.headers, actual.body)

    do_GET = do_POST = do_OPTIONS = do_HEAD = _request


class _SocketFixture(_ReadOnlyTLS):
    def __init__(self, tls):
        super().__init__(tls)
        self.RequestHandlerClass = _Handler


class _Bridge:
    def __init__(self, assistant, owner, endpoint, readiness):
        self.assistant = assistant
        self.owner = owner
        self.endpoint = endpoint
        self.origin = endpoint.origin
        self.gate = Lock()
        self.readiness = readiness
        self.guard = MobileModelLiveConsent(owner._grants, endpoint=endpoint,
                                            binding_key=secrets.token_bytes(32), enabled=True)
        self._provider_calls = 0
        self._native_devices = {}

    @property
    def provider_calls(self):
        return self._provider_calls

    def _provider(self, ctx):
        # An intentionally inert provider. No I/O, and it cannot see credentials,
        # identifiers, unauthorized history, or user memory.
        self._provider_calls += 1
        if (type(ctx.history) is not tuple or len(ctx.history) != 1
                or ctx.history[0]["role"] != "user" or ctx.memory):
            raise RuntimeError("unexpected synthetic context shape")
        return REPLY

    def pair(self, thread_id, *, grant_model=False):
        """Trusted local in-process test control—not a browser route."""
        if type(thread_id) is not str or not _THREAD.fullmatch(thread_id) or type(grant_model) is not bool:
            raise ValueError("invalid synthetic fixture thread")
        with self.gate:
            pending = self.owner.pairing.new_invitation(confirmed=True)
            claim = self.owner.transport.claim(pending.secret, origin_acceptable=True) if pending else None
            shown = self.owner.pairing.snapshot().comparison
            if claim is None or not self.owner.pairing.approve(shown, claim.comparison_code):
                raise RuntimeError("synthetic owner pairing did not complete")
            # Read-only network redemption deliberately never returns CSRF. This
            # trusted fixture delivers it solely through a test-process pipe.
            paired = self.owner._sessions.redeem_claim(claim.claim_secret)
            if paired is None or not self.owner.replace_status_scope(
                    paired.device_id, thread_ids=frozenset({thread_id}), confirmed=True):
                raise RuntimeError("synthetic session did not get exact local scope")
            decision = self.guard.grant_send(paired.device_id, thread_id, confirmed=True) if grant_model else None
            if grant_model and decision is None:
                raise RuntimeError("synthetic owner consent was not created")
            result = FixtureDevice(paired.device_id, thread_id, decision.reference if decision else None,
                                   paired.session_secret, paired.csrf_secret)
            self._native_devices[(result.device_id, result.thread_id)] = result
            return result

    def grant_model(self, device):
        if type(device) is not FixtureDevice or self._native_devices.get((device.device_id, device.thread_id)) is not device:
            return None
        with self.gate:
            return self.guard.grant_send(device.device_id, device.thread_id, confirmed=True)

    def revoke_model(self, device):
        if type(device) is not FixtureDevice or self._native_devices.get((device.device_id, device.thread_id)) is not device:
            return False
        with self.gate:
            return self.guard.revoke_send(device.device_id, device.thread_id)

    def dispatch(self, target, selection, origin, session, csrf):
        if selection is None or target not in (SUBMIT, REPLY_PATH) or not self.gate.acquire(False):
            return _deny()
        thread, operation, prompt, consent = selection
        try:
            if not self.readiness.is_set():
                return _deny()
            with self.guard.submission(received_on=self.endpoint, origin=origin,
                    session_secret=session, csrf_secret=csrf, thread_id=thread,
                    consent_reference=consent) as authority:
                retained = authority
        except Exception:
            return _deny()
        finally:
            self.gate.release()
        if retained is None:
            return _deny()

        @contextmanager
        def authorize(request):
            # The coordinator owns this lock for short local operations, and
            # releases it before the deterministic provider is invoked.
            if (not self.readiness.is_set() or request.thread_id != thread
                    or request.operation_id != operation):
                yield None
                return
            with self.guard.revalidate(retained) as live:
                yield live.origin_binding if live is not None else None

        local = MobileModelCoordinator(self.assistant, authority_gate=self.gate,
                  authorize=authorize, local_provider=self._provider, enabled=True)
        if target == SUBMIT:
            request = TrustedMobileModelRequest(thread, operation, prompt, retained.origin_binding)
            ack = local.submit(request)
            # Public fixture ack exposes only state; no counts, tokens or text.
            if type(ack) is dict and type(ack.get("state")) is str and ack["state"] in _ACK:
                return _reply(200, _encode({"state": ack["state"]}))
        else:
            request = TrustedMobileCompletedReplyRequest(thread, operation, prompt, retained.origin_binding)
            # The fixture has one attempt and no retry endpoint. This count is
            # local, never accepted from the phone or included in the response.
            response = local.read_completed_reply(request, expected_attempts=1)
            if type(response) is str:
                return _reply(200, _encode({"text": response}))
        return _deny()


@contextmanager
def open_model_bridge(cert, key, assistant, workbench):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    ready = Event()
    with _SocketFixture(tls) as wire:
        endpoint = TrustedMobileEndpoint(f"https://127.0.0.1:{wire.server_port}")
        ready.set()
        owner = open_mobile_owner_workspace(enabled=True, assistant=assistant, workbench=workbench,
                private_transport_ready=ready.is_set, verify_private_directory=lambda _: True)
        try:
            bridge = _Bridge(assistant, owner, endpoint, ready)
            wire.bridge = bridge
            thread = Thread(target=wire.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
            thread.start()
            try:
                # No TLS trust exception: check against the disposable IP SAN.
                trust = ssl.create_default_context(cafile=str(cert))
                with socket.create_connection(("127.0.0.1", wire.server_port), timeout=2) as conn:
                    with trust.wrap_socket(conn, server_hostname="127.0.0.1"):
                        pass
                yield bridge
            finally:
                ready.clear()
                wire.shutdown()
                thread.join(timeout=4)
                if thread.is_alive():
                    raise RuntimeError("synthetic continuation listener did not stop")
        finally:
            ready.clear()
            if not owner.stop():
                raise RuntimeError("synthetic continuation owner did not stop")


@unittest.skipUnless(OPENSSL, "requires existing OpenSSL for the disposable certificate")
class MobileModelContinuationTLS(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory(prefix="mobile-model-fixture-")))
        self.cert, key, _ = _make_tls_assets(folder)
        path = folder / "assistant.sqlite"
        self.app = AssistantStore(path)
        self.addCleanup(self.app.close)
        wb = Workbench(path)
        self.addCleanup(wb.close)
        self.bridge = self.enterContext(open_model_bridge(self.cert, key, self.app, wb))
        self.trust = ssl.create_default_context(cafile=str(self.cert))
        self.thread = self.app.new_thread("仅保留在电脑上的合成标题")["id"]
        self.other = self.app.new_thread("不可见的另一条测试会话")["id"]
        self.app.append(self.other, "user", "另一条会话的合成正文")
        self.app.save_memory("不得进手机模型的合成偏好")
        self.prompt = "来自手机的合成问题，请接着聊。"
        self.operation = str(uuid4())

    def body(self, device, **changes):
        return dict(thread_id=device.thread_id, operation_id=self.operation, prompt=self.prompt,
                    consent_reference=device.consent_reference or "e" * 64) | changes

    def _call(self, target, device, *, payload=None, origin=True, csrf=True, headers=()):
        body = _encode(self.body(device) if payload is None else payload)
        port = int(self.bridge.origin.rsplit(":", 1)[1])
        with closing(HTTPSConnection("127.0.0.1", port, context=self.trust, timeout=3)) as conn:
            conn.putrequest("POST", target, skip_accept_encoding=True)
            conn.putheader("Content-Length", str(len(body)))
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Cookie", f"{COOKIE_NAME}={device.session_secret}")
            if origin is not None:
                conn.putheader("Origin", self.bridge.origin if origin is True else origin)
            if csrf is not None:
                conn.putheader(CSRF_HEADER, device.csrf_secret if csrf is True else csrf)
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders(body)
            reply = conn.getresponse()
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertIsNone(reply.getheader("Set-Cookie"))
            return reply.status, json.loads(reply.read())

    def test_denials_have_no_provider_or_desktop_side_effects(self):
        device = self.bridge.pair(self.thread, grant_model=True)
        unwritten = self.bridge.pair(self.thread, grant_model=False)
        for opts in ({"origin": None}, {"origin": "https://localhost:9"}, {"csrf": None},
                     {"csrf": "a"*43}, {"headers": (("Origin", self.bridge.origin),)},
                     {"headers": (("Host", self.bridge.endpoint.authority),)},
                     {"headers": (("Forwarded", "proto=https"),)},
                     {"headers": (("Sec-Fetch-Site", "same-site"), ("Sec-Fetch-Mode", "cors"),
                                  ("Sec-Fetch-Dest", "empty"))},
                     {"payload": self.body(device, attempt_id="a"*32)},
                     {"payload": self.body(device, origin_binding="a"*64)},
                     {"payload": self.body(device, prior_user_texts=[])},
                     {"payload": self.body(device, thread_id=self.other)}):
            self.assertEqual(self._call(SUBMIT, device, **opts), (403, DENIED))
        self.assertEqual(self._call(SUBMIT, unwritten), (403, DENIED))
        self.assertEqual(self._call(PAGE + "/grant", device), (403, DENIED))
        self.assertEqual(self.bridge.provider_calls, 0)
        with self.app._tx():
            count, = self.app._db.execute("SELECT count(*) FROM assistant_messages WHERE thread_id=?",
                                          (self.thread,)).fetchone()
        self.assertEqual(count, 0)

    def test_same_operation_reply_is_exact_scoped_and_revocable(self):
        a = self.bridge.pair(self.thread, grant_model=True)
        b = self.bridge.pair(self.thread, grant_model=True)
        self.assertEqual(self._call(REPLY_PATH, a), (403, DENIED))
        self.assertEqual(self._call(SUBMIT, a), (200, {"state": "complete"}))
        self.assertEqual(self._call(SUBMIT, a), (200, {"state": "complete"}))
        self.assertEqual(self._call(SUBMIT, a, payload=self.body(a, prompt=self.prompt + "改")),
                         (403, DENIED))
        self.assertEqual(self._call(REPLY_PATH, a), (200, {"text": REPLY}))
        self.assertEqual(self._call(REPLY_PATH, b), (403, DENIED))
        self.assertEqual(self._call(REPLY_PATH, b, payload=self.body(a)), (403, DENIED))
        self.assertEqual(self._call(REPLY_PATH, a, payload=self.body(a, prompt=self.prompt + "改")),
                         (403, DENIED))
        self.assertTrue(self.bridge.revoke_model(a))
        self.assertEqual(self._call(REPLY_PATH, a), (403, DENIED))
        new = self.bridge.grant_model(a)
        self.assertIsNotNone(new)
        self.assertEqual(self._call(REPLY_PATH, a, payload=self.body(a, consent_reference=new.reference)),
                         (403, DENIED))
        self.assertEqual(self.bridge.provider_calls, 1)
        with self.app._tx():
            actual = [tuple(row) for row in self.app._db.execute(
                "SELECT role,text FROM assistant_messages WHERE thread_id=? ORDER BY rowid", (self.thread,))]
        self.assertEqual(actual, [("user", self.prompt), ("assistant", REPLY)])


@contextmanager
def _open_disk(path, cert, key):
    store = AssistantStore(path)
    try:
        wb = Workbench(path)
        try:
            with open_model_bridge(cert, key, store, wb) as bridge:
                yield store, bridge
        finally:
            wb.close()
    finally:
        store.close()


def _pipe_fixture():
    """A bounded JSONL protocol on private test pipes; does not use a port for owner controls."""
    def tell(row):
        sys.stdout.write(json.dumps(row, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    with TemporaryDirectory(prefix="mobile-model-js-fixture-") as temp:
        folder = Path(temp)
        cert, key, pin = _make_tls_assets(folder)
        path = folder / "assistant.sqlite"
        known = None
        restart = True
        while restart:
            restart = False
            with _open_disk(path, cert, key) as (app, bridge):
                if known is None:
                    known = (app.new_thread("合成接力线程")["id"], app.new_thread("合成隔离线程")["id"])
                    app.append(known[1], "user", "不可见的合成隔离内容")
                    app.save_memory("不可见的合成记忆")
                tell({"kind": "ready", "origin": bridge.origin, "spki": pin,
                      "thread_id": known[0], "other_thread_id": known[1]})
                while True:
                    raw = sys.stdin.buffer.readline(8193)
                    if not raw or len(raw) > 8192 or not raw.endswith(b"\n"):
                        return
                    try:
                        row = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_object)
                    except (UnicodeError, ValueError, RecursionError):
                        tell({"kind": "denied"})
                        continue
                    action = row.get("action") if type(row) is dict else None
                    if action in ("stop", "restart") and set(row) == {"action"}:
                        restart = action == "restart"
                        if not restart:
                            tell({"kind": "stopped"})
                        break
                    if (action == "pair" and set(row) == {"action", "thread_id", "grant_model"}
                            and row["thread_id"] in known and type(row["grant_model"]) is bool):
                        device = bridge.pair(row["thread_id"], grant_model=row["grant_model"])
                        tell({"kind": "paired", "device": asdict(device)})
                        continue
                    if (action == "audit" and set(row) == {"action", "thread_id"}
                            and row["thread_id"] in known):
                        with app._tx():
                            total, = app._db.execute("""SELECT count(*) FROM assistant_turn_operations t
                                JOIN assistant_mobile_turn_origins m ON m.operation_id=t.id
                                WHERE t.thread_id=? AND t.state='complete' AND t.assistant_message_id IS NOT NULL""",
                                (row["thread_id"],)).fetchone()
                        tell({"kind": "audit", "provider_calls": bridge.provider_calls, "reply_rows": total})
                        continue
                    if (action in ("revoke", "grant") and set(row) == {"action", "device_id", "thread_id"}
                            and type(row["device_id"]) is str and row["thread_id"] in known):
                        device = bridge._native_devices.get((row["device_id"], row["thread_id"]))
                        if action == "revoke":
                            tell({"kind": "revoked", "ok": bridge.revoke_model(device)})
                        else:
                            grant = bridge.grant_model(device)
                            tell({"kind": "granted", "consent_reference": grant.reference if grant else None})
                        continue
                    tell({"kind": "denied"})


if __name__ == "__main__":
    if sys.argv[1:] == ["--pipe-fixture"]:
        try:
            _pipe_fixture()
        except (BrokenPipeError, KeyboardInterrupt):
            pass
        except Exception:
            # Do not include secrets, paths, prompts or traceback in pipe mode.
            raise SystemExit("sealed synthetic mobile fixture failed") from None
    else:
        unittest.main(verbosity=2)
