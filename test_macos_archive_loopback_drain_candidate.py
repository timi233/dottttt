"""Actual ordinary offline serve() lifecycle, held synthetic child, source only.

No installed route or new server API. Only ephemeral private 127.0.0.1
listener and fixed disposable rows. The per-instance test adapter demonstrates
request custody across the existing real shutdown stack, not production wiring.
"""
from array import array
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from threading import Event, Lock, Thread, current_thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_store import AssistantStore
from ordinary_native_text_owner import NativeWorkspacePin
from ordinary_request_drain import OrdinaryDrainResult, OrdinaryRequestDrain, OrdinaryStorageClosing
from ordinary_shutdown_ui import OrdinaryShutdownSignal, OrdinaryShutdownState as State
import server
from test_macos_archive_owner_integration_candidate import _BODY, _CHILD, _marker
from test_macos_archive_pin_owner_candidate import _LOCK_PROBE


_REMINDER = "/api/assistant/reminders"
_DRAFT = "/api/assistant/drafts"
_ACTION = "/api/assistant/actions"
_FUTURE = "2099-01-01T00:00:00+00:00"


class _RetireFixtureLoop(Exception):
    pass


def _probe(path, busy):
    result = subprocess.run([sys.executable,"-IBS","-c",_LOCK_PROBE,str(path)],
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        env={"LC_ALL":"C"},cwd=path.parent,close_fds=True,timeout=5)
    if result.returncode != (0 if busy else 3):
        raise AssertionError("actual SQLite/service lock did not match expected custody")


