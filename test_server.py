"""Local HTTP integration tests. No external provider or network required."""
import base64
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import sqlite3
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from openqa_publication import ATTACHMENT_WITHHELD_MODE
from server import BODY_LIMIT, Handler, ThreadingHTTPServer as WorkbenchHTTPServer, Workbench, endpoint


@contextmanager
def live(db, model=None, model_port=11434, *, http_server=ThreadingHTTPServer):
    httpd = http_server(("127.0.0.1", 0), Handler)
    wb = Workbench(db, model, model_port)
    httpd.workbench = wb
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_port
    finally:
        httpd.shutdown()
        thread.join()
        httpd.server_close()
        wb.close()


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'tasks.db'

    def http(self, port, method, path, data=None, headers=None):
        c = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            h = {'Content-Type':'application/json', **(headers or {})}
            c.request(method, path, None if data is None else json.dumps(data), h)
            r = c.getresponse()
            b = r.read()
            return r.status, json.loads(b) if 'json' in r.getheader('Content-Type','') else b, r.getheaders()
        finally:
            c.close()

    def new(self, port, expected=None):
        status, task, _ = self.http(port,'POST','/api/tasks',{'instruction':'核对文本', 'expected':expected})
        self.assertEqual(201,status,task)
        self.assertEqual('collecting',task['state'])
        return '/api/tasks/'+task['batch_id']

    def file(self, port, task, i, raw, name=None):
        return self.http(port,'POST',task+'/files',{
            'event_id':str(i),'filename':name or str(i)+'.txt',
            'data':base64.b64encode(raw).decode()})

    def finish(self, port, task):
        end=time.monotonic()+5
        while time.monotonic()<end:
            code,t,_=self.http(port,'GET',task)
            self.assertEqual(200,code)
            if t['state'] in ('complete','failed'):
                return t
            time.sleep(.02)
        self.fail('Task did not finish in five seconds')

    def test_numeric_workbench_boots_and_serves_without_reverse_dns(self):
        with patch("socket.getfqdn", side_effect=AssertionError("reverse DNS must not run")) as lookup:
            with live(self.db, http_server=WorkbenchHTTPServer) as port:
                self.assertGreater(port, 0)
                status, config, _ = self.http(port, "GET", "/api/config")
                self.assertEqual(status, 200)
                self.assertEqual(config["mode"], "offline")
            lookup.assert_not_called()

    def test_optional_chronology_cue_write_failure_keeps_result_and_alert(self):
        with patch("server.ask_model", side_effect=AssertionError("no provider")) as model:
            with live(self.db) as port:
                def submit():
                    code, row, _ = self.http(port, "POST", "/api/tasks",
                                             {"instruction": "按日期排序", "expected": 2})
                    self.assertEqual(code, 201)
                    key = row["batch_id"]
                    path = "/api/tasks/" + key
                    self.assertEqual(self.file(port, path, 1, b"Date: 2025-01-01\n", "a.txt")[0], 200)
                    self.assertEqual(self.file(port, path, 2, b"Date,Note\n2025-02-01,X\n", "b.csv")[0], 200)
                    row = self.finish(port, path)
                    self.assertEqual(row["state"], "complete", row.get("error"))
                    status, export, _ = self.http(port, "GET", path + "/result.md")
                    self.assertEqual(status, 200)
                    return key, row, export

                _, first, first_export = submit()
                self.assertEqual(first["chronology_format_hint"], "date")
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("""CREATE TRIGGER fixture_no_chronology_cue
                        BEFORE INSERT ON workbench_chronology_format
                        BEGIN SELECT RAISE(ABORT, 'synthetic cue write rejected'); END""")
                key, second, second_export = submit()
                self.assertNotIn("chronology_format_hint", second)
                self.assertEqual(second["result"], first["result"])
                self.assertEqual(second_export, first_export)
                with closing(sqlite3.connect(self.db)) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM assistant_task_alerts WHERE task_id=?",
                                                (key,)).fetchone()[0], 1)
                    self.assertIsNone(db.execute("SELECT kind FROM workbench_chronology_format WHERE task_id=?",
                                                 (key,)).fetchone())
            model.assert_not_called()

    def test_three_files_isolated_duplicate_persistent(self):
        contents=[b'alpha',b'beta',b'gamma']
        with live(self.db) as port:
            t=self.new(port,3)
            other=self.new(port)
            for i,b in enumerate(contents):
                self.assertEqual(200,self.file(port,t,i,b)[0])
                if i<2:
                    self.assertEqual('collecting',self.http(port,'GET',t)[1]['state'])
            end=self.finish(port,t)
            self.assertEqual('complete',end['state'])
            self.assertEqual('offline',end['result']['mode'])
            self.assertEqual([hashlib.sha256(b).hexdigest() for b in contents],[f['sha256'] for f in end['result']['files']])
            for b in contents:
                self.assertIn(b.decode(),end['result']['text'])
            self.assertEqual(200,self.file(port,t,0,contents[0])[0])  # duplicate delivery
            self.assertEqual(400,self.file(port,t,1,b'changed')[0])
            self.assertEqual(400,self.file(port,t,99,b'late')[0])  # old URL must not append into other
            self.assertEqual([],self.http(port,'GET',other)[1]['files'])
            self.assertEqual(400,self.http(port,'POST',other+'/start',{})[0])
            self.assertEqual(200,self.file(port,other,0,b'fresh')[0])  # same event id, new scope
            self.assertEqual(200,self.http(port,'POST',other+'/start',{})[0])
            self.finish(port,other)
        with live(self.db) as port:
            self.assertEqual(end,self.http(port,'GET',t)[1])
            self.assertEqual(2,len(self.http(port,'GET','/api/tasks')[1]['tasks']))

    def test_inline_csp_hash_normalizes_windows_line_endings(self):
        # HTML parsers normalize CRLF and lone CR before applying CSP hashes.
        # A Windows checkout may feed CRLF directly into the packaged resource.
        with tempfile.TemporaryDirectory() as source_dir:
            fixture = Path(source_dir) / "assistant.html"
            src = b"<style>\r\np {color:blue}\r</style><script>\r\nwindow.fixture=1;\r\n</script>"
            fixture.write_bytes(src)
            with patch("server.ASSISTANT_PAGE", fixture), live(self.db) as port:
                status, body, headers = self.http(port, "GET", "/assistant")
            self.assertEqual(status, 200)
            expected = src.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            self.assertEqual(body, expected)
            policy = dict(headers)["Content-Security-Policy"]
            for tag, script in (("script", b"\nwindow.fixture=1;\n"), ("style", b"\np {color:blue}\n")):
                digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
                self.assertIn(f"{tag}-src 'sha256-{digest}'", policy)

    def test_boundary_and_types(self):
        with live(self.db) as port:
            code,page,headers=self.http(port,'GET','/')
            self.assertEqual(200,code)
            self.assertIn("新建一个任务".encode(),page)
            self.assertIn("script-src 'sha256-",dict(headers)['Content-Security-Policy'])
            config=self.http(port,'GET','/api/config')[1]
            self.assertEqual('offline',config['mode'])
            self.assertEqual(400,self.http(port,'POST','/api/tasks',{'expected':0,'instruction':'ask'})[0])
            t=self.new(port)
            self.assertEqual(403,self.http(port,'GET','/api/tasks',headers={'Host':'other.invalid'})[0])
            unchanged = self.http(port, "GET", t)[1]
            cases = (
                (t + "/start", {"Origin": "https://other.invalid"}, 403, "不允许跨站请求。"),
                ("/api/tasks", {"Content-Type": "text/plain"}, 415, "需要 application/json。"),
            )
            for route, fields, expected, error in cases:
                with self.subTest(rejection=expected):
                    # These are header-only decisions before the service reads JSON.
                    # Declare the usual two-byte body and wait for the exact
                    # rejection first; don't race socket close with unread body bytes.
                    status, body, _ = self.http(port, "POST", route,
                                                headers={"Content-Length": "2", **fields})
                    self.assertEqual((status, body), (expected, {"error": error}))
                    self.assertEqual(unchanged, self.http(port, "GET", t)[1])
            self.assertEqual(1, len(self.http(port, "GET", "/api/tasks")[1]["tasks"]))
            self.assertEqual(400,self.file(port,t,0,b'raw','abc.pdf')[0])
            self.assertEqual(400,self.file(port,t,1,b'\x00x','abc.txt')[0])
            self.assertEqual(400,self.file(port,t,2,b'x','../abc.txt')[0])
            self.assertEqual([],self.http(port,'GET',t)[1]['files'])
            with self.assertRaises(ValueError):
                Workbench(self.db)
        for bad in ('http://remote.example:8080/v1/chat/completions','https://127.0.0.1:1234/v1/chat/completions',
                    'http://127.0.0.1:1234/private','http://token@127.0.0.1:1234/v1/chat/completions'):
            with self.assertRaises(ValueError):
                endpoint(bad)

    def test_oversize_declared_request_rejected_before_reading_body(self):
        with live(self.db) as port:
            task = self.new(port, 1)
            # Send only the headers. A client that sends an entire rejected
            # body before reading can race TCP teardown on some platforms;
            # the server deliberately doesn't drain over-limit bodies.
            with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
                connection.putrequest("POST", task + "/files")
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(BODY_LIMIT + 1))
                connection.endheaders()
                response = connection.getresponse()
                self.assertEqual(413, response.status)
                self.assertEqual("请求过大或为空。", json.loads(response.read())["error"])
            state = self.http(port, "GET", task)[1]
            self.assertEqual(("collecting", [], 0, None),
                             (state["state"], state["files"], state["ready"], state["result"]))
        with live(self.db) as port:
            self.assertEqual(state, self.http(port, "GET", task)[1])

    def test_decoded_attachment_size_bound_after_reading_body(self):
        # One extra decoded byte still fits the HTTP JSON envelope, so the
        # entire body is consumed before the independent file-size rejection.
        exactly_limit = b"a" * (256 * 1024)
        with live(self.db) as port:
            task = self.new(port, 1)
            code, problem, _ = self.file(port, task, 0, exactly_limit + b"b")
            self.assertEqual(413, code)
            self.assertIn("单个文件不得超过", problem["error"])
            state = self.http(port, "GET", task)[1]
            self.assertEqual(("collecting", [], 0, None),
                             (state["state"], state["files"], state["ready"], state["result"]))
            # The exact limit is still accepted; the rejected upload did not
            # take the same event ID or put an attachment into the batch.
            self.assertEqual(200, self.file(port, task, 0, exactly_limit)[0])
            saved = self.finish(port, task)
            self.assertEqual("complete", saved["state"])
            self.assertEqual([{"filename": "0.txt", "sha256": hashlib.sha256(exactly_limit).hexdigest()}],
                             saved["result"]["files"])

    def test_model_only_receives_pure_text_and_failed_response_not_success(self):
        calls=[]
        class Model(BaseHTTPRequestHandler):
            def log_message(self,*a):
                pass
            def do_POST(self):
                data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                calls.append((self.path,data))
                self.send_response(200);self.end_headers()
                response={'choices':[{'message':{'content':'local fixture'},'finish_reason':'stop' if len(calls)!=2 else 'length'}]}
                self.wfile.write(json.dumps(response).encode())
        fake=ThreadingHTTPServer(('127.0.0.1',0),Model)
        thread=threading.Thread(target=fake.serve_forever,daemon=True);thread.start()
        try:
            with live(self.db,'mock-local',fake.server_port) as port:
                t=self.new(port,2)
                self.file(port,t,0,b'x')
                self.file(port,t,1,b'y')
                result=self.finish(port,t)['result']
                self.assertEqual(ATTACHMENT_WITHHELD_MODE, result["mode"])
                self.assertEqual(len(result["files"]), 2)
                self.http(port, "POST", t + "/start", {})
                self.file(port, t, 1, b"y")
                self.assertEqual(calls, [])
                self.assertEqual("mock-local", self.http(port, "GET", "/api/config")[1]["model"])
                for expected in ("complete", "failed"):
                    code, created, _ = self.http(port, "POST", "/api/tasks",
                                                 {"expected": 0, "instruction": "ask"})
                    self.assertEqual(201, code)
                    text_task = self.finish(port, "/api/tasks/" + created["batch_id"])
                    self.assertEqual(expected, text_task["state"])
                    if expected == "complete":
                        self.assertEqual(text_task["result"],
                            {"mode": "local-model", "text": "local fixture", "files": []})
                    else:
                        self.assertIsNone(text_task["result"])
                self.assertEqual(2, len(calls))
                for path, request in calls:
                    self.assertEqual("/v1/chat/completions", path)
                    self.assertEqual([], json.loads(request["messages"][1]["content"])["附件"])
        finally:
            fake.shutdown();thread.join();fake.server_close()


if __name__ == '__main__':
    unittest.main()
