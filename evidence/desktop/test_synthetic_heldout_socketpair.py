"""TEST ONLY: private native consent over a fresh child's fixed local socketpair.

No real model, PinnedSession, asset reads, endpoint discovery, or exported
IPC API. All inputs are generated here. The real heldout GUI/claim callback
runs in the child; the parent's fixed synthetic HTTP witness sees at most one
body. This tests a possible *shape* of a future protocol, NOT trusted-client
isolation, atomic process liveness, authorization, or real transport security.
"""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
import os
from pathlib import Path
import resource
import re
import secrets
import signal
import socket
import struct
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic
import traceback
import unittest
from unittest.mock import patch
from weakref import ref

from evidence.desktop import heldout_native_supervisor as host
from evidence.desktop import structured_native_supervisor as structured
from native_attachment_review import OwnedEvaluation, isolated
from openqa_source_pack import SourceReceipt, SourceBytes
from openqa_slot_gbnf_profile import VERSION, frozen_bytes
import unix_launcher

ROOT = Path(__file__).resolve().parents[2]
MODULE = "evidence.desktop.test_synthetic_heldout_socketpair"
LIMIT = 65536
CREDENTIALS = struct.Struct("iII")


class Refused(ValueError):
    pass


def need(condition, reason):
    if not condition:
        raise Refused(reason)


def digest(data):
    return sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def slate():
    # Never load a deck, scorer, gold file, model or cached asset.
    public = encode({"profile": VERSION, "cases": [
        {"id": f"socket-proof-{n}", "question": f"Which signed exhibition ticket belongs to panel {n}?",
         "files": [{"name": "overview.txt", "text": f"Panel {n}.\nDraft only.\n"},
                   {"name": "signed.txt", "text": f"Panel {n}.\nConfirmed ticket: SP-{n}\n"},
                   {"name": "hours.txt", "text": f"Panel {n}.\nOpening noon.\n"}]}
        for n in range(1, 19)]})
    return structured.prepare(public, expected_inputs_sha256=digest(public))


def binding(case, wire):
    return {"case": case.identifier, "logical": case.request_pin, "wire": wire,
            "manifest_pin": case.manifest_pin, "manifest": [list(row) for row in case.manifest]}


def packet(case, wire, docs):
    need(tuple((name, sha) for name, _, sha in docs) == case.manifest, "source identity")
    receipts = tuple(SourceReceipt(i, name, len(body), sha) for i, (name, body, sha) in enumerate(docs, 1))
    blobs = tuple(SourceBytes(i, body) for i, (_, body, _) in enumerate(docs, 1))
    return frozen_bytes(case.question, receipts, blobs, expected_manifest_sha256=case.manifest_pin,
                        expected_logical_sha256=case.request_pin, expected_wire_sha256=wire)


def expected_packet(case, wire):
    return packet(case, wire, tuple((name, body, sha) for (name, sha), body in zip(case.manifest, case.originals)))


def no_duplicates(items):
    result = dict(items)
    need(len(result) == len(items), "duplicate keys")
    return result


def reject_constant(_):
    raise Refused("non-finite JSON")


def send(sock, message):
    raw = encode(message)
    need(0 < len(raw) <= LIMIT and sock.send(raw) == len(raw), "bounded packet")


def receive(sock, writer):
    raw, ancillary, flags, _ = sock.recvmsg(LIMIT, socket.CMSG_SPACE(CREDENTIALS.size),
                                            getattr(socket, "MSG_CMSG_CLOEXEC", 0))
    # The fixture never sends descriptors. Reject and close any delivered
    # rights (even if an unexpected ancillary message is truncated).
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            for (fd,) in struct.iter_unpack("i", data):
                os.close(fd)
    need(not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC), "truncated packet/control")
    if not raw and not ancillary:
        return None  # expected EOF only after one commit and write-half shutdown
    need(bool(raw) and len(ancillary) == 1, "missing/extra credential")
    level, kind, data = ancillary[0]
    need((level, kind, len(data)) == (socket.SOL_SOCKET, socket.SCM_CREDENTIALS, CREDENTIALS.size)
         and CREDENTIALS.unpack(data) == (writer, os.geteuid(), os.getegid()), "wrong actual writer")
    msg = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates, parse_constant=reject_constant)
    need(type(msg) is dict, "expected object")
    return msg