class _LoopbackArchiveFixture:
    """One-shot review harness, not a general listener, handler or archive API."""
    def __init__(self, db):
        self.__db = db
        self.__service_lock = db.with_name(db.name+".service-lock")
        self.__lock = Lock()
        self.__ready = Event()
        self.__tick_entered = Event()
        self.__tick_release = Event()
        self.__tick_thread = self.__tick_store = None
        self.__tick_returned = Event()
        self.__http_reply_entered = Event()
        self.__reply_release = Event()
        self.__pending = Event()
        self.__drained = Event()
        self.__body = Event()
        self.__child_release = Event()
        self.__finished = Event()
        self.__accepted = {_DRAFT: Event(), _ACTION: Event()}
        self.__denied = {_DRAFT: Event(), _ACTION: Event()}
        self.__signal = None
        self.__requested = Event()
        self.__archive_requested = False
        self.__fault = None
        self.__port = None
        self.__children = 0
        self.__exit = None
        self.__receipt = None
        self.__uncertain = False
        self.__closes = []
        self.__owner = Thread(target=self._own, name="fixture-ordinary-loopback-owner")
        self.__owner.start()
        if not self.__ready.wait(8) or self.__port is None:
            self.cleanup()
            raise AssertionError("actual ordinary fixture did not start")

    @property
    def port(self):
        return self.__port

    def status(self):
        with self.__lock:
            return (self.__signal.state() if self.__signal else None,
                    self.__children,self.__exit,self.__receipt,tuple(self.__closes),self.__fault)

    def _request_retire(self, *, archive):
        with self.__lock:
            if self.__requested.is_set():
                return False
            if self.__signal is None:
                if archive:
                    return False  # no archive on a not-yet-ready owner
                self.__requested.set()
                return True
            if not self.__signal.request():
                return False
            self.__archive_requested=archive
            self.__requested.set()
            return True

    def request_archive_and_close(self):
        # Explicit synthetic-only request. Plain shutdown/cleanup does not
        # silently select a child operation even if readiness arrived late.
        return self._request_retire(archive=True)

    def request_close(self):
        return self._request_retire(archive=False)

    def _own(self):
        # Capture the real nested scheduler thread/Store at its actual tick.
        # The pause is testing coordination only; stop/join happens in the
        # original server.serve ExitStack, not via an invented scheduler.
        original_tick = AssistantStore.tick
        fixture = self
        def observed_tick(store,*args,**kwargs):
            if current_thread().name == "local-reminders" and not fixture.__tick_entered.is_set():
                fixture.__tick_store = store
                fixture.__tick_thread = current_thread()
                fixture.__tick_entered.set()
                if not fixture.__tick_release.wait(12):
                    raise AssertionError("fixture tick release missing")
                try:
                    return original_tick(store,*args,**kwargs)
                finally:
                    fixture.__tick_returned.set()
            return original_tick(store,*args,**kwargs)
        try:
            with patch.object(AssistantStore,"tick",observed_tick):
                server.serve(self.__db,0,on_ready=self._on_ready,
                             _native_text_store=server._NATIVE_TEXT_STORE)
        except BaseException as exc:
            with self.__lock:
                self.__fault = type(exc).__name__
                self.__receipt = "unknown"
            if self.__signal is not None:
                self.__signal.request()
                self.__signal.report(State.NOT_CONFIRMED)
        else:
            # Real serve() returned only after its actual ExitStack and
            # server_close. A completed shutdown is separate from the
            # observer's earlier unknown archive receipt.
            if self.__signal is not None:
                self.__signal.request()
                with self.__lock:
                    confirmed = (self.__drained.is_set() and self.__fault is None
                                 and (not self.__children or self.__exit is not None)
                                 and self.__closes==["workbench+inbox","markdown","store","pin","listener"])
                    if self.__archive_requested:
                        self.__receipt = ("synthetic-exit" if confirmed and self.__exit==0
                                          and not self.__uncertain else "unknown")
                    else:
                        self.__receipt = "not-started"
                self.__signal.report(State.CLOSED if confirmed else State.NOT_CONFIRMED)
        finally:
            self.__ready.set(); self.__finished.set()

    def _on_ready(self,httpd):
        wb,store,actions = httpd.workbench,httpd.assistant.store,httpd.assistant.actions
        pin=getattr(store,"_ordinary_native_text_pin",None)
        if (type(httpd) is not server.ThreadingHTTPServer or httpd.RequestHandlerClass is not server.Handler
                or httpd.server_address != ("127.0.0.1",httpd.server_port) or wb.model is not None
                or type(pin) is not NativeWorkspacePin or not pin.current()
                or not httpd._native_text_lifetime.is_set() or not wb.owner.in_transaction
                or not wb.worker.is_alive()):
            raise AssertionError("expected actual ordinary private offline service")
        if not self.__tick_entered.wait(5) or self.__tick_store is not store:
            raise AssertionError("real ordinary scheduler not observed")
        signal,drain = OrdinaryShutdownSignal(),OrdinaryRequestDrain()
        signal._bind_loopback_port(httpd.server_port)
        original_serve,original_actions = httpd.serve_forever,httpd.service_actions
        accepted,denied=self.__accepted,self.__denied
        reply_entered,reply_release=self.__http_reply_entered,self.__reply_release

        class ReviewHandler(server.Handler):
            def parse_request(handler):
                # Demonstrate accepted sockets that have not yet parsed their
                # headers. The production gate borrows only at do_GET/do_POST,
                # not from TCP acceptance. Late parsed requests are denied even
                # when the listener has already closed its listening socket.
                for path in (_DRAFT,_ACTION):
                    if handler.raw_requestline==f"POST {path} HTTP/1.1\r\n".encode():
                        accepted[path].set()
                return super().parse_request()

            def serve(handler):
                try:
                    with drain.borrow():
                        if signal.state() is State.RUNNING:
                            return super().serve()
                except OrdinaryStorageClosing:
                    pass
                handler.close_connection=True
                done=denied.get(handler.path)
                if done is not None:
                    done.set()

            # Both existing Handler aliases must be rebound to this borrow.
            do_GET=do_POST=serve

            def reply(handler,status,body,*args,**kwargs):
                if handler.command=="POST" and handler.path==_REMINDER and status==200:
                    # The actual ordinary API already returned its durable row;
                    # keep the admitted request alive before real HTTP reply.
                    reply_entered.set()
                    if not reply_release.wait(12):
                        raise AssertionError("fixture reply release missing")
                return super().reply(status,body,*args,**kwargs)

        def observe_exit():
            original_actions()
            if signal.wait_requested(timeout=0):
                raise _RetireFixtureLoop()

        def serve_owned(*a,**kw):
            try:
                original_serve(*a,**kw)
            except _RetireFixtureLoop:
                pass
            finally:
                signal.request()
                while drain.seal_and_wait(timeout=.05) is OrdinaryDrainResult.CUSTODY_RETAINED:
                    signal.report(State.CUSTODY_RETAINED)
                    self.__pending.set()
                self.__drained.set()

        def close_mark(name,method):
            # Store methods remain the original actual closes on the service
            # owner. Verify the thread-affine Workbench service-lock remains
            # held until after all same-database owners and the Pin release.
            def closed():
                if current_thread() is not self.__owner:
                    raise AssertionError("wrong actual service close owner")
                _probe(self.__service_lock,True)
                method()
                with self.__lock:
                    self.__closes.append(name)
            return closed

        original_runtime_close=close_mark("workbench+inbox",wb._close_runtime)
        def close_runtime_with_fixture():
            try:
                # The real server's finally has already cleared native text
                # lifetime, stopped and joined the actual scheduler. Workbench
                # normally joins and closes in one method; split only this
                # instance's test prelude before calling its unchanged original.
                if (current_thread() is not self.__owner or not self.__drained.is_set()
                        or httpd._native_text_lifetime.is_set() or self.__tick_thread.is_alive()
                        or not self.__tick_returned.is_set()):
                    raise AssertionError("actual request/scheduler custody not drained")
                wb.stop.set(); wb.wake.set(); wb.worker.join()
                if wb.worker.is_alive() or not wb.owner.in_transaction:
                    raise AssertionError("real worker or owner lease not quiescent")
                with self.__lock:
                    if not self.__archive_requested:
                        return
                signal.report(State.CUSTODY_RETAINED)
                store._db.execute("BEGIN IMMEDIATE")
                try:
                    with pin.archive_anchor_lease() as (cap,_):
                        self._held_fixture_child(cap)
                finally:
                    store._db.rollback()
            except BaseException as exc:
                with self.__lock:
                    self.__fault = type(exc).__name__
                    self.__uncertain = True
                # _held_fixture_child cannot escape before actual child wait;
                # a refusal before child also allows ordinary shutdown. This
                # is not a general fix for failure paths in product ExitStack.
            finally:
                original_runtime_close()

        original_socket_close=httpd.server_close
        def close_socket():
            original_socket_close()
            _probe(self.__service_lock,False)
            with self.__lock:
                self.__closes.append("listener")

        # Exact real service, per-instance review hooks only. No server.py
        # patch, production route, public listener or alternate provider.
        httpd.RequestHandlerClass=ReviewHandler
        httpd.service_actions,httpd.serve_forever=observe_exit,serve_owned
        wb._close_runtime=close_runtime_with_fixture
        actions.close=close_mark("markdown",actions.close)
        store.close=close_mark("store",store.close)
        pin.close=close_mark("pin",pin.close)
        httpd.server_close=close_socket
        with self.__lock:
            self.__signal=signal
            if self.__requested.is_set():
                signal.request()
            self.__port=httpd.server_port
        self.__ready.set()

    def _wait_actual_child(self,proc):
        while True:
            try:
                code=proc.wait()
                if type(code) is int:
                    with self.__lock:
                        self.__exit=code
                    return
            except BaseException:
                pass
            with self.__lock:
                self.__uncertain=True
                self.__receipt="unknown"
            Event().wait(.05)

    def _held_fixture_child(self,cap):
        info=os.fstat(cap)
        parent,child=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
        proc=None
        try:
            proc=subprocess.Popen([sys.executable,"-IBS","-c",_CHILD,
                str(child.fileno()),str(info.st_dev),str(info.st_ino)],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                env={"LC_ALL":"C"},close_fds=True,pass_fds=(child.fileno(),))
            with self.__lock:
                self.__children+=1
            child.close()
            parent.settimeout(5)
            _marker(parent,b"M")
            parent.setblocking(False)
            if parent.sendmsg([b"D"],[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array("i",[cap]))])!=1:
                raise AssertionError("fixture rights not delivered")
            parent.settimeout(5)
            _marker(parent,b"A")
            parent.setblocking(False)
            if parent.send(_BODY)!=len(_BODY):
                raise AssertionError("fixture token not delivered")
            parent.settimeout(5)
            _marker(parent,b"B")
            self.__body.set()
            self.__child_release.wait()
            if parent.send(b"R")!=1:
                raise AssertionError("fixture release failed")
        finally:
            try:
                try:
                    parent.close()
                finally:
                    child.close()
            finally:
                if proc is not None:
                    self._wait_actual_child(proc)

    def fixture_accepted(self,path):
        return self.__accepted[path].wait(5)

    def fixture_denied(self,path):
        return self.__denied[path].wait(5)

    def fixture_reply_held(self):
        return self.__http_reply_entered.wait(5)

    def fixture_pending_drain(self):
        return self.__pending.wait(5)

    def fixture_release_reply(self):
        self.__reply_release.set()

    def fixture_drained(self):
        return self.__drained.wait(5)

    def fixture_release_tick(self):
        self.__tick_release.set()

    def fixture_body_received(self,seconds=5):
        return self.__body.wait(seconds)

    def fixture_release_child(self):
        self.__child_release.set()

    def receipt(self,seconds):
        with self.__lock:
            if not self.__archive_requested:
                return "not-started"
        expired=not self.__finished.wait(seconds)
        with self.__lock:
            if expired:
                self.__uncertain=True
                self.__receipt="unknown"
            return self.__receipt

    def wait_closed(self,seconds):
        deadline=monotonic()+seconds
        if not self.__finished.wait(seconds):
            return False
        self.__owner.join(max(0,deadline-monotonic()))
        return not self.__owner.is_alive() and self.status()[0] is State.CLOSED

    def cleanup(self):
        self.fixture_release_reply(); self.fixture_release_tick(); self.fixture_release_child()
        self.request_close()
        self.__owner.join(8)
        if self.__owner.is_alive() or self.status()[0] is not State.CLOSED:
            raise AssertionError("ordinary review fixture did not really close")


