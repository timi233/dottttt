"""Default app-menu launcher to native one-message review to a real private HTTP peer.

No provider, bearer token, user devices or evaluator data. These source-level
acceptance runs use the stock no-argument Linux router and a private HOME.
A private display AND a fresh loopback-only network namespace are mandatory.
"""
from base64 import b64encode
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from traceback import format_exc, format_exception
import unittest
from unittest.mock import patch
from weakref import ref

from assistant_desktop import thread_path
from assistant_store import AssistantStore
from desktop import ClientError
import server
import unix_frozen_entry
import unix_launcher

MODEL = "local-test-adapter"
QUESTION = "合成样例：请描述一只纸鹤。"
ANSWER = "合成模型回执：纸鹤的翅尖向上。"
NOTE, OLD, FILE = "do-not-include-memory-Z219", "do-not-include-old-turn-Y314", "do-not-include-attachment-J718"
OFFLINE = "普通发送不调用模型 608"
OTHER_DRAFT = "另一个会话没有发出的草稿"


def private_display():
    try:
        return (sys.platform == "linux" and bool(os.getenv("DISPLAY")) and os.getenv("DOT_TEST_PARENT_NETNS")
                and os.readlink("/proc/self/ns/net") != os.environ["DOT_TEST_PARENT_NETNS"]
                and os.getenv("DOT_TEST_PARENT_MNTNS")
                and os.readlink("/proc/self/ns/mnt") != os.environ["DOT_TEST_PARENT_MNTNS"]
                and {r.split(":")[0].strip() for r in Path("/proc/self/net/dev").read_text().splitlines()[2:]} == {"lo"})
    except (OSError, ValueError):
        return False