def write_once(path, value):
    with path.open("xb") as f:
        f.write(encode(value))
        f.flush()
        os.fsync(f.fileno())


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


def mapped_control(panel, text):
    # A Toplevel and its controls can exist before X11 delivers their map
    # events. Wait through the existing bounded fixture event loop; never
    # invoke an unmapped/disabled widget or force an update/reentrant event.
    buttons = [w for w in descendants(panel) if w.winfo_class() == "TButton" and w.cget("text") == text]
    need(len(buttons) <= 1, "ambiguous native control")
    if not buttons:
        return None
    button = buttons[0]
    if all(w.winfo_ismapped() and w.winfo_viewable() and w.winfo_width() > 1 and w.winfo_height() > 1
           for w in (panel, button)) and button.instate(["!disabled"]):
        return button
    return None


def child(folder, n, fd, nsfd, parent, mode):
    # The only transport is an inherited local socket. No model endpoint or
    # command line setting can be supplied by the synthetic child.
    need(isolated(nsfd) and os.getppid() == parent, "not isolated direct test child")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    case, wire = slate()[n-1]
    bound = binding(case, wire)
    offered, canceled, ended = Event(), Event(), Event()
    with socket.socket(fileno=fd) as sock:
        sock.settimeout(8)
        def exchange(request):
            try:
                need(request.question == case.question, "original question changed")
                body = packet(case, wire, request.originals)
                offer = {"kind": "offer", **bound, "body": base64.b64encode(body).decode()}
                if mode == "bad-pin":
                    offer["wire"] = "0"*64
                if mode == "bad-manifest":
                    offer["manifest"] = [["wrong.txt","0"*64],*bound["manifest"][1:]]
                if mode == "malformed":
                    sock.send(b'{"kind":"offer","kind":"offer"}')
                elif mode == "wrong-writer":
                    # Deliberate child-of-child writes on the inherited socket.
                    # Per-message credentials, not socketpair creation-time
                    # SO_PEERCRED, identify the actual sender.
                    subprocess.run([sys.executable, "-IB", "-c",
                        "import os,sys,socket,base64;s=socket.socket(fileno=int(sys.argv[1]));s.send(base64.b64decode(sys.argv[2]))",
                        str(fd), base64.b64encode(encode(offer)).decode()], pass_fds=(fd,), check=True, timeout=3)
                else:
                    send(sock, offer)
                offered.set()
                challenge = receive(sock, parent)
                need(challenge is not None and set(challenge) == (set(bound)|{"kind","nonce"})
                     and challenge == {"kind": "challenge", "nonce": challenge["nonce"], **bound}
                     and type(challenge["nonce"]) is str and re.fullmatch("[0-9a-f]{64}",challenge["nonce"]), "bad challenge")
                if mode == "revoke":
                    need(canceled.wait(3), "UI cancellation missing")
                if mode == "dead-before-grant":
                    os._exit(73)
                allowed = request.claim_send() is True  # actual live native ticket + exact DB snapshot
                need(request.claim_send() is False, "live grant reused")
                grant = {"kind": "grant", **bound, "nonce": challenge["nonce"], "allowed": allowed}
                if mode == "bad-nonce":
                    grant["nonce"] = "wrong-epoch"
                send(sock, grant)
                if mode == "duplicate-grant":
                    send(sock, grant)
                sock.shutdown(socket.SHUT_WR)  # parent can prove no additional pre-send grant
                if mode == "dead-after-grant":
                    os._exit(74)
                reply = receive(sock, parent)
                need(reply is not None and reply == {"kind": "reply", **bound, "nonce": challenge["nonce"],
                                                     "content": reply.get("content")} and
                     type(reply["content"]) is str and allowed, "unexpected or denied reply")
                if mode == "abort-after-post":
                    os._exit(75)
                return reply["content"].encode()
            finally:
                ended.set()

        errors = []
        original_window = unix_launcher._window
        def window(root, port, **kw):
            app = original_window(root, port, **kw)
            phase, until = 0, monotonic()+14
            def tick():
                nonlocal phase
                try:
                    need(monotonic() < until, f"native fixture phase {phase}")
                    if not app.snapshot or (app.active and not (mode == "revoke" and phase == 5 and offered.is_set())):
                        root.after(25, tickref()); return
                    entry = app._native_attachment_review_entry
                    owner = entry._host
                    if phase == 0:
                        owner._seed_button.invoke()
                    elif phase == 1:
                        if not app.chat_id or app.compose.get("1.0", "end-1c") != case.question:
                            root.after(25, tickref()); return
                        need(tuple((x.filename, x.data, x.sha256) for x in app.attachment_drafts[app.chat_id]) ==
                             tuple((name, body, sha) for (name,sha),body in zip(case.manifest,case.originals)), "native staged originals")
                        app.send_button.invoke()
                    elif phase == 2:
                        rows = app.attachment_history_rows
                        if not rows or rows[0][1] != "complete":
                            root.after(25, tickref()); return
                        need(len(rows)==1 and app.api.task(rows[0][0])["result"]["mode"]=="offline", "ordinary task not offline")
                        if not app.attachment_history_open:
                            app.attachment_history_button.invoke()
                    elif phase == 3:
                        if not entry.button.winfo_viewable():
                            root.after(25, tickref()); return
                        entry.button.invoke()
                    elif phase == 4:
                        panels = [w for w in root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                        if not panels:
                            root.after(25,tickref()); return
                        panel, = panels
                        allow = mapped_control(panel, "允许本题本机推理一次")
                        if allow is None:
                            root.after(25,tickref()); return
                        labels = " ".join(str(w.cget("text")) for w in descendants(panel) if w.winfo_class()=="TLabel")
                        need(all(name in labels and sha[:16] in labels for name,sha in case.manifest), "consent manifest not visible")
                        need(case.question in labels and not offered.is_set(), "question not visible or unexpected early offer")
                        if mode == "abort-before-consent":
                            os._exit(72)
                        allow.invoke()
                    elif mode == "revoke" and not canceled.is_set() and offered.is_set():
                        panels = [w for w in root.winfo_children() if w.winfo_class()=="Toplevel" and w.title()=="核对这一批原件"]
                        if not panels:
                            root.after(25,tickref()); return
                        panel, = panels
                        cancel = mapped_control(panel, "取消")
                        if cancel is None:
                            root.after(25,tickref()); return
                        cancel.invoke()
                        canceled.set()
                        root.after(25,tickref()); return
                    else:
                        obs = owner._launch._observation
                        if obs is not None:
                            need(mode=="ok" and app.attachment_card.winfo_viewable() and
                                 app.attachment_card.get("1.0","end-1c")==obs.card, "unobserved or wrong native card")
                            root.quit(); return
                        if ended.is_set() and not app.active and mode != "ok":
                            root.quit(); return
                        root.after(25,tickref()); return
                    phase += 1
                    root.after(25,tickref())
                except Exception:
                    errors.append(traceback.format_exc());root.quit()
            tickref=ref(tick)
            root.after(25,tick)
            return app
        with patch.object(unix_launcher, "_window", window), patch("server.ask_model", side_effect=AssertionError("No real inference")) as model:
            obs=host._launch(case, exchange, nsfd)
            model.assert_not_called()
        need(not errors, "".join(errors))
        if obs is not None:
            need(mode=="ok" and obs.registration.question==case.question and obs.registration.slots==case.manifest,
                 "wrong observation binding")
            write_once(folder/"visible.json", {"card":obs.card, "raw_sha":digest(obs.raw), "kind":obs.display_kind})
        else:
            need(mode!="ok", "successful fixture lost its native observation")


class FakePeer:
    """Parent-owned, fixed synthetic loopback service. Child receives no port."""
    def __init__(self, expected, value):
        self.posts, self.errors = [], []
        self.raw = encode({"status":"answer","claims":[{"value":value,"citations":[{"slot":2,"line":2}]}]})
        owner = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                try:
                    data = self.rfile.read(int(self.headers["Content-Length"]))
                    owner.posts.append(digest(data))
                    need(len(owner.posts)==1 and self.path=="/fixed-synthetic" and data==expected, "wrong fake peer POST")
                    self.send_response(200); self.send_header("Content-Length", str(len(owner.raw))); self.end_headers()
                    self.wfile.write(owner.raw)
                except Exception as exc:
                    owner.errors.append(str(exc))
        self.http = ThreadingHTTPServer(("127.0.0.1",0), Handler)
        self.http.daemon_threads=False
        self.thread=Thread(target=self.http.serve_forever,kwargs={"poll_interval":.02})
        self.thread.start()
    def close(self):
        self.http.shutdown(); self.http.server_close(); self.thread.join(3)
        need(not self.thread.is_alive() and not self.errors, "fake peer cleanup")


def run_case(folder, n, mode, nsfd):
    case, wire = slate()[n-1]
    bound, body = binding(case, wire), expected_packet(case, wire)
    peer = FakePeer(body, f"SP-{n}")
    a,b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    for sock in (a,b):
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1); sock.settimeout(14)
    env = {k:os.environ[k] for k in ("PATH","LC_ALL","DISPLAY","XAUTHORITY") if k in os.environ}
    env.update(HOME=str(folder),PYTHONPATH=str(ROOT)+":"+str(ROOT/"evidence/local-model"))
    refusal=None; p=None; conn=None
    try:
        with (folder/"worker.log").open("xb") as log:
            p=subprocess.Popen([sys.executable,"-B","-m",MODULE,"--worker",str(folder),str(n),str(b.fileno()),
                                str(nsfd),str(os.getpid()),mode],stdout=log,stderr=subprocess.STDOUT,env=env,
                               pass_fds=(b.fileno(),nsfd),start_new_session=True,cwd=ROOT,stdin=subprocess.DEVNULL)
            b.close()
            need(os.getpgid(p.pid)==p.pid,"not an owned child group")
            try:
                offer=receive(a,p.pid)
                need(offer is not None, "absent offer")
                need(offer=={"kind":"offer",**bound,"body":base64.b64encode(body).decode()},
                     "wrong case/pin/manifest/body")
                conn=HTTPConnection("127.0.0.1",peer.http.server_port,timeout=5)
                conn.connect()  # no HTTP bytes before one validated live grant
                nonce=secrets.token_hex(32)
                send(a,{"kind":"challenge",**bound,"nonce":nonce})
                grant=receive(a,p.pid)
                need(grant is not None, "absent grant")
                need(grant=={"kind":"grant",**bound,"nonce":nonce,"allowed":grant.get("allowed")},
                     "wrong grant epoch or scope")
                need(grant["allowed"] is True, "live claim denied")
                need(receive(a,p.pid) is None,"duplicate/additional grant before dispatch")
                # Deterministic known-dead control only; the live/death race
                # after this check is NOT solved or represented as solved.
                if mode=="dead-after-grant":
                    p.wait(timeout=3)
                need(p.poll() is None,"known dead child")
                conn.request("POST","/fixed-synthetic",body,{"Content-Type":"application/json"})
                response=conn.getresponse()
                need(response.status==200 and response.read()==peer.raw,"wrong synthetic response")
                send(a,{"kind":"reply",**bound,"nonce":nonce,"content":peer.raw.decode()})
            except (Refused,ValueError,OSError,TimeoutError) as exc:
                refusal=str(exc) or type(exc).__name__
            finally:
                if conn is not None: conn.close()
                a.close()
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=3)
                    refusal=refusal or "child teardown timeout"
    finally:
        a.close();b.close()
        if p is not None and p.poll() is None:
            os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=3)
        peer.close()
    # Do not send a signal to a reaped/reusable PID. Check absence of its
    # group; the private fixture must not leave a surviving descendant.
    try:
        os.killpg(p.pid,0)
    except ProcessLookupError:
        pass
    else:
        raise AssertionError("owned child group remained after exit")
    visible=None
    if (folder/"visible.json").is_file():visible=json.loads((folder/"visible.json").read_text())
    observed=(refusal is None and p.returncode==0 and peer.posts==[wire] and visible is not None)
    if observed:
        need(visible["raw_sha"]==digest(peer.raw) and visible["kind"]=="source_lines_only" and
             f"SP-{n}" in visible["card"] and "附件 2" in visible["card"] and "未核实模型结论" in visible["card"],
             "false synthetic visible receipt")
    if mode=="ok":need(observed, "good case failed: "+str(refusal)+" "+(folder/"worker.log").read_text()[-1800:])
    else:need(not observed and visible is None,"unexpected synthetic observation")
    return {"case":case.identifier,"wire":wire,"posts":len(peer.posts),"observed":observed,
            "refusal":refusal,"pid":p.pid,"returncode":p.returncode,"group_gone":True}