@skipUnless(sys.platform=="linux" and hasattr(os,"geteuid") and os.geteuid()!=0,
            "real unprivileged Linux loopback/child lifetime witness only")
class LoopbackDrainControls(TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(TemporaryDirectory(prefix="pa-loopback-drain-"))).resolve()
        self.db=self.tmp/"synthetic.sqlite"
        self.db.touch(mode=0o600)
        self.service_lock=self.tmp/"synthetic.sqlite.service-lock"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self._outbound=self.enterContext(patch("assistant_api.AssistantAPI._model_response",
                                               side_effect=AssertionError("no model HTTP")))
        self.fixture=_LoopbackArchiveFixture(self.db)
        self.addCleanup(self.fixture.cleanup)

    def request(self,method,path,payload=None):
        port=self.fixture.port
        with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=8)) as conn:
            body=None if payload is None else json.dumps(payload).encode()
            headers={"Origin":f"http://127.0.0.1:{port}","Sec-Fetch-Site":"same-origin"}
            if body is not None:
                headers["Content-Type"]="application/json"
            conn.request(method,path,body,headers)
            response=conn.getresponse()
            return response.status,json.loads(response.read())

    def delayed(self,path):
        peer=socket.create_connection(("127.0.0.1",self.fixture.port),timeout=5)
        self.addCleanup(peer.close)
        peer.sendall(f"POST {path} HTTP/1.1\r\n".encode())
        self.assertTrue(self.fixture.fixture_accepted(path),"actual request not accepted")
        return peer

    def deliver_denied(self,peer,path,payload):
        port=self.fixture.port
        body=json.dumps(payload).encode()
        headers=(f"Host: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                 "Sec-Fetch-Site: same-origin\r\nContent-Type: application/json\r\n"
                 f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
        peer.sendall(headers+body)
        self.assertTrue(self.fixture.fixture_denied(path))
        try:
            self.assertEqual(peer.recv(4096),b"","sealed request unexpectedly got a response")
        except ConnectionResetError:
            pass  # refusal closes without parsing the unadmitted POST body
        peer.close()

    def test_plain_shutdown_never_selects_fixture_child(self):
        o=self.fixture
        status,body=self.request("GET","/api/assistant")
        self.assertEqual(status,200)
        self.assertFalse(body["model_enabled"])
        self.assertTrue(o.request_close())
        self.assertFalse(o.request_archive_and_close())
        self.assertTrue(o.fixture_drained())
        self.assertFalse(o.fixture_body_received(.05))
        self.assertFalse(o.wait_closed(.05))
        _probe(self.service_lock,True)
        o.fixture_release_tick()
        self.assertTrue(o.wait_closed(5))
        self.assertEqual(o.status(),(State.CLOSED,0,None,"not-started",
            ("workbench+inbox","markdown","store","pin","listener"),None))
        self.assertEqual(o.receipt(0),"not-started")
        _probe(self.service_lock,False)
        self.model.assert_not_called(); self._outbound.assert_not_called()

    def test_real_admitted_http_drains_before_scheduler_then_held_child_and_socket_close(self):
        o=self.fixture
        late_draft=self.delayed(_DRAFT)
        late_action=self.delayed(_ACTION)
        answer=[]; errors=[]
        def active_request():
            try:
                answer.append(self.request("POST",_REMINDER,{"text":"fixture future","due_at":_FUTURE,
                                                             "request_id":"a"*32}))
            except Exception as exc:
                errors.append(type(exc).__name__)
        caller=Thread(target=active_request)
        caller.start()
        try:
            self.assertTrue(o.fixture_reply_held())
            self.assertTrue(o.request_archive_and_close())
            self.assertTrue(o.fixture_pending_drain())
            self.assertEqual(o.status(),(State.CUSTODY_RETAINED,0,None,None,(),None))
            self.assertTrue(caller.is_alive())
            self.assertFalse(o.fixture_body_received(.05))
            _probe(self.service_lock,True)
            # Genuine completed original receipt, never re-post. The real
            # scheduler remains inside its captured tick; server's own join
            # must finish before our Workbench-close prelude can start a child.
            o.fixture_release_reply(); caller.join(5)
            self.assertFalse(caller.is_alive())
            self.assertEqual(errors,[])
            self.assertEqual(len(answer),1)
            self.assertEqual(answer[0][0],200)
            self.assertEqual((answer[0][1]["id"],answer[0][1]["text"],answer[0][1]["state"]),
                             ("a"*32,"fixture future","scheduled"))
            self.assertTrue(o.fixture_drained())
            self.assertFalse(o.fixture_body_received(.05))
            self.assertEqual(o.status()[1:3],(0,None))
            _probe(self.service_lock,True)
            o.fixture_release_tick()
            self.assertTrue(o.fixture_body_received())
            self.assertEqual(o.status()[:3],(State.CUSTODY_RETAINED,1,None))
            self.assertEqual(o.receipt(.05),"unknown")
            self.assertFalse(o.wait_closed(.05))
            self.assertFalse(o.request_close())
            self.assertFalse(o.request_archive_and_close())
            _probe(self.db,True); _probe(self.service_lock,True)
            # Socket accepted before shutdown, but the actual POST headers
            # arrive only after real request drain and child custody.
            self.deliver_denied(late_draft,_DRAFT,{"text":"must never be stored","request_id":"b"*32})
            self.assertEqual(o.status()[:4],(State.CUSTODY_RETAINED,1,None,"unknown"))
            o.fixture_release_child()
            self.assertEqual(o.receipt(5),"unknown")
            self.assertTrue(o.wait_closed(5))
            self.assertEqual(o.status(),(State.CLOSED,1,0,"unknown",
                ("workbench+inbox","markdown","store","pin","listener"),None))
            _probe(self.db,False); _probe(self.service_lock,False)
            # Even a parse-only daemon request from the prior listener's
            # accepted socket cannot touch the now-closed actual stores.
            self.deliver_denied(late_action,_ACTION,{"title":"must not create","text":"fixed literal",
                                                     "request_id":"c"*32})
        finally:
            o.fixture_release_reply(); o.fixture_release_tick(); o.fixture_release_child()
            caller.join(8)
        with closing(sqlite3.connect(self.db,timeout=0)) as db:
            self.assertEqual(db.execute("SELECT id,text,state FROM assistant_reminders").fetchall(),
                             [("a"*32,"fixture future","scheduled")])
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_drafts").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM local_markdown_actions").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_alerts").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_turn_operations").fetchone()[0],0)
        self.model.assert_not_called(); self._outbound.assert_not_called()
        self.assertEqual(set(self.tmp.iterdir()),{self.db,self.service_lock})


if __name__=="__main__":
    import unittest
    unittest.main()
