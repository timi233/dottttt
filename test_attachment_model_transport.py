"""No model, real data or external services: every request goes to our local fake peer."""
import hashlib
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch
from contextlib import contextmanager

from attachment_model_transport import LocalModelConfig, prepare_request


def sha(b):
    return hashlib.sha256(b).hexdigest()


def originals():
    return tuple((name, raw, sha(raw)) for name, raw in (
        ("同名.txt", "一号\n\n二号\n".encode()), ("同名.txt", b"orange\n"), ("other.txt", b"mint\n")))


def ready(port, *, grammar=False):
    return prepare_request(LocalModelConfig("demo/model:tiny", port, grammar), "哪一款？", originals())


def payload(raw='{"status":"missing","claims":[]}'):
    return {"model": "demo/model:tiny", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": raw}}]}


def response(obj):
    return as_http(json.dumps(obj, ensure_ascii=False).encode())


def as_http(body, *, code=b"200 OK", more=b"", length=None, mime=b"application/json"):
    n = str(len(body) if length is None else length).encode()
    return (b"HTTP/1.1 " + code + b"\r\nContent-Type: " + mime + b"\r\nContent-Length: "
            + n + b"\r\n" + more + b"\r\n" + body)


@contextmanager
def peer(emit):
    """Wait for one connection; capture bytes in memory, even when revoked before write."""
    errors, captures = [], []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(3)
        def run():
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(2)
                    head = bytearray()
                    while b"\r\n\r\n" not in head:
                        block = conn.recv(4096)
                        if not block:
                            captures.append(bytes(head))
                            return
                        head.extend(block)
                    headers, _, received = head.partition(b"\r\n\r\n")
                    line = next(x for x in headers.split(b"\r\n") if x.startswith(b"Content-Length: "))
                    size = int(line.split(b":")[1])
                    while len(received) < size:
                        block = conn.recv(size-len(received))
                        if not block:
                            break
                        received.extend(block)
                    captures.append((bytes(headers), bytes(received)))
                    if callable(emit):
                        emit(conn)
                    else:
                        conn.sendall(emit)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                errors.append(e)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1], captures
        finally:
            thread.join(4)
            assert not thread.is_alive() and not errors, repr(errors)


