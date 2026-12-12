"""Disposable literal-loopback evidence, NOT an HTTP API or authentication.

Run only inside an isolated Linux network namespace. The synthetic role
selectors are public test harness switches, not security credentials. No
production caller mounts this, and nobody should deploy it. The broker
could see this one synthetic message. There is no E2EE or persistence here.
"""
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import re
import socket
import ssl
import sys
from threading import Lock, Thread
from time import monotonic, sleep

from assistant_store import AssistantStore
from evidence.mobile.outbound_coordinator_fixture import (
    Dispatch, FixtureIdentities, FixtureScope, MAX_TEXT_BYTES, State, _as_text, open_fixture,
)
from evidence.mobile.outbound_desktop_handoff_fixture import FixtureApproval, open_adapter, open_fixture_owner
from mobile_readonly_protocol import _fetch_fields, _fields, _same_origin_fetch, _unique_object


PHONE = "/_proof/phone/"
WORK = "/_proof/desk/"
PAGE = "/_proof/"
ASSET = "/_proof/app.mjs"
PHONE_HEADER = "x-fixture-phone"
DESK_HEADER = "x-fixture-desktop"
APPROVED_PHONE = "approved-synthetic-context"
LOCAL_WORKER = "approved-synthetic-worker"
QUESTION = "只处理这一条出站测试消息。"
ANSWER = "合成回复已由电脑保存。"
_PRIVATE = b"e" * 32
_ALLOWED_BODY = MAX_TEXT_BYTES + 512
_LENGTH = re.compile(r"[1-9][0-9]{0,4}\Z")
_DENIED = {"state": "denied"}
_CSP = "default-src 'none'; script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_PHONE_PATHS = frozenset(PHONE + p for p in ("status", "send", "read", "ack"))
_WORK_PATHS = frozenset(WORK + p for p in ("connect", "poll", "saved", "begin", "finish", "disconnect"))
_HTML = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>出站续聊 · 隔离验收</title>
<main aria-label="当前合成会话"><h1>当前会话</h1>
<output id="status" role="status">核对连接中</output>
<p><label for="text">本次消息</label><br>
<textarea id="text" rows="3" maxlength="8000" disabled></textarea></p>
<button id="send" type="button" disabled>发送消息</button>
<button id="check" type="button">检查连接</button>
<p id="reply" role="status" hidden></p><button id="ack" type="button" hidden>确认收到</button>
</main><script type="module" src="/_proof/app.mjs"></script></html>""".encode()
_JS = r"""
const el = name => document.getElementById(name);
const s = el('status'), text = el('text'), send = el('send'), reply = el('reply'), ack = el('ack');
const copy = {offline:'电脑未连接', idle:'电脑已连接', waiting:'送达尚未确认', unconfirmed:'送达尚未确认',
retryable:'请用原消息重试', processing:'电脑已保存，处理中', unknown:'是否送达未知', reply:'已回复',
acknowledged:'已确认收到', denied:'没有续聊权限', failed:'未生成回复', expired:'本次消息已过期'};
const sendStates = new Set(['offline','idle','waiting','unconfirmed','retryable','processing','reply','acknowledged']);
let checking = false, sending = false, shown = false, active = true;
async function wire(op, body = {}) {
  try {
    const r = await fetch('/_proof/phone/' + op, {method:'POST', mode:'same-origin', credentials:'omit',
      headers:{'Content-Type':'application/json'}, cache:'no-store', redirect:'error', body:JSON.stringify(body),
      signal:AbortSignal.timeout(2000)});
    return await r.json();
  } catch { return {state:'offline'} }
}
function paint(state) {
  s.textContent = copy[state] || copy.denied;
  const canSend = sendStates.has(state);
  if (text.disabled !== !canSend) text.disabled = !canSend;
  if (send.disabled !== (!canSend || sending)) send.disabled = !canSend || sending;
  if (!canSend) text.value = '';
  if (!['reply','acknowledged'].includes(state)) {
    reply.textContent = ''; reply.hidden = true; ack.hidden = true; shown = false;
  }
}
async function refresh() {
  if (checking || !active) return;
  checking = true;
  try {
    const state = (await wire('status')).state;
    if (!active) return;
    paint(state);
    if (state === 'reply' && !shown) {
      const result = await wire('read');
      if (active && result.state === 'reply' && typeof result.text === 'string') {
        reply.textContent = result.text; reply.hidden = false; ack.hidden = false; shown = true;
      } else if (active) paint(result.state);
    }
  } finally { checking = false }
}
send.onclick = async () => {
  if (sending || !text.value.trim()) return;
  sending = true; send.disabled = true;
  try { paint((await wire('send', {text:text.value})).state); }
  finally { sending = false; void refresh(); }
};
ack.onclick = async () => {
  const r = await wire('ack');
  paint(r.state); if (r.state === 'acknowledged') ack.hidden = true;
};
el('check').onclick = refresh;
const timer = setInterval(refresh, 170);
addEventListener('pagehide', () => { active = false; clearInterval(timer); text.value = ''; reply.textContent = ''; });
void refresh();
""".encode()


def require_isolation():
    if sys.platform != "linux":
        raise RuntimeError("this evidence requires a disposable Linux namespace with only loopback")
    rows = Path("/proc/self/net/dev").read_text(encoding="ascii").splitlines()[2:]
    interfaces = [row.split(":", 1)[0].strip() for row in rows]
    if interfaces != ["lo"]:
        raise RuntimeError("this evidence requires a disposable Linux namespace with only loopback")


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class Bridge:
    """Owns only fixture actors, current opaque handles, and counters in RAM."""

    def __init__(self, scope, *, realtime=False):
        self.scope = scope
        self.actors = FixtureIdentities(object(), object(), object())
        self._lock = Lock()
        self._time = 1_000
        started = monotonic() if realtime is True else None
        clock = (lambda: self._time) if started is None else (lambda: self._time + int(monotonic() - started))
        self.core = open_fixture(enabled=True, scope=scope, verified=self.actors, clock=clock)
        self._generation = self.core.grant(self.actors.owner, scope, confirmed=True)
        self._link = self.core.phone_connect(self.actors.phone, scope, self._generation).link
        self._lease = self._claim = self._ticket = None
        self.events = {}  # Exact fixed path → count; neither header values nor bodies are logged.

    def _phone_args(self):
        return self.actors.phone, self.scope, self._generation, self._link

    def _desk_args(self):
        return self.actors.desktop, self.scope, self._generation, self._lease

    def revoke(self):
        with self._lock:
            revoked = self.core.revoke(self.actors.owner, self.scope, self._generation, confirmed=True)
            self._lease = self._claim = self._ticket = None
            return revoked

    def expire_lease(self):
        with self._lock:
            self._time += 10
            self.core.tick()
            self._claim = self._ticket = None

    def _view(self, view):
        if view.state is State.DENIED:
            return 403, _DENIED
        return 200, {"state": view.state.value, "desktop_online": view.desktop_online}

    def apply(self, path, payload):
        with self._lock:
            self.events[path] = self.events.get(path, 0) + 1
            if path in _PHONE_PATHS:
                args = self._phone_args()
                if path == PHONE + "send":
                    return self._view(self.core.submit(*args, payload["text"]))
                if path == PHONE + "status":
                    return self._view(self.core.status(*args))
                if path == PHONE + "read":
                    receipt = self.core.read(*args)
                    if receipt is not None:
                        self._ticket = receipt.ticket
                        return 200, {"state": "reply", "text": receipt.text}
                if path == PHONE + "ack" and self._ticket is not None:
                    if self.core.acknowledge(*args, self._ticket):
                        self._ticket = None
                        return 200, {"state": "acknowledged"}
                return 403, _DENIED
            args = self._desk_args()
            if path == WORK + "connect":
                lease = self.core.desktop_connect(*args[:3])
                if lease is not None:
                    self._lease = lease
                    return 200, {"state": "online"}
            elif path == WORK + "poll":
                if self.core.heartbeat(*args):
                    dispatch = self.core.claim(*args)
                    if type(dispatch) is not Dispatch:
                        return 200, {"state": "empty"}
                    self._claim = dispatch.claim
                    return 200, {"state": "ready", "text": dispatch.text}
            elif path == WORK + "disconnect" and self.core.desktop_disconnect(*args):
                self._lease = self._claim = self._ticket = None
                return 200, {"state": "offline"}
            elif self._claim is not None:
                if path == WORK + "saved" and self.core.confirm_saved(*args, self._claim):
                    return 200, {"state": "saved"}
                if path == WORK + "begin" and self.core.begin_model(*args, self._claim):
                    return 200, {"state": "processing"}
                if path == WORK + "finish" and self.core.finish(*args, self._claim, payload["text"]):
                    self._claim = None
                    return 200, {"state": "finished"}
            return 403, _DENIED


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    # Explicitly suppress inherited logs/errors that might contain client input.
    def log_message(self, *_args):
        pass

    def handle_expect_100(self):
        self._deny()
        return False

    def _send(self, status, body, content="application/json"):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _deny(self):
        self._send(403, _json(_DENIED))

    def _headers(self):
        fields = _fields(tuple(self.headers.raw_items()))
        if (fields is None or fields.get("host") != self.server.authority
                or self.requestline != f"{self.command} {self.path} HTTP/1.1"):
            return None
        return fields

    def do_GET(self):
        fields = self._headers()
        if (fields is None or self.path not in (PAGE, ASSET) or "cookie" in fields
                or fields.get("content-length") not in (None, "0") or "content-type" in fields):
            return self._deny()
        if self.path == PAGE:
            return self._send(200, _HTML, "text/html; charset=utf-8")
        return self._send(200, _JS, "text/javascript; charset=utf-8")

    def do_POST(self):
        fields, path = self._headers(), self.path
        if (fields is None or path not in _PHONE_PATHS | _WORK_PATHS
                or fields.get("content-type") != "application/json" or "cookie" in fields):
            return self._deny()
        if path in _PHONE_PATHS:
            if (fields.get(PHONE_HEADER) != APPROVED_PHONE or DESK_HEADER in fields
                    or fields.get("origin") != self.server.origin
                    or not _same_origin_fetch(fields, _fetch_fields(fields), allowed_modes=("same-origin",))):
                return self._deny()
        elif (fields.get(DESK_HEADER) != LOCAL_WORKER or PHONE_HEADER in fields
              or "origin" in fields or _fetch_fields(fields)):
            return self._deny()
        length = fields.get("content-length", "")
        has_value = path in (PHONE + "send", WORK + "finish")
        if not _LENGTH.fullmatch(length) or not 1 <= int(length) <= (_ALLOWED_BODY if has_value else 2):
            return self._deny()
        try:
            body = self.rfile.read(int(length))
            if len(body) != int(length) or (not has_value and body != b"{}"):
                return self._deny()
            payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
            if type(payload) is not dict or set(payload) != ({"text"} if has_value else set()):
                return self._deny()
            if has_value and not (path == WORK + "finish" and payload["text"] is None):
                if _as_text(payload["text"]) is None:
                    return self._deny()
            status, response = self.server.bridge.apply(path, payload)
            self._send(status, _json(response))
        except (ValueError, RecursionError, UnicodeError):
            self._deny()

    def send_error(self, *_args, **_kwargs):
        self._deny()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, cert, key, bridge):
        require_isolation()
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self.tls.load_cert_chain(cert, key)
        self.bridge = bridge
        super().__init__(("127.0.0.1", 0), FixtureHandler)
        self.authority = "127.0.0.1:" + str(self.server_address[1])
        self.origin = "https://" + self.authority

    def server_bind(self):
        # Literal interface only, no reverse DNS needed in an isolated namespace.
        from socketserver import TCPServer
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def get_request(self):
        raw, peer = super().get_request()
        try:
            raw.settimeout(2)
            if peer[0] != "127.0.0.1":
                raise OSError("outside disposable fixture")
            return self.tls.wrap_socket(raw, server_side=True), peer
        except (OSError, ssl.SSLError):
            raw.close()
            raise

    def handle_error(self, _request, _address):
        pass  # No ambiguous error/log channel.


@contextmanager
def broker(cert, key, bridge):
    server = _Server(cert, key, bridge)
    runner = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
    runner.start()
    try:
        yield server
    finally:
        bridge.revoke()
        server.shutdown()
        runner.join(3)
        server.server_close()


def worker(db, ca, port, thread, turn):
    """Independent synthetic child; no bind/listen and one numeric TLS target."""
    require_isolation()
    port = int(port)
    allowed = ("127.0.0.1", port)

    def audit(event, args):
        if event == "socket.bind" or (event == "socket.connect" and args[1] != allowed):
            raise PermissionError("fixture outbound destination only")

    def never_listen(*_args, **_kwargs):
        raise PermissionError("fixture desktop does not listen")

    sys.addaudithook(audit)
    socket.socket.listen = never_listen
    trust = ssl.create_default_context(cafile=ca)

    def request(op, body=None):
        conn = HTTPSConnection(*allowed, timeout=3, context=trust)
        try:
            conn.request("POST", WORK + op, body=_json({} if body is None else body),
                         headers={"Content-Type": "application/json", DESK_HEADER: LOCAL_WORKER})
            response = conn.getresponse()
            data = response.read(_ALLOWED_BODY + 1)
            if (response.getheader("Content-Type") != "application/json"
                    or response.getheader("Cache-Control") != "no-store" or len(data) > _ALLOWED_BODY):
                raise RuntimeError("unexpected bounded fixture response")
            return response.status, json.loads(data)
        finally:
            conn.close()

    scope = FixtureScope("fixture-workspace", "fixture-phone", thread, turn)
    store = AssistantStore(db)
    try:
        issuer = object()
        fingerprint = sha256(QUESTION.encode()).digest()
        ctl = open_fixture_owner(enabled=True, store=store, scope=scope, owner_identity=issuer,
            verified_fixture_owner=_PRIVATE, prompt_sha256=fingerprint)
        authority = ctl.approve(issuer, FixtureApproval(scope, fingerprint, _PRIVATE, 1), confirmed=True)

        def provider(text):
            if text != QUESTION:
                raise AssertionError("synthetic provider only accepts the pinned text")
            print("provider-started", flush=True)
            command = sys.stdin.readline().strip()
            if command == "revoke":
                assert ctl.revoke(issuer, authority, confirmed=True)
            elif command != "continue":
                return None
            return ANSWER

        adapter = open_adapter(enabled=True, store=store, owner=ctl, synthetic_provider=provider)
        if request("connect") != (200, {"state": "online"}):
            return 30
        print("desktop-connected", flush=True)
        until = monotonic() + 12
        while monotonic() < until:
            status, result = request("poll")
            if status != 200:
                return 31
            if result == {"state": "empty"}:
                sleep(.05)
                continue
            if set(result) != {"state", "text"} or result["state"] != "ready":
                return 32
            text = result["text"]
            receipt = adapter.accept(authority, scope, Dispatch(object(), text))
            if receipt is None or receipt.ack.duplicate or receipt.ack.state != "saved_not_started":
                request("disconnect")
                print("local-approval-denied", flush=True)
                return 0
            if request("saved") != (200, {"state": "saved"}) or request("begin") != (200, {"state": "processing"}):
                return 33
            settled = adapter.run_fresh(authority, scope, text, receipt._fresh)
            reply = adapter.read(authority, scope, text) if settled == "complete" else None
            status, _ = request("finish", {"text": reply})
            print("desktop-finished:" + str(status) + ":" + ("reply" if reply is not None else "none"), flush=True)
            sys.stdin.readline()  # Keep the synthetic desktop connected through phone read/ack.
            request("disconnect")
            return 0
        return 34
    finally:
        store.close()


if __name__ == "__main__":
    if len(sys.argv) != 7 or sys.argv[1] != "--worker":
        raise SystemExit("fixture child only")
    raise SystemExit(worker(*sys.argv[2:]))
