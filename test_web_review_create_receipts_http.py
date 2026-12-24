"""Actual loopback create/receipt/restart checks, using only synthetic reviews.

The fault relay sends each POST exactly once to a real application process,
then discards its complete HTTP response. The client sees an ended connection,
not a synthetic success or a store-method mock.
"""
from contextlib import closing
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from test_proposal_http import BASE, local_app


def _owner_headers(port):
    return {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}",
            "Sec-Fetch-Site": "same-origin"}


def _lost_post(port, path, body):
    witness = Queue()
    class DiscardOneReceipt(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.close_connection = True
            try:
                content = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path != path or json.loads(content) != body:
                    raise AssertionError("relay input differed")
                with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as upstream:
                    upstream.request("POST", self.path, content, _owner_headers(port))
                    receipt = upstream.getresponse()
                    # Observe actual status/framing only; return no upstream
                    # body, bytes or successful receipt to the initiating client.
                    witness.put((receipt.status, bool(receipt.read())))
            except Exception as exc:
                witness.put(exc)

    with HTTPServer(("127.0.0.1", 0), DiscardOneReceipt) as relay:
        relay.timeout = 6
        worker = Thread(target=relay.handle_request, daemon=True)
        worker.start()
        try:
            with closing(HTTPConnection("127.0.0.1", relay.server_port, timeout=8)) as client:
                client.request("POST", path, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                               {"Content-Type": "application/json"})
                try:
                    client.getresponse()
                except RemoteDisconnected:
                    pass
                else:
                    raise AssertionError("initiating client saw a response")
            actual = witness.get(timeout=2)
            if isinstance(actual, BaseException):
                raise actual
            if actual != (200, True):
                raise AssertionError(f"upstream did not finish the original create: {actual}")
        finally:
            worker.join(timeout=8)
            if worker.is_alive():
                raise AssertionError("receipt fault relay did not terminate")


class ReviewCreateReceiptsHttp(unittest.TestCase):
    def call(self, port, path, body=None, *, status=200, extra=None, owner=True, method=None):
        headers = _owner_headers(port) if owner else {"Content-Type":"application/json"}
        headers.update(extra or {})
        with closing(HTTPConnection("127.0.0.1", port, timeout=6)) as conn:
            conn.request(method or ("GET" if body is None else "POST"), path,
                         None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"), headers)
            reply = conn.getresponse()
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            record = json.loads(reply.read())
            self.assertEqual(reply.status, status, record)
            return record

    def test_lost_create_receipts_reload_restart_and_only_explicit_approval_writes(self):
        with TemporaryDirectory() as name:
            home = Path(name).resolve()
            db = home / "owner.sqlite"
            draft_id, action_id = "1a" * 16, "2b" * 16
            draft_route, action_route = BASE + "/drafts", BASE + "/actions"
            exact_draft, exact_action = draft_route + "/" + draft_id, action_route + "/" + action_id
            draft = {"request_id":draft_id, "text":"  合成待批准草稿 / fixture  "}
            action = {"request_id":action_id, "title":"  合成预览  ", "text":"# Synthetic\r\n只保存这一段  \r\n"}
            with local_app(db) as port:
                # The caller never receives either create response. Recovery
                # is an exact GET of the already known opaque request ID.
                _lost_post(port, draft_route, draft)
                _lost_post(port, action_route, action)
                d = self.call(port, exact_draft)
                a = self.call(port, exact_action)
                self.assertEqual((d["id"],d["text"],d["state"]),
                                 (draft_id,draft["text"].strip(),"pending"))
                self.assertEqual((a["id"],a["title"],a["text"],a["state"]),
                                 (action_id,"合成预览","# Synthetic\n只保存这一段  \n","pending"))
                dst = Path(a["destination"])
                self.assertEqual(dst.suffix, ".md")
                self.assertTrue(dst.is_relative_to(home))
                self.assertFalse(dst.parent.exists())
                self.assertEqual(self.call(port, exact_draft), d)
                self.assertEqual(self.call(port, exact_action), a)
                snap = self.call(port, BASE)
                self.assertEqual(snap["drafts"], [d])
                self.assertEqual(snap["actions"], [a])

                # Validly formed ID of another kind is not a recovery token
                # in this area. Nor do unknown, malformed or URL-scope routes
                # silently create/decide anything.
                for wrong in (draft_route+"/"+action_id, action_route+"/"+draft_id,
                              draft_route+"/"+"7e"*16, action_route+"/"+"7e"*16,
                              exact_draft[:-1], exact_action[:-1]):
                    self.call(port, wrong, status=400)
                for route, exact, request in ((draft_route,exact_draft,draft),
                                              (action_route,exact_action,action)):
                    self.call(port, exact, request,status=400)
                    for key in (None, "", "A"*32, "a"*31, "0"*33, 1):
                        self.call(port,route,{**request,"request_id":key},status=400)
                    self.call(port, route,{**request,"approve":True},status=400)
                    for extra in ({"Origin":"https://different.invalid"},
                                  {"Host":"different.invalid"},
                                  {"Sec-Fetch-Site":"cross-site"}):
                        result = self.call(port,exact,status=403,extra=extra)
                        self.assertNotIn("text",result)
                self.assertFalse(dst.parent.exists())

            # New process, same durable SQLite database; exact original IDs
            # must remain useful without consulting the previous HTTP origin.
            with local_app(db) as port:
                self.assertEqual(self.call(port,exact_draft),d)
                self.assertEqual(self.call(port,exact_action),a)
                self.assertEqual(self.call(port,exact_draft,owner=False),d)
                self.assertEqual(self.call(port,exact_action,owner=False),a)
                self.assertEqual(self.call(port,draft_route,draft),d)
                self.assertEqual(self.call(port,action_route,action),a)
                self.assertEqual(self.call(port,draft_route,{**draft,"text":d["text"]}),d)
                self.assertEqual(self.call(port,action_route,{**action,"title":a["title"],"text":a["text"]}),a)
                self.call(port,draft_route,{**draft,"text":"changed"},status=400)
                self.call(port,action_route,{**action,"title":"different"},status=400)
                self.call(port,action_route,{**action,"text":"different"},status=400)
                self.call(port,draft_route,{"id":action_id,"approve":True},status=400)
                self.call(port,action_route,{"id":draft_id,"binding":a["binding"],"approve":True},status=400)
                self.call(port,action_route,{"id":action_id,"binding":"0"*64,"approve":True},status=400)
                self.assertFalse(dst.parent.exists())
                self.assertEqual(self.call(port,exact_draft),d)
                self.assertEqual(self.call(port,exact_action),a)

                # Approving a draft is NOT approving its neighbouring local
                # file action. File publication requires its own exact binding
                # and explicit decision; reads/replayed creates never do it.
                approved = self.call(port,draft_route,{"id":draft_id,"approve":True})
                self.assertEqual(approved["state"],"approved")
                self.assertEqual(self.call(port,exact_draft),approved)
                self.assertEqual(self.call(port,draft_route,draft),approved)
                self.assertFalse(dst.parent.exists())
                written = self.call(port,action_route,{"id":action_id,"binding":a["binding"],"approve":True})
                self.assertEqual((written["id"],written["state"]),(action_id,"written"))
                self.assertEqual(dst.read_bytes(),a["text"].encode("utf-8"))
                self.assertEqual(list(dst.parent.iterdir()),[dst])
                self.assertEqual(self.call(port,exact_action),written)
                self.assertEqual(self.call(port,action_route,action),written)
                self.assertEqual(self.call(port,BASE)["drafts"],[approved])
                self.assertEqual(self.call(port,BASE)["actions"],[written])
                # Even if our synthetic output is later removed, exact status
                # recovery is neither a retry nor a repair.
                dst.unlink()
                self.assertEqual(self.call(port,exact_action),written)
                self.assertEqual(self.call(port,action_route,action),written)
                self.assertEqual(list(dst.parent.iterdir()),[])

            # Another private workspace has neither request ID. Same routes,
            # same loopback profile, explicit exact GET cannot import records.
            another = home / "different"
            another.mkdir(mode=0o700)
            with local_app(another / "another.sqlite") as other:
                self.call(other,exact_draft,status=400)
                self.call(other,exact_action,status=400)
                snap = self.call(other,BASE)
                self.assertEqual(snap["drafts"],[])
                self.assertEqual(snap["actions"],[])
                self.assertFalse(dst.exists())