class TransportTests(unittest.TestCase):
    def test_preparation_offline_stable_exact_boundaries(self):
        with patch("socket.socket", side_effect=AssertionError("preparation made network access")):
            r = ready(1234)
            i = r.intent
            self.assertEqual(i.model, "demo/model:tiny")
            self.assertEqual(i.port, 1234)
            self.assertIs(i.grammar, False)
            self.assertEqual(i.question_sha256, sha("哪一款？".encode()))
            self.assertEqual(i.sources, tuple((n, len(b), d) for n,b,d in originals()))
            self.assertEqual(i, ready(1234).intent)
            self.assertNotEqual(i.request_sha256, ready(1234, grammar=True).intent.request_sha256)
            self.assertNotEqual(i, ready(1235).intent)
            cfg = LocalModelConfig(i.model, i.port)
            self.assertEqual(i, prepare_request(cfg, "哪一款？".encode(), originals()).intent)
            for q, docs in [("哪一款?", originals()), ("哪一款？", originals()[::-1])]:
                self.assertNotEqual(i.request_sha256, prepare_request(cfg, q, docs).intent.request_sha256)
            self.assertNotIn("一号", repr(r))

    def test_request_validation_no_silent_truncation(self):
        cfg = LocalModelConfig("test", 11434)
        docs = originals()
        def src(n,b): return (n,b,sha(b))
        bad = [(), docs[:2], list(docs), (("same.txt",b"x","0"*64),*docs[1:]),
               (src("bad.bin",b"x"),*docs[1:]), (src("../f.txt",b"x"),*docs[1:]),
               (src("x.txt",b" \n"),*docs[1:]), (src("x.txt",b"\xff"),*docs[1:]),
               (src("x.txt",b"a\r\nb"),*docs[1:]), (src("x.txt",b"a"*8193),*docs[1:]),
               tuple(src("n.txt", b"b"*6000) for _ in range(3))]
        for x in bad:
            with self.subTest(kind=type(x)), self.assertRaises(ValueError):
                prepare_request(cfg,"ok",x)
        for x in ("", b"\xff", "x"*4097, "问"*1366, "hello\0"):
            with self.assertRaises(ValueError): prepare_request(cfg, x, docs)
        for x in (LocalModelConfig("http://elsewhere", 11434), LocalModelConfig("k", True),
                  LocalModelConfig("k", 0), LocalModelConfig("k", 65536), LocalModelConfig("k", 1, 1)):
            with self.assertRaises(ValueError): prepare_request(x,"ok", docs)

    def test_one_post_exact_wire_content_and_untrusted_result(self):
        raw = '{"status":"answer","claims":[]}  '
        for g in (False, True):
            claims = []
            with peer(response(payload(raw))) as (port, captured):
                req = ready(port,grammar=g)
                result = req.send(lambda i: not claims.append(i),timeout_s=2)
                self.assertEqual((result.state,result.attempted,result.raw_reply),("received",True,raw))
                self.assertEqual(result.request_sha256, req.intent.request_sha256)
                self.assertEqual(req.send(lambda i: True).state,"already_used")
            self.assertEqual(claims, [req.intent])
            self.assertEqual(len(captured),1)
            head, data = captured[0]
            self.assertIn(b"POST /v1/chat/completions HTTP/1.1", head)
            self.assertIn(f"Host: 127.0.0.1:{port}".encode(), head)
            self.assertNotIn(b"uthorization",head)
            self.assertEqual(sha(data), result.request_sha256)
            obj = json.loads(data)
            self.assertEqual("grammar" in obj, g)
            self.assertNotIn("exact span", obj["messages"][0]["content"])
            logical = json.loads(obj["messages"][1]["content"])
            self.assertEqual(logical["originals"][0]["lines"], ["一号","","二号"])
            self.assertEqual([r["slot"] for r in logical["originals"]],[1,2,3])
            self.assertEqual([r["name"] for r in logical["originals"]], ["同名.txt","同名.txt","other.txt"])

    def test_revocation_reentrancy_and_exception_send_zero_http_bytes(self):
        for denial in (False, 1, "yes", None, RuntimeError()):
            with peer(b"unused") as (port,captures):
                req=ready(port)
                def claim(i):
                    self.assertIs(i, req.intent)
                    self.assertEqual(req.send(lambda _: True).state, "already_used")
                    if isinstance(denial,Exception): raise denial
                    return denial
                r=req.send(claim)
            self.assertEqual(captures, [b""])
            self.assertEqual((r.state, r.attempted, r.raw_reply), ("not_authorized", False, None))

    def test_concurrent_use_runs_only_the_winning_claim(self):
        entered, resume = threading.Event(), threading.Event()
        outcomes = []
        with peer(response(payload())) as (port,captures):
            req=ready(port)
            def claim(_):
                entered.set()
                return resume.wait(2)
            t=threading.Thread(target=lambda:outcomes.append(req.send(claim)))
            t.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(req.send(lambda _: self.fail("duplicate claim")).state, "already_used")
            finally:
                resume.set()
                t.join(3)
        self.assertEqual(outcomes[0].state,"received")
        self.assertEqual(len(captures),1)

    def test_rejects_absent_or_different_returned_model_without_retry(self):
        for missing, label in [(True, None), (False, None), (False, ""), (False, "demo/model:other"),
                               (False, "demo/model:Tiny")]:
            obj = payload()
            if missing:
                del obj["model"]
            else:
                obj["model"] = label
            with self.subTest(missing=missing, label=label), peer(response(obj)) as (port, captured):
                req = ready(port)
                r = req.send(lambda _: True)
                self.assertEqual((r.state, r.attempted, r.raw_reply), ("invalid_response", True, None))
                self.assertEqual(req.send(lambda _: True).state, "already_used")
                self.assertEqual(len(captured), 1)

    def test_redirect_disallowed_never_contacts_target(self):
        with socket.socket() as target:
            target.bind(("127.0.0.1",0))
            target.listen(1)
            target.settimeout(.05)
            at=f"Location: http://127.0.0.1:{target.getsockname()[1]}/\r\n".encode()
            with peer(as_http(b"n/a",code=b"307 Redirect",more=at)) as (port,captures):
                r=ready(port).send(lambda _: True)
            self.assertEqual((r.state,r.attempted,r.raw_reply),("invalid_response",True,None))
            with self.assertRaises(TimeoutError): target.accept()

    def test_refuses_invalid_or_ambiguous_http_and_openai_envelope(self):
        cases=[as_http(b"{}",more=b"Content-Length: 2\r\n"),as_http(b"{}",more=b"Transfer-Encoding: chunked\r\n"),
               as_http(b"{}",mime=b"text/plain"),as_http(b"{}",length=65537),as_http(b'{"choices":[],"choices":[]}'),
               as_http(b"{"),as_http(b"\xff"),response({"choices":[{},{}]}),response({"choices":[]}),
               response({"choices":[{"finish_reason":"length","message":{"role":"assistant","content":"partial"}}]})]
        for changes in [{"role":"tool"},{"content":""},{"tool_calls":[{}]},{"reasoning_content":"reasoning"},
                        {"content":"x"*16385},{"content":"\0"}]:
            obj=payload()
            obj["choices"][0]["message"].update(changes)
            cases.append(response(obj))
        for msg in cases:
            with peer(msg) as (port,_):
                r=ready(port).send(lambda i: True,timeout_s=1)
            self.assertEqual((r.state,r.attempted,r.raw_reply),("invalid_response",True,None))

    def test_no_response_partial_and_deadline_are_distinct(self):
        for wire in [b"", b"HTTP/1.1 200", as_http(b"ok",length=5)]:
            with peer(wire) as (port,_):
                req=ready(port)
                result=req.send(lambda _:True)
                self.assertEqual(req.send(lambda _:True).state,"already_used")
            self.assertEqual((result.state,result.attempted,result.raw_reply),("incomplete",True,None))
        def trickle(s):
            for c in response(payload()):
                s.sendall(bytes([c]))
                time.sleep(.007)
        with peer(trickle) as (port,_):
            r=ready(port).send(lambda _:True,timeout_s=.08)
        self.assertEqual((r.state,r.attempted,r.raw_reply),("deadline",True,None))

    def test_no_listener_no_claim_invalid_timeout_no_connect(self):
        with socket.socket() as bound: # port reserved but not listening
            bound.bind(("127.0.0.1",0)); port=bound.getsockname()[1]
            calls=[]
            result=ready(port).send(lambda i: not calls.append(i),1)
            self.assertEqual((result.state,result.attempted,calls),("unavailable",False,[]))
            with patch("socket.socket", side_effect=AssertionError("invalid timeout contacted peer")):
                for bad in [0,-2,True,91,float("nan"),None]:
                    r=ready(port).send(lambda _:True, bad)
                    self.assertEqual((r.state,r.attempted),("not_authorized",False))

    def test_claim_after_deadline_cannot_emit(self):
        with peer(b"unused") as (port,captures):
            def claim(_):
                time.sleep(.08)
                return True
            r=ready(port).send(claim, .045)
        self.assertEqual(captures,[b""])
        self.assertEqual((r.state,r.attempted),("deadline",False))


if __name__ == "__main__":
    unittest.main()
