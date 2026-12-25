"""Real Linux WebKitGTK relay-page acceptance; use run_webkit_relay_draft.sh.

Only disposable loopback, an ephemeral browser session and generated inputs.
Observations contain route names and booleans, never headers or request bodies.
The host and mailbox are real; the desktop actor and offline signals are fixtures.
"""
from contextlib import ExitStack, closing
from ctypes import CDLL, c_char_p, c_int, c_size_t, c_void_p
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
from mobile_coordinator_mailbox import open_coordinator_mailbox
from mobile_coordinator_phone import ACK_ROUTE, open_coordinator_phone_adapter
from mobile_coordinator_service import _PhoneServer
from mobile_first_party_chat import REPLY_ROUTE, SEND_ROUTE
from mobile_first_party_host import _Server
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_pairing_owner import OwnerMobilePairing
from mobile_readonly_protocol import CLAIM_ROUTE, REDEEM_ROUTE
from mobile_sessions import MobileSessionStore


def require(ok, what):
    if not ok:
        raise AssertionError(what)


def bind(lib, name, result, *arguments):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, arguments
    return fn


class Browser:
    """Small GTK3/WebKitGTK 4.1 driver; no optional GI typelib or automation server."""
    def __init__(self, stack, cert):
        wk = CDLL("libwebkit2gtk-4.1.so.0")
        gtk = CDLL("libgtk-3.so.0")
        glib = CDLL("libglib-2.0.so.0")
        gio = CDLL("libgio-2.0.so.0")
        obj = CDLL("libgobject-2.0.so.0")
        ptr, string = c_void_p, c_char_p
        require(bind(gtk, "gtk_init_check", c_int, ptr, ptr)(None, None), "private GTK display unavailable")
        unref = bind(obj, "g_object_unref", None, ptr)
        ctx = bind(wk, "webkit_web_context_new_ephemeral", ptr)()
        require(ctx, "ephemeral WebKit context unavailable")
        stack.callback(unref, ctx)
        leaf = bind(gio, "g_tls_certificate_new_from_file", ptr, string, ptr)(os.fsencode(cert), None)
        require(leaf, "fixture leaf not loaded")
        stack.callback(unref, leaf)
        bind(wk, "webkit_web_context_allow_tls_certificate_for_host", None, ptr, ptr, string)(
            ctx, leaf, b"127.0.0.1")
        self.view = bind(wk, "webkit_web_view_new_with_context", ptr, ptr)(ctx)
        window = bind(gtk, "gtk_window_new", ptr, c_int)(0)
        require(window and self.view, "WebKit window not available")
        stack.callback(bind(gtk, "gtk_widget_destroy", None, ptr), window)
        bind(gtk, "gtk_window_set_default_size", None, ptr, c_int, c_int)(window, 390, 844)
        bind(gtk, "gtk_container_add", None, ptr, ptr)(window, self.view)
        bind(gtk, "gtk_widget_show_all", None, ptr)(window)
        self._loop = bind(glib, "g_main_context_iteration", c_int, ptr, c_int)
        self._load = bind(wk, "webkit_web_view_load_uri", None, ptr, string)
        self._title = bind(wk, "webkit_web_view_get_title", string, ptr)
        self._evaluate = bind(wk, "webkit_web_view_evaluate_javascript", None, ptr, string, c_size_t,
                              string, string, ptr, ptr, ptr)

    def spin(self, duration):
        end = monotonic() + duration
        while monotonic() < end:
            if not self._loop(None, False):
                sleep(.005)

    def navigate(self, url):
        self._load(self.view, url.encode())

    def act(self, source):
        b = source.encode()
        self._evaluate(self.view, b, len(b), None, None, None, None, None)

    def expect(self, expr, label):
        token = uuid4().hex
        end = monotonic() + 8
        while monotonic() < end:
            self.act("if (" + expr + ") document.title=" + json.dumps(token))
            self.spin(.05)
            if self._title(self.view) == token.encode():
                return
        raise AssertionError(label)  # no page text, secrets or raw expressions


class RelayPageHost(_Server):
    # Same page bundle and coordinator HTML mount, same bounded request parser;
    # this fixture does not implement the desktop mTLS release service.
    configure_phone = _PhoneServer.configure_phone


class Observed:
    def __init__(self, adapter, origin):
        self.adapter, self.origin = adapter, origin
        self.drop = Event()
        self.lock, self.events, self.receipts = Lock(), [], []

    def reply(self, **kwargs):
        headers = {k.lower(): v for k, v in kwargs["headers"]}
        same = (headers.get("origin") == self.origin and headers.get("sec-fetch-site") == "same-origin"
                and headers.get("sec-fetch-mode") == "same-origin" and headers.get("sec-fetch-dest") == "empty"
                and headers.get("referer") in (None, self.origin + "/"))
        route = kwargs["raw_target"]
        if route == BOOTSTRAP_ROUTE:
            require(kwargs["body"] == b"{}", "empty scope check carried content")
        with self.lock:
            self.events.append((route, same))
        if self.drop.is_set():
            raise TimeoutError
        result = self.adapter.reply(**kwargs)
        with self.lock:
            self.receipts.append((route, result.status))
        return result

    def paths(self):
        with self.lock:
            require(all(valid for _, valid in self.events), "unexpected origin or referrer on browser POST")
            return [path for path, _ in self.events]