@unittest.skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and
                     os.getenv("DOT_TEST_REVIEW_PARENT_NETNS_FD"),"private native Linux fixture only")
class SyntheticSocketpairConsent(unittest.TestCase):
    def batch(self, fault=None, at=1):
        nsfd=int(os.environ["DOT_TEST_REVIEW_PARENT_NETNS_FD"])
        self.assertTrue(isolated(nsfd))
        self.assertEqual(len(Path("/proc/net/route").read_text().splitlines()),1)
        plan=slate()
        with tempfile.TemporaryDirectory(prefix="synthetic-socketpair-") as temp:
            folder=Path(temp)
            write_once(folder/"plan.json",[binding(case,wire) for case,wire in plan])
            rows=[]; stop=False
            for n,(case,wire) in enumerate(plan,1):
                if stop:
                    rows.append({"case":case.identifier,"wire":wire,"posts":0,"observed":False,
                                 "status":"not_attempted_after_stop"})
                    self.assertFalse((folder/f"case-{n}").exists())
                    continue
                work=folder/f"case-{n}";work.mkdir(mode=0o700)
                result=run_case(work,n,fault if fault and n==at else "ok",nsfd)
                result["status"]="observed" if result["observed"] else "stopped"
                write_once(folder/f"receipt-{n}.json",result)
                rows.append(result);stop=not result["observed"]
            write_once(folder/"denominator.json",rows)
            self.assertEqual([r["wire"] for r in rows],[wire for _,wire in plan])
            self.assertEqual(len(rows),18)
            pids=[r["pid"] for r in rows if "pid" in r]
            self.assertEqual(len(pids),len(set(pids)))
            self.assertTrue(all(r["group_gone"] for r in rows if "pid" in r))
            return rows

    def test_eighteen_fresh_native_children(self):
        rows=self.batch()
        self.assertTrue(all(r["posts"]==1 and r["observed"] for r in rows))

    def test_preserve_full_denominator_before_consent_and_after_post(self):
        for mode,writes in (("abort-before-consent",5),("abort-after-post",6)):
            with self.subTest(mode=mode):
                rows=self.batch(mode,at=6)
                self.assertEqual([r["status"] for r in rows],["observed"]*5+["stopped"]+["not_attempted_after_stop"]*12)
                self.assertEqual(sum(r["posts"] for r in rows),writes)
                self.assertEqual(sum(r["observed"] for r in rows),5)
                fault=rows[5]
                self.assertEqual((fault["refusal"],fault["returncode"]),
                                 ("absent offer",72) if mode=="abort-before-consent" else (None,75))

    def test_malformed_scope_and_live_grant_controls_never_post(self):
        # Require each precise failure and intended exit, so a generic
        # GUI startup crash cannot masquerade as a successful negative.
        for mode, reason, rc in (
                ("bad-pin","wrong case/pin/manifest/body",0),
                ("bad-manifest","wrong case/pin/manifest/body",0),
                ("malformed","duplicate keys",0),
                ("wrong-writer","wrong actual writer",0),
                ("bad-nonce","wrong grant epoch or scope",0),
                ("duplicate-grant","duplicate/additional grant before dispatch",0),
                ("revoke","live claim denied",0),
                ("dead-before-grant","absent grant",73),
                ("dead-after-grant","known dead child",74)):
            with self.subTest(mode=mode):
                rows=self.batch(mode)
                self.assertEqual([r["status"] for r in rows],["stopped"]+["not_attempted_after_stop"]*17)
                self.assertEqual(sum(r["posts"] for r in rows),0)
                self.assertEqual((rows[0]["refusal"],rows[0]["returncode"]),(reason,rc))


if __name__=="__main__":
    if len(sys.argv)>1 and sys.argv[1]=="--worker":
        child(Path(sys.argv[2]),*(int(value) for value in sys.argv[3:7]),sys.argv[7])
    else:
        unittest.main()