@contextmanager
def peer():
    # Every accepted TCP stream is also observed independently of parseable
    # HTTP: an EOF at byte zero is not equivalent to a partial POST header.
    class Peer(ThreadingHTTPServer):
        def get_request(self):
            conn, addr = super().get_request()
            self.accepted.append(addr)
            return conn, addr

    class Handler(BaseHTTPRequestHandler):
        def handle_one_request(self):
            super().handle_one_request()
            self.server.first_lines.append(self.raw_requestline)

        def respond(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.server.requests.append((self.command, self.path, raw))
            self.server.received.set()
            if self.server.drop:
                self.close_connection = True
                return
            if not self.server.release.wait(8):
                return
            data = json.dumps({"id":"qa","object":"chat.completion","model":MODEL,
                               "choices":[{"index":0,"finish_reason":"stop",
                                           "message":{"role":"assistant","content":ANSWER}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET = respond

        def log_message(self, *_args):
            pass

    with Peer(("127.0.0.1", 0), Handler) as p:
        p.requests, p.accepted, p.first_lines = [], [], []
        p.received, p.release, p.drop = Event(), Event(), False
        p.release.set()
        worker = Thread(target=p.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        try:
            yield p
        finally:
            p.release.set()
            p.shutdown()
            worker.join(3)


def widgets(window):
    for child in window.winfo_children():
        yield child
        yield from widgets(child)


def displayed(window):
    parts = []
    for w in widgets(window):
        if not w.winfo_ismapped():
            continue
        if w.winfo_class() in ("TLabel", "Label", "TButton", "Button"):
            parts.append(str(w.cget("text")))
            if w.winfo_class() in ("TLabel","Label") and str(w.cget("textvariable")):
                parts.append(str(w.getvar(w.cget("textvariable"))))
        if w.winfo_class() == "Text":
            parts.append(w.get("1.0", "end-1c"))
    return "\n".join(parts)


def click(window, text):
    choices = [w for w in widgets(window) if w.winfo_class() == "TButton" and
               w.winfo_ismapped() and str(w.cget("text")).startswith(text) and not w.instate(["disabled"])]
    if len(choices) != 1:
        raise AssertionError(f"expected one enabled control {text!r}: {displayed(window)}")
    choices[0].invoke()


@unittest.skipUnless(private_display(), "isolated Linux network, mounts and display required")
class OrdinaryOneShot(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix="dot-ordinary-one-shot-")))
        self.enterContext(patch.dict(os.environ, HOME=str(home)))
        self.db = home / ".local/share/dottttt/assistant.sqlite"
        self.db.parent.mkdir(mode=0o700, parents=True)
        self.peer = self.enterContext(peer())
        with closing(AssistantStore(self.db)) as store:
            self.a = store.new_thread("相同合成会话")["id"]
            self.b = store.new_thread("相同合成会话")["id"]
            store.append(self.a, "user", OLD)
            store.save_memory(NOTE)
        with closing(server.Workbench(self.db)) as wb:
            batch = wb.new({"instruction":"合成附件留档", "expected":1})["batch_id"]
            wb.upload(batch, {"filename":"qa.txt","event_id":"qa-ordinary-local-text",
                              "data":b64encode(FILE.encode()).decode()})

    def rows(self, path=None):
        with closing(sqlite3.connect((path or self.db).as_uri()+"?mode=ro", uri=True)) as db:
            return db.execute("SELECT thread_id, role, text FROM assistant_messages ORDER BY rowid").fetchall()

    def receipt(self):
        with closing(sqlite3.connect(self.db.as_uri()+"?mode=ro", uri=True)) as db:
            result = db.execute("SELECT t.id,t.thread_id,t.state,t.attempts,length(n.origin_binding) "
                                "FROM assistant_turn_operations t JOIN assistant_native_turn_origins n ON n.operation_id=t.id").fetchall()
        self.assertEqual(len(result), 1)
        op, thread, state, n, digest = result[0]
        self.assertEqual((thread, n, digest), (self.a, 1, 32))
        return op, state

    def run_stock(self, scenario, *, discard_verified_text=False):
        # Only observe/schedule clicks on the actual app after its constructor;
        # main() still creates all services/controls/permissions itself.
        real_window, problem, done = unix_launcher._window, [], []
        def observe(root, port, **options):
            app = real_window(root, port, **options)
            owner = ref(root)
            def callback_error(*exc):
                problem.append("".join(format_exception(*exc)))
                owner().quit()
            root.report_callback_exception = callback_error
            script = scenario(app)
            predicate = None
            deadline = monotonic()+18
            def advance():
                nonlocal predicate
                try:
                    if monotonic() >= deadline:
                        raise AssertionError(f"stock desktop did not settle at {script.gi_frame.f_lineno}")
                    if predicate is None or predicate():
                        predicate = next(script)
                    if callback := advance_ref():
                        root.after(15, callback)
                except StopIteration:
                    done.append(True)
                    if discard_verified_text:
                        # The scenario intentionally keeps unsubmitted or
                        # uncertain text. Choose explicit discard only now.
                        seen = []
                        def discard(title, message, **kw):
                            self.assertEqual(title, "确认退出本机服务")
                            self.assertIn("文字输入", message)
                            self.assertEqual(kw["default"], "no")
                            seen.append(True)
                            return True
                        with patch("tkinter.messagebox.askyesno", new=discard):
                            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                        self.assertEqual(seen, [True])
                    else:
                        root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                except Exception:
                    problem.append(format_exc())
                    root.quit()  # failed fixture cleanup, not asserted owner close
            advance_ref = ref(advance)
            root.after(50, advance)
            return app
        with patch.object(unix_launcher, "_window", observe):
            rc = unix_frozen_entry.main([])
        self.assertEqual(rc,0)
        if problem:
            self.fail(problem[0])
        self.assertEqual(done,[True])

    def active(self, app, thread):
        app.activate(thread)
        yield lambda: app.chat_id == thread and not (set(app.active) - {"send"})

    def open_review(self, app):
        entry = app._ordinary_native_text
        self.assertTrue(entry.button.winfo_viewable())
        entry.button.invoke()
        yield lambda: entry.dialog is not None and entry.dialog.winfo_viewable()
        entry.model_var.set(MODEL)
        entry.port_var.set(str(self.peer.server_port))
        yield lambda: True
        click(entry.dialog, "核对本条发送")
        yield lambda: entry.dialog is not None and "仅发送这一条" in displayed(entry.dialog)
        preview = displayed(entry.dialog)
        self.assertIn(QUESTION,preview)
        self.assertIn(MODEL,preview)
        self.assertIn(f"127.0.0.1:{self.peer.server_port}",preview)
        self.assertIn("不发送聊天历史、记忆或附件",preview)
        self.assertIn("转发",preview)
        self.assertEqual(entry.offer.text, QUESTION)
        self.assertEqual(entry.offer.text_sha256,sha256(QUESTION.encode()).hexdigest())
        return entry.offer.text_sha256

    def typed(self,app,text):
        app.compose.delete("1.0","end")
        app.compose.insert("1.0",text)

    def check_request(self, expected_sha):
        self.assertEqual(len(self.peer.accepted),1)
        self.assertEqual(len(self.peer.requests),1)
        method,path,raw = self.peer.requests[0]
        self.assertEqual((method,path), ("POST","/v1/chat/completions"))
        doc = json.loads(raw)
        self.assertEqual(set(doc),{"model","stream","messages","max_tokens"})
        self.assertEqual((doc["model"],doc["stream"],doc["max_tokens"]), (MODEL,False,1536))
        self.assertEqual(len(doc["messages"]),2)
        system,user = doc["messages"]
        self.assertEqual(set(system),{"role","content"})
        self.assertEqual(system["role"],"system")
        self.assertEqual(user, {"role":"user", "content":QUESTION})
        self.assertEqual(sha256(user["content"].encode()).hexdigest(), expected_sha)
        for exclude in (OLD, NOTE, FILE, OFFLINE, self.a,self.b):
            self.assertNotIn(exclude, raw.decode())

    def test_config_cancel_and_ordinary_send_never_contact_provider(self):
        def scenario(app):
            yield lambda: app.snapshot and not app.active
            self.assertFalse(app.snapshot["model_enabled"])
            yield from self.active(app,self.a)
            self.typed(app,QUESTION)
            yield lambda: True
            preview = yield from self.open_review(app)
            self.assertEqual(self.peer.accepted,[])
            self.assertEqual(self.rows(),[(self.a,"user",OLD)])
            click(app._ordinary_native_text.dialog,"取消")
            yield lambda: app._ordinary_native_text.dialog is None
            self.assertEqual(self.rows(),[(self.a,"user",OLD)])
            self.assertEqual(self.peer.accepted,[])
            self.assertEqual(app.compose.get("1.0","end-1c"),QUESTION)
            self.typed(app,OFFLINE)
            app.send_button.invoke()
            yield lambda: OFFLINE in app.history.get("1.0","end-1c") and not app.active
            self.assertEqual(sum(r==(self.a,"user",OFFLINE) for r in self.rows()),1)
            self.assertEqual(self.peer.accepted,[])
        self.run_stock(scenario)
        self.assertEqual(self.peer.requests,[])

    def test_remembered_target_correction_and_fallback_open_no_model_connection(self):
        def ready(window, text):
            return window and window.winfo_viewable() and any(
                w.winfo_class() == "TButton" and w.winfo_viewable()
                and str(w.cget("text")).startswith(text) and not w.instate(["disabled"])
                for w in widgets(window))

        def scenario(app):
            yield lambda: app.snapshot and not app.active
            yield from self.active(app, self.a)
            entry = app._ordinary_native_text
            yield lambda: (entry.button.cget("text") == "本机模型目标…"
                           and entry.button.winfo_viewable() and not entry.button.instate(["disabled"]))
            entry.button.invoke()
            yield lambda: ready(entry.dialog, "关闭")
            entry.model_var.set(MODEL)
            entry.port_var.set(str(self.peer.server_port))
            # Viewability of the Toplevel precedes mapping of its children on
            # some X11/Tk combinations. Wait for each actual enabled control;
            # these predicates share run_stock's existing deadline.
            yield lambda: ready(entry.dialog, "记住此目标")
            click(entry.dialog, "记住此目标")
            yield lambda: ready(entry.dialog, "关闭")
            click(entry.dialog, "关闭")
            text = "请核对𠮷城。\n这个数值可信么？"
            body = app.compose
            body.focus_force()
            yield lambda: app.root.focus_get() is body
            app.root.clipboard_clear()
            app.root.clipboard_append(text.replace("值", "值\u200b"))
            body.event_generate("<<Paste>>")
            yield lambda: body.get("1.0", "end-1c") == text.replace("值", "值\u200b")
            self.assertTrue(entry.button.instate(["!disabled"]))
            entry.button.invoke()
            self.assertIsNone(entry.dialog)
            self.assertEqual(body.get("sel.first", "sel.last"), "\u200b")
            yield lambda: app.root.focus_get() is body
            body.event_generate("<BackSpace>")
            yield lambda: (body.get("1.0", "end-1c") == text and entry.button.cget("text") == "本条用本机模型…"
                           and entry.button.winfo_viewable() and not entry.button.instate(["disabled"]))
            entry.button.invoke()
            yield lambda: ready(entry.dialog, "核对本条发送")
            self.assertEqual((entry.model_var.get(), entry.port_var.get()),
                             (MODEL, str(self.peer.server_port)))
            click(entry.dialog, "核对本条发送")
            yield lambda: ready(entry.dialog, "仅发送这一条") and ready(entry.dialog, "取消")
            self.assertEqual(entry.offer.text, text)
            self.assertEqual(self.peer.accepted, [])
            self.assertEqual(self.rows(), [(self.a, "user", OLD)])
            click(entry.dialog, "取消")
            yield lambda: entry.dialog is None
            self.assertEqual(body.get("1.0", "end-1c"), text)
            app.send_button.invoke()
            yield lambda: text in app.history.get("1.0", "end-1c") and not app.active
            self.assertEqual(sum(r == (self.a, "user", text) for r in self.rows()), 1)
        self.run_stock(scenario)
        self.assertEqual((self.peer.accepted, self.peer.requests), ([], []))

    def test_admitted_once_late_result_returns_to_original_same_title(self):
        self.peer.release.clear()
        def scenario(app):
            yield lambda: app.snapshot and not app.active
            yield from self.active(app,self.a)
            self.typed(app,QUESTION)
            yield lambda: True
            preview = yield from self.open_review(app)
            self.assertEqual(self.peer.accepted,[])
            click(app._ordinary_native_text.dialog,"仅发送这一条")
            yield self.peer.received.is_set
            self.check_request(preview)
            yield from self.active(app,self.b)
            self.typed(app,OTHER_DRAFT)
            self.peer.release.set()
            yield lambda: (self.a,"assistant",ANSWER) in self.rows()
            self.assertEqual(app.compose.get("1.0","end-1c"),OTHER_DRAFT)
            self.assertNotIn(ANSWER,app.history.get("1.0","end-1c"))
            yield from self.active(app,self.a)
            yield lambda: ANSWER in app.history.get("1.0","end-1c")
            self.assertEqual(app.history.get("1.0","end-1c").count(ANSWER),1)
            self.assertEqual(self.rows(),[(self.a,"user",OLD),(self.a,"user",QUESTION),(self.a,"assistant",ANSWER)])
            self.assertEqual(self.receipt()[1],"complete")
        self.run_stock(scenario, discard_verified_text=True)
        self.assertEqual(len(self.peer.requests),1)

    def test_dropped_ack_restart_is_read_only(self):
        self.peer.drop=True
        def first(app):
            yield lambda: app.snapshot and not app.active
            yield from self.active(app,self.a)
            self.typed(app,QUESTION)
            yield lambda: True
            preview = yield from self.open_review(app)
            click(app._ordinary_native_text.dialog,"仅发送这一条")
            yield self.peer.received.is_set
            self.check_request(preview)
            yield lambda: self.receipt()[1]=="unknown"
        self.run_stock(first, discard_verified_text=True)
        op,state=self.receipt()
        self.assertEqual(state,"unknown")
        def reopened(app):
            yield lambda: app.snapshot and not app.active
            yield from self.active(app,self.a)
            entry=app._ordinary_native_text
            yield lambda: str(entry.button.cget("text"))=="核对本条状态" and not entry.button.instate(["disabled"])
            entry.button.invoke()
            yield lambda: "不会自动重发" in app.status.get() and not app.active
            view=app.api.request(thread_path(self.a)+"/turns/"+op)["turn"]
            self.assertEqual((view["origin"],view["state"],view["attempts"],view["retryable"]),("native_once","unknown",1,False))
            self.assertFalse(app.retry_button.winfo_viewable())
            self.assertEqual(self.rows(),[(self.a,"user",OLD),(self.a,"user",QUESTION)])
            with self.assertRaises(ClientError):
                app.api.chat_post(thread_path(self.a)+"/turns",{"id":op,"retry":True,"expected_attempts":1})
            self.assertEqual(self.rows(),[(self.a,"user",OLD),(self.a,"user",QUESTION)])
            self.assertEqual(len(self.peer.requests),1)
        self.run_stock(reopened)
        # No phone is paired. An unrelated synthetic mobile context attempting
        # its normal recovery API cannot claim/reuse the desktop operation.
        with closing(AssistantStore(self.db)) as reopened_store:
            with self.assertRaises(ValueError):
                reopened_store.claim_mobile_model_turn(self.a,op,origin_binding=b"q"*32,expected_attempts=1)
        self.assertEqual(self.receipt(),(op,"unknown"))
        self.assertEqual(len(self.peer.requests),1)

    def check_interrupted_connect(self, condition):
        real = HTTPConnection.connect
        ready, release=Event(), Event()
        def after_tcp(conn):
            real(conn)
            if (conn.host,conn.port)==("127.0.0.1",self.peer.server_port):
                ready.set()
                if not release.wait(5):
                    raise TimeoutError("private TCP observation was not released")
        def scenario(app):
            yield lambda: app.snapshot and not app.active
            yield from self.active(app,self.a)
            self.typed(app,QUESTION)
            yield lambda: True
            yield from self.open_review(app)
            click(app._ordinary_native_text.dialog,"仅发送这一条")
            yield ready.is_set
            if condition=="close":
                # Actual WM close first, release in finally after main returns.
                return
            if condition=="switch":
                app.activate(self.b)
            elif condition=="edit":
                self.typed(app,"changed during connect")
            else:
                original=self.db.with_suffix(".previous")
                self.db.rename(original)
                self.db.write_bytes(original.read_bytes())
                self.db.chmod(0o600)
            # Allow the Tk owner thread to process editor modification/selection.
            yield lambda: True
            release.set()
            yield lambda: self.peer.first_lines == [b""]
        try:
            with patch.object(HTTPConnection,"connect",after_tcp):
                self.run_stock(scenario, discard_verified_text=True)
        finally:
            release.set()
        deadline=monotonic()+3
        while not self.peer.first_lines and monotonic()<deadline:
            Event().wait(.015)
        self.assertEqual(self.peer.first_lines,[b""])
        self.assertEqual(self.peer.requests,[])
        self.assertEqual(self.rows(),[(self.a,"user",OLD)])
        if condition=="replace":
            self.assertEqual(self.rows(self.db.with_suffix(".previous")),[(self.a,"user",OLD)])

    def test_switch_while_preparing_sends_no_bytes(self):
        self.check_interrupted_connect("switch")

    def test_edit_while_preparing_sends_no_bytes(self):
        self.check_interrupted_connect("edit")

    def test_close_while_preparing_sends_no_bytes(self):
        self.check_interrupted_connect("close")

    def test_replaced_workspace_while_preparing_sends_no_bytes(self):
        self.check_interrupted_connect("replace")
