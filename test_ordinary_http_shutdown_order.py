"""Actual ordinary backend/HTTP request shutdown, private synthetic workspace.

No test listener adapter, archive operation, actual model or public endpoint.
The pauses only hold existing real method calls at known local boundaries.
"""
from contextlib import closing
import http.client
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_store import AssistantStore
from server import Handler, ThreadingHTTPServer, serve
from unix_launcher import _OwnedService
from server import LoopbackPortUnavailable
from windows_launcher import Backend


_FUTURE = "2099-01-01T00:00:00+00:00"
_REMINDERS = "/api/assistant/reminders"
_DRAFTS = "/api/assistant/drafts"
_ACTIONS = "/api/assistant/actions"
# Separate real connection/process: don't close an extra SQLite fd to the
# service's database inode in its POSIX process while it is still active.
_PROBE = """
import sqlite3,sys
with sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None) as db:
    try:
        db.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        sys.exit(0 if exc.sqlite_errorcode==sqlite3.SQLITE_BUSY else 2)
    db.rollback()
sys.exit(3)
"""


class OrdinaryHTTPShutdownOrder(TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(TemporaryDirectory(prefix="pa-http-stop-"))).resolve()
        self.db=self.tmp/"synthetic.sqlite"
        self.service_lock=self.tmp/"synthetic.sqlite.service-lock"
        self.model=self.enterContext(patch("server.ask_model",side_effect=AssertionError("no model")))
        self.provider=self.enterContext(patch("assistant_api.AssistantAPI._model_response",
                                              side_effect=AssertionError("no provider")))

    def backend(self):
        backend=Backend(self.db,0)
        port=backend.start()
        self.addCleanup(backend.close)
        return backend,port

    @staticmethod
    def request(port,method,path,payload=None):
        body=None if payload is None else json.dumps(payload).encode()
        headers={"Origin":f"http://127.0.0.1:{port}","Sec-Fetch-Site":"same-origin"}
        if body is not None:
            headers["Content-Type"]="application/json"
        with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=8)) as client:
            client.request(method,path,body,headers)
            response=client.getresponse()
            return response.status,json.loads(response.read())

    def probe(self,busy):
        run=subprocess.run([sys.executable,"-IBS","-c",_PROBE,str(self.service_lock)],
                           stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           cwd=self.tmp,close_fds=True,timeout=5)
        self.assertEqual(run.returncode,0 if busy else 3)

    def in_thread(self,fn,result,errors):
        def work():
            try:
                result.append(fn())
            except Exception as exc:
                errors.append(type(exc).__name__)
        thread=Thread(target=work)
        thread.start()
        return thread

    def payload(self,key):
        return {"text":"fixture future","due_at":_FUTURE,"request_id":key*32}

    def rows(self,pairs):
        with closing(sqlite3.connect(self.db,timeout=0)) as db:
            self.assertEqual(db.execute("SELECT id,text,state FROM assistant_reminders ORDER BY id").fetchall(),pairs)
            self.assertEqual(db.execute("SELECT count(*) FROM assistant_drafts").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM local_markdown_actions").fetchone()[0],0)
        self.model.assert_not_called(); self.provider.assert_not_called()

    def test_admitted_real_post_keeps_service_until_commit_and_exact_restart_receipt(self):
        backend,port=self.backend()
        entered,release=Event(),Event()
        original=AssistantStore.schedule
        def held(store,*a,**kw):
            entered.set()
            if not release.wait(8):
                raise AssertionError("fixture did not release admitted call")
            return original(store,*a,**kw)
        result,errors,closed=[],[],[]
        shutdown=None
        with patch.object(AssistantStore,"schedule",held):
            client=self.in_thread(lambda:self.request(port,"POST",_REMINDERS,self.payload("a")),result,errors)
            try:
                self.assertTrue(entered.wait(3),"real POST not admitted")
                shutdown=self.in_thread(backend.close,closed,errors)
                self.assertTrue(backend._server._ordinary_request_retiring.wait(3))
                shutdown.join(.7)  # exceeds the ordinary serve_forever poll
                self.assertTrue(shutdown.is_alive(),"ordinary service closed under its admitted request")
                self.probe(True)
                self.assertEqual(result,[])
            finally:
                release.set(); client.join(8)
                if shutdown is not None:
                    shutdown.join(8)
        self.assertFalse(client.is_alive() or shutdown.is_alive() or backend._thread.is_alive())
        self.assertEqual(errors,[])
        self.assertEqual(len(result),1)
        status,receipt=result[0]
        self.assertEqual(status,200)
        self.assertEqual((receipt["id"],receipt["text"],receipt["state"]),("a"*32,"fixture future","scheduled"))
        self.probe(False)
        self.rows([("a"*32,"fixture future","scheduled")])
        # Real restart, exact current receipt (no repeat POST).
        again,port=self.backend()
        self.assertEqual(self.request(port,"GET",_REMINDERS+"/"+"a"*32),(200,receipt))
        again.close()
        self.probe(False)
        self.rows([("a"*32,"fixture future","scheduled")])

    def test_materialized_reply_does_not_hold_sqlite_for_nonreading_client(self):
        # The actual durable receipt is already materialized by Handler.reply.
        # Simulate a blocked transport only at send_response, after storage
        # should have been released. Unlike a live store borrow, it must not
        # prevent the real ordinary owner from closing its connections.
        backend,port=self.backend()
        sending,release=Event(),Event()
        original=Handler.send_response
        def held(handler,code,*a,**kw):
            if handler.path==_REMINDERS and code==200:
                sending.set()
                if not release.wait(8):
                    raise AssertionError("fixture did not release response")
            return original(handler,code,*a,**kw)
        result,errors,closed=[],[],[]
        shutdown=None
        with patch.object(Handler,"send_response",held):
            client=self.in_thread(lambda:self.request(port,"POST",_REMINDERS,self.payload("b")),result,errors)
            try:
                self.assertTrue(sending.wait(3))
                shutdown=self.in_thread(backend.close,closed,errors)
                shutdown.join(5)
                self.assertFalse(shutdown.is_alive(),"a materialized reply still owns storage")
                self.assertFalse(backend._thread.is_alive())
                self.probe(False)
                self.assertEqual(result,[])
            finally:
                release.set(); client.join(8)
                if shutdown is not None:
                    shutdown.join(8)
        self.assertEqual(errors,[])
        self.assertEqual((result[0][0],result[0][1]["id"]),(200,"b"*32))
        self.rows([("b"*32,"fixture future","scheduled")])

    def test_incomplete_header_and_body_do_not_block_stop_and_late_dispatch_is_refused(self):
        backend,port=self.backend()
        header_entered,body_entered,get_entered=Event(),Event(),Event()
        parse,setup=Handler.parse_request,Handler.setup
        def tracked_parse(handler):
            if handler.raw_requestline==f"POST {_ACTIONS} HTTP/1.1\r\n".encode():
                header_entered.set()
            if handler.raw_requestline==b"GET /api/assistant HTTP/1.1\r\n":
                get_entered.set()
            return parse(handler)
        def tracked_setup(handler):
            setup(handler)
            read=handler.rfile.read
            def tracked_read(n=-1):
                if handler.path==_DRAFTS:
                    body_entered.set()  # actual real handler about to block in read
                return read(n)
            handler.rfile.read=tracked_read
        def headers(payload):
            body=json.dumps(payload).encode()
            head=(f"Host: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
                  "Sec-Fetch-Site: same-origin\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode()
            return head,body
        def response(peer):
            with closing(http.client.HTTPResponse(peer)) as reply:
                reply.begin(); return reply.status,json.loads(reply.read())
        delayed_header=delayed_body=delayed_get=None
        stopped=[]; errors=[]; shutdown=None
        with patch.object(Handler,"parse_request",tracked_parse),patch.object(Handler,"setup",tracked_setup):
            try:
                delayed_header=socket.create_connection(("127.0.0.1",port),timeout=5)
                delayed_header.sendall(f"POST {_ACTIONS} HTTP/1.1\r\n".encode())
                self.assertTrue(header_entered.wait(3),"real partial-header socket not accepted")
                delayed_get=socket.create_connection(("127.0.0.1",port),timeout=5)
                delayed_get.sendall(b"GET /api/assistant HTTP/1.1\r\n")
                self.assertTrue(get_entered.wait(3),"real partial-header GET not accepted")
                delayed_body=socket.create_connection(("127.0.0.1",port),timeout=5)
                head,body=headers({"text":"late draft","request_id":"c"*32})
                delayed_body.sendall(f"POST {_DRAFTS} HTTP/1.1\r\n".encode()+head+body[:1])
                self.assertTrue(body_entered.wait(3),"real body parser did not enter read")
                # Neither partially parsed request has an application store
                # borrow. Shutdown must complete with no socket deadline or
                # forced peer closure added to the ordinary path.
                shutdown=self.in_thread(backend.close,stopped,errors)
                shutdown.join(5)
                self.assertFalse(shutdown.is_alive(),"incomplete HTTP transport blocked ordinary shutdown")
                self.assertFalse(backend._thread.is_alive())
                self.probe(False)
                delayed_body.sendall(body[1:])
                self.assertEqual(response(delayed_body)[0],503)
                late_head,late_body=headers({"title":"late action","text":"no create","request_id":"d"*32})
                delayed_header.sendall(late_head+late_body)
                self.assertEqual(response(delayed_header)[0],503)
                delayed_get.sendall((f"Host: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n").encode())
                self.assertEqual(response(delayed_get)[0],503)
            finally:
                for peer in (delayed_header,delayed_body,delayed_get):
                    if peer is not None:
                        peer.close()
                if shutdown is not None:
                    shutdown.join(8)
        self.assertEqual(errors,[])
        self.rows([])

    @skipUnless(sys.platform=="linux","Linux source and frozen staging inputs")
    def test_ordinary_gate_is_in_both_reviewed_unix_payloads(self):
        from unix.build_frozen import ROOT,take_sources
        from unix.install import FILES,MAX_RELEASE_FILES
        from ordinary_request_drain import OrdinaryDrainResult,OrdinaryRequestDrain,OrdinaryStorageClosing
        import server
        # One implementation, exactly the same class identities for source
        # reviews, and no extra standalone drain file. The row-witness module
        # now consumes one additional source payload slot.
        self.assertIs(OrdinaryDrainResult,server.OrdinaryDrainResult)
        self.assertIs(OrdinaryRequestDrain,server.OrdinaryRequestDrain)
        self.assertIs(OrdinaryStorageClosing,server.OrdinaryStorageClosing)
        self.assertEqual(len(FILES),113)
        self.assertEqual(MAX_RELEASE_FILES,113)
        for target in ("linux","darwin"):
            files,_,modules,_=take_sources(ROOT,target=target)
            self.assertIn("server",modules)
            self.assertEqual(files["server.py"],(ROOT/"server.py").read_bytes())
            self.assertNotIn("ordinary_request_drain",modules)
            self.assertNotIn("ordinary_request_drain.py",files)

    @skipUnless(sys.platform=="linux","actual opt-in Linux watcher source owner")
    def test_specialized_watcher_keeps_its_existing_lifetime(self):
        from file_watch import FileWatch, WatchUnavailable
        from test_feishu_bridge import service
        self.db.touch(mode=0o600)
        try:
            with FileWatch(self.db):
                pass
        except WatchUnavailable as error:
            self.skipTest(str(error))
        with service(self.db, enable_file_watch=True) as (httpd,_):
            self.assertFalse(hasattr(httpd,"_ordinary_request_drain"))
            self.assertFalse(hasattr(httpd,"_ordinary_request_retiring"))
            status,result=self.request(httpd.server_port,"GET","/api/assistant")
            self.assertEqual(status,200)
            self.assertEqual(result["file_watch"],{"enabled":True,"folder":"dot-watch","active":None})
        self.probe(False)
        self.rows([])

    @skipUnless(sys.platform in ("linux","darwin"),"actual Unix ordinary source owner")
    def test_unix_ordinary_source_start_stop_and_pin_order(self):
        # Actual native ordinary launcher's backend entry, not a custom server.
        self.db.touch(mode=0o600)
        backend=_OwnedService(self.db,0,serve,LoopbackPortUnavailable,ordinary_text=True)
        backend.worker.start()
        self.addCleanup(backend.close)
        self.assertTrue(backend.available.wait(5))
        self.assertIsNotNone(backend.server)
        port=backend.server.server_port
        self.assertTrue(backend.server.assistant.store._ordinary_native_text_pin.current())
        self.assertEqual(self.request(port,"GET","/api/assistant")[0],200)
        backend.close()
        self.assertTrue(backend.finished.is_set())
        self.assertFalse(backend.worker.is_alive())
        self.assertFalse(backend.server.assistant.store._ordinary_native_text_pin.current())
        self.probe(False)
        self.rows([])


if __name__=="__main__":
    import unittest
    unittest.main()