def anonymous_origin_controls(server, cert, observer):
    # Benign empty requests only: no cookies or invite, no connection outside this fixture.
    # Both are rejected by the normal parser *before* a pairing/chat adapter is called.
    client_tls = ssl.create_default_context(cafile=str(cert))
    port = server.server_address[1]
    for origin in ("null", "https://127.0.0.1:" + str(1 if port != 1 else 2)):
        with closing(HTTPSConnection("127.0.0.1", port, context=client_tls, timeout=3)) as conn:
            conn.request("POST", BOOTSTRAP_ROUTE, b"{}", headers={"Origin": origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            require(response.status == 403 and not observer.paths(), "invalid origin reached the adapter")
            response.read()


def exercise(folder):
    cert, key = folder / "leaf.pem", folder / "leaf.key"
    subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=Disposable relay page", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)], stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    with ExitStack() as stack:
        active = Event()
        server = RelayPageHost(tls, active)
        stack.callback(server.server_close)
        sessions = MobileSessionStore(folder / "phone.sqlite", "workspace")
        stack.callback(sessions.revoke_all)
        owner = OwnerMobilePairing(sessions, private_transport_ready=active.is_set)
        leases = {}
        pair, chat = open_coordinator_phone_adapter(enabled=True, endpoint=server.endpoint, sessions=sessions,
                                                   resolve=lambda item: leases.get(item.device_id))
        origin = server.endpoint.origin
        pair, chat = Observed(pair, origin), Observed(chat, origin)
        server.configure_phone(pair, chat)
        active.set()
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        worker.start()

        def close():
            active.clear()
            server.refuse_and_disconnect()
            server.shutdown()
            worker.join(3)
            require(not worker.is_alive() and server.join_workers(3), "fixture did not drain")

        stack.callback(close)
        anonymous_origin_controls(server, cert, chat)
        browser = Browser(stack, cert)
        browser.navigate(origin + "/mobile/pair/")
        browser.expect("document.querySelector('#invite:not(:disabled)')?.getClientRects().length", "pair form")
        invite = owner.new_invitation(confirmed=True)
        browser.act("const e=document.querySelector('#invite'); e.value=" + json.dumps(invite.secret) +
                    ";e.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#claim-action').click()")
        browser.expect("document.querySelector('#compare-step:not([hidden])')?.getClientRects().length", "comparison")
        comparison = owner.snapshot().comparison
        browser.expect("document.querySelector('#comparison-code')?.textContent===" + json.dumps(comparison.code),
                       "visible comparison must agree with desktop")
        require(owner.approve(comparison, comparison.code), "owner comparison approval failed")
        browser.act("document.querySelector('#redeem-action').click()")
        browser.expect("document.querySelector('#connection-title')?.textContent==='未获得续聊权限'", "no default grant")
        require(pair.paths() == [CLAIM_ROUTE, REDEEM_ROUTE], "unexpected pairing actions")
        paired, = owner.snapshot().phones
        scope = dict(deployment="fixture", desktop="desk", device=paired.device_id, session="session",
                     workspace="workspace", thread_id=uuid4().hex, generation=uuid4().hex)
        desk, phone = object(), object()
        mailbox = stack.enter_context(closing(open_coordinator_mailbox(
            enabled=True, scope=scope, desktop=desk, phone=phone, expires=monotonic()+90,
            authorize=lambda *_: active.is_set())))
        leases[paired.device_id] = (scope["thread_id"], scope["generation"], mailbox, phone)
        browser.act("document.querySelector('#connection-action').click()")
        browser.expect("document.querySelector('[data-el=draft]:not(:disabled)')?.getClientRects().length",
                       "granted composer")
        offset = len(chat.paths())
        chat.drop.set()
        browser.act("""
            Object.defineProperty(navigator,'onLine',{get:()=>false,configurable:true});
            window.q=s=>document.querySelector('[data-el='+s+']');
            window.edit=text=>{q('draft').value=text;q('draft').dispatchEvent(new Event('input',{bubbles:true}))};
            edit('未发原稿');q('send').click();
        """)
        browser.expect("q('state').textContent==='草稿未发送' && q('draft').value==='未发原稿' && !q('draft').disabled",
                       "known offline left an editable unsent draft")
        require(chat.paths()[offset:] == [BOOTSTRAP_ROUTE], "offline probe sent content")
        require(mailbox.desktop_exchange(desk, "poll", {"scope": scope})["state"] == "idle", "unexpected delivery")
        chat.drop.clear()
        browser.act("edit('改后原文');delete navigator.onLine;dispatchEvent(new Event('online'))")
        browser.spin(.3)
        require(chat.paths()[offset:] == [BOOTSTRAP_ROUTE], "reconnect sent automatically")
        browser.act("q('send').click()")
        browser.expect("q('state').textContent==='等待电脑接收'", "explicit send acknowledgement")
        claim = mailbox.desktop_exchange(desk, "poll", {"scope": scope})
        require(claim["prompt"] == "改后原文", "wrong submitted draft")
        require(chat.paths()[offset:] == [BOOTSTRAP_ROUTE, BOOTSTRAP_ROUTE, SEND_ROUTE], "not exactly one send")
        # A genuine ACK releases one operation's mailbox slot. It says
        # nothing about permission to start the next operation.
        answer = "合成回复，仅为验证继续提问的授权。"
        def complete(claim):
            op = claim["operation_id"]
            select = {"scope": scope, "operation_id": op}
            require(mailbox.desktop_exchange(desk, "ready", select)["state"] == "ready", "exact ready")
            require(mailbox.desktop_exchange(desk, "publish", dict(select, reply=answer))["state"] == "accepted",
                    "exact publish")
            browser.act("q('check').click()")
            browser.expect("q('reply').textContent===" + json.dumps(answer) +
                           "&&q('again').getClientRects().length", "exact acknowledged reply rendered")
            require(mailbox.status(phone, op) == "acknowledged", "browser did not release exact slot")
            return op

        first = complete(claim)
        before = chat.paths()
        chat.drop.set()
        browser.act("q('again').click()")
        browser.expect("q('draft').disabled&&!q('again').disabled&&q('again').getClientRects().length"
                       "&&q('reply').textContent===" + json.dumps(answer) +
                       "&&document.querySelector('#connection-title').textContent==='暂时无法核对续聊权限'",
                       "confirmed ACK with offline scope falsely opened new editor")
        require(chat.paths() == before + [BOOTSTRAP_ROUTE], "continuation made a write or no explicit check")
        chat.drop.clear()
        browser.act("dispatchEvent(new Event('online'))")
        browser.spin(.25)
        require(chat.paths() == before + [BOOTSTRAP_ROUTE], "online event probed or sent automatically")
        browser.act("q('again').click()")
        browser.expect("!q('draft').disabled&&!q('draft').value&&"
                       "q('previousReply').textContent===" + json.dumps(answer), "new same-scope editor")
        require(chat.paths() == before + [BOOTSTRAP_ROUTE] * 2, "explicit continue should only bootstrap")
        browser.act("edit('第二条合成消息');q('send').click()")
        browser.expect("q('state').textContent==='等待电脑接收'", "only explicit second send")
        claim = mailbox.desktop_exchange(desk, "poll", {"scope": scope})
        require(claim["prompt"] == "第二条合成消息" and claim["operation_id"] != first, "second prompt reused slot")
        complete(claim)
        require(chat.paths() == before + [BOOTSTRAP_ROUTE] * 2 + [SEND_ROUTE, REPLY_ROUTE, ACK_ROUTE],
                "unexpected write or read in second operation")

        # Revoke the actual phone session and retire its exact scope before
        # the confirmed second reply's immediate continuation (fresh proof).
        def retire(device):
            require(device == paired.device_id, "unexpected revocation device")
            mailbox.revoke()
            leases.clear()
            return True
        require(pair.adapter.revoke(paired, confirmed=True, retire=retire), "owner revocation failed")
        before = chat.paths()
        browser.act("q('again').click()")
        browser.expect("q('draft').disabled&&!q('draft').value&&!q('question').textContent&&"
                       "!q('reply').textContent&&!q('previousReply').textContent&&"
                       "document.querySelector('#connection-title').textContent==='续聊权限或回复未能确认'",
                       "fresh confirmed ACK invited new draft after owner revoked grant")
        require(chat.paths() == before + [BOOTSTRAP_ROUTE], "revocation check wrote or failed to query")
        with chat.lock:
            require(chat.receipts[-1] == (BOOTSTRAP_ROUTE, 403), "expected actual revoked-scope denial")
        print("ACTUAL_WEBKIT relay continuation: confirmed ACK remained read-only offline; two explicit SEND,"
              " exact original ACK; revoked phone denied before composing; no automatic check/send.", flush=True)
        browser.expect("performance.getEntriesByType('resource').every(x=>new URL(x.name).origin===location.origin)",
                       "document fetched a non-owner resource")


if __name__ == "__main__":
    loopback_only_linux()
    require(os.environ.get("DOT_TEST_PARENT_MNTNS") not in (None, os.readlink("/proc/self/ns/mnt"))
            and os.environ.get("DISPLAY") in (":321", "127.0.0.1:321") and os.environ.get("HOME") == "/tmp/home",
            "use the private display launcher")
    with TemporaryDirectory() as root:
        exercise(Path(root))
    print("PASS: Linux WebKitGTK relay pairing and draft recovery; explicit sends only; invalid origins refused.")
