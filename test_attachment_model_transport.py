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
        bad = [(), docs * 3, list(docs), (("same.txt",b"x","0"*64),*docs[1:]),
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

    def test_one_to_eight_ordered_originals_with_count_scoped_grammar(self):
        # Same display name in every slot; only exact bytes+order distinguish them.
        for count, word in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight"), 1):
            docs = tuple(("同名.txt", b, sha(b)) for b in
                         (f"第 {n} 份\n\nend\n".encode() for n in range(1, count + 1)))
            with self.subTest(count=count), peer(response(payload())) as (port, captured):
                cfg = LocalModelConfig("demo/model:tiny", port, True)
                req = prepare_request(cfg, "where?", docs)
                self.assertEqual(req.intent.sources, tuple((n, len(b), d) for n, b, d in docs))
                self.assertEqual(req.send(lambda intent: intent is req.intent).state, "received")
                self.assertEqual(req.send(lambda _: self.fail("second claim")).state, "already_used")
            self.assertEqual(len(captured), 1)
            head, body = captured[0]
            self.assertTrue(head.startswith(b"POST /v1/chat/completions HTTP/1.1"))
            self.assertEqual(sha(body), req.intent.request_sha256)
            obj = json.loads(body)
            system, message = [m["content"] for m in obj["messages"]]
            noun = "original" if count == 1 else "originals"
            self.assertIn(f"the {word} complete {noun} as data", system)
            slot_rule = next(x for x in obj["grammar"].splitlines() if x.startswith("citation ::="))
            expected_slot = '"1"' if count == 1 else f"[1-{count}]"
            self.assertEqual(slot_rule.split(" ")[3], expected_slot)
            self.assertEqual(json.loads(message), {"question": "where?", "originals": [
                {"slot": i, "name": name, "lines": raw.decode().removesuffix("\n").split("\n")}
                for i, (name, raw, _) in enumerate(docs, 1)]})

    def test_bad_count_and_individual_pin_drift_have_zero_connections(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(.05)
            cfg = LocalModelConfig("demo/model:tiny", listener.getsockname()[1])
            docs = originals()
            bad_pin = (docs[0][0], docs[0][1], docs[1][2])
            for invalid in ((), docs * 3, (bad_pin,), (*docs, bad_pin)):
                with self.assertRaises(ValueError):
                    prepare_request(cfg, "q", invalid)
            with self.assertRaises(TimeoutError):
                listener.accept()

    def test_same_name_reorder_or_extra_original_revokes_at_last_boundary(self):
        docs = originals()[:2]
        for changed in (docs[::-1], docs[:1], originals()):
            with peer(b"unused") as (port, captured):
                cfg = LocalModelConfig("demo/model:tiny", port)
                approved = prepare_request(cfg, "q", docs).intent
                request = prepare_request(cfg, "q", changed)
                self.assertNotEqual(approved.sources, request.intent.sources)
                self.assertNotEqual(approved.request_sha256, request.intent.request_sha256)
                result = request.send(lambda intent: intent == approved)
                self.assertEqual(request.send(lambda _: True).state, "already_used")
            self.assertEqual((result.state, result.attempted, captured), ("not_authorized", False, [b""]))

    def test_byte_limits_are_independent_of_arity(self):
        cfg = LocalModelConfig("demo/model:tiny", 11434)
        def src(n):
            b = b"x" * n
            return ("same.txt", b, sha(b))
        for sizes in [(8192,), (8192, 8192), (2048,) * 8]:
            self.assertEqual(len(prepare_request(cfg, "q", tuple(map(src, sizes))).intent.sources), len(sizes))
        for sizes in [(8193,), (8192, 8192, 1), (*((2048,) * 7), 2049)]:
            with self.assertRaises(ValueError):
                prepare_request(cfg, "q", tuple(map(src, sizes)))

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
                try:
                    s.sendall(bytes([c]))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    # Only this deliberately slow response expects the client
                    # to close the socket while the peer is still writing.
                    return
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

    def test_connect_timeout_no_claim_no_write_no_retry(self):
        class TimedOutConnect(socket.socket):
            def connect(self, addr):
                addresses.append(addr)
                raise TimeoutError("connect timed out before handshake")
            def sendall(self, data):
                raise AssertionError("no HTTP write permitted after failed connect")
        addresses = []
        req = ready(1234)
        with patch("socket.socket", TimedOutConnect):
            r = req.send(lambda _: self.fail("no claim permitted before connect"))
            self.assertEqual(req.send(lambda _: self.fail("duplicate claim")).state, "already_used")
        self.assertEqual((r.state, r.attempted, r.raw_reply, addresses),
                         ("unavailable", False, None, [("127.0.0.1", 1234)]))

    def test_claim_after_deadline_cannot_emit(self):
        with peer(b"unused") as (port,captures):
            def claim(_):
                time.sleep(.08)
                return True
            r=ready(port).send(claim, .045)
        self.assertEqual(captures,[b""])
        self.assertEqual((r.state,r.attempted),("deadline",False))


class TypedTransportTests(unittest.TestCase):
    @staticmethod
    def inputs():
        from evidence.office.docx_fixture import document
        from test_xlsx_intake import BOOK, packed, parts, sheet
        # Physical coordinates deliberately differ from consecutive unit numbers.
        cells = '<row r="27"><c r="C27" t="inlineStr"><is><t>清单=孔雀蓝</t></is></c></row>'
        workbook = parts(sheet(cells))
        workbook[BOOK] = workbook[BOOK].replace('name="项目"', 'name="清单 &amp; 说明"')
        names_bytes = (("Note.TXT", "标题\n\n批次=春分\n".encode()),
                       ("同名.docx", document("第一份", "", "负责人=林禾")),
                       ("同名.docx", document("另一份")),
                       ("进货.xlsx", packed(workbook)))
        return tuple((name, raw, sha(raw)) for name, raw in names_bytes)

    @staticmethod
    def pins(src):
        return tuple((name, digest) for name, _, digest in src)

    def test_pinned_legacy_request_bytes_in_both_modes_for_all_eight_arities(self):
        # Aggregate SHA256 of the 8 consecutive request digests captured at
        # afa9bed, independent of transport's serializer/templates here.
        expected = ("f715acc62efc12d67a717e7ca27211c0189b7fe1afc5e0977f76b58ed2e44f52",
                    "e271993382f7b48b582e7f9cd594597db0e02ef424cdc226ac09b8b57d29988c")
        for mode, digest in zip((False, True), expected):
            hashes = []
            for count in range(1, 9):
                src = tuple(("同名.txt", b, sha(b)) for b in
                            (f"第 {n} 份\n\nend\n".encode() for n in range(1, count + 1)))
                cfg = LocalModelConfig("demo/model:tiny", 11434, mode)
                req = prepare_request(cfg, "where?", src)
                self.assertEqual(req.intent, prepare_request(cfg, "where?", src,
                                                             sealed_manifest=self.pins(src)).intent)
                hashes.append(req.intent.request_sha256)
            self.assertEqual(sha("".join(hashes).encode("ascii")), digest)

    def test_mixed_http_body_original_pins_and_receipt(self):
        src = self.inputs()
        loc = {"kind": "xlsx_cell", "sheet": "清单 & 说明", "address": "C27"}
        raw = json.dumps({"status": "answer", "claims": [{"value": "孔雀蓝", "citations":
                          [{"slot": 4, "locator": loc}]}]}, ensure_ascii=False)
        for grammar in (False, True):
            with self.subTest(grammar=grammar), peer(response(payload(raw))) as (port, captures):
                cfg = LocalModelConfig("demo/model:tiny", port, grammar)
                req = prepare_request(cfg, "清单上的颜色？", src, sealed_manifest=self.pins(src))
                receipts = tuple((name, len(data), digest) for name, data, digest in src)
                claimed = []
                def claim(intent):
                    claimed.append(intent)
                    return intent.sources == receipts and intent.model == cfg.model and intent.port == port
                result = req.send(claim, timeout_s=2)
                self.assertEqual((result.state, result.attempted, result.raw_reply), ("received", True, raw))
                self.assertEqual(claimed, [req.intent])
                self.assertEqual(req.send(lambda _: self.fail("duplicate claim")).state, "already_used")
            self.assertEqual(len(captures), 1)
            headers, body = captures[0]
            self.assertTrue(headers.startswith(b"POST /v1/chat/completions HTTP/1.1"))
            self.assertEqual(sha(body), result.request_sha256)
            request = json.loads(body)
            self.assertEqual("grammar" in request, grammar)
            self.assertEqual(request["model"], cfg.model)
            self.assertIn("typed-source-v1", request["messages"][0]["content"])
            self.assertNotIn("exact span", request["messages"][0]["content"])
            logical = json.loads(request["messages"][1]["content"])
            self.assertEqual(set(logical), {"question", "originals", "dialect"})
            self.assertEqual((logical["dialect"], logical["question"]), ("typed-source-v1", "清单上的颜色？"))
            units = [
                [({"kind":"text_line", "line":1}, "标题"), ({"kind":"text_line", "line":2}, ""),
                 ({"kind":"text_line", "line":3}, "批次=春分")],
                [({"kind":"word_paragraph", "paragraph":1}, "第一份"),
                 ({"kind":"word_paragraph", "paragraph":3}, "负责人=林禾")],
                [({"kind":"word_paragraph", "paragraph":1}, "另一份")], [(loc, "清单=孔雀蓝")]]
            self.assertEqual(logical["originals"], [
                {"format":fmt, "slot":i, "name":name, "sha256":digest,
                 "units":[{"locator":where, "text":text, **({"cell_type":"text"} if fmt=="xlsx" else {})}
                          for where,text in unit]}
                for i, ((name, _, digest), fmt, unit) in enumerate(zip(src, ("txt","docx","docx","xlsx"), units), 1)])
            if grammar:
                g = request["grammar"]
                self.assertIn("citation ::= cite-txt | cite-docx | cite-xlsx", g)
                self.assertIn(r'cite-docx ::= "{\"slot\":" ("2" | "3")', g)
                self.assertIn(r'cite-xlsx ::= "{\"slot\":" ("4")', g)
                self.assertIn(r'cite-txt ::= "{\"slot\":" ("1")', g)
                self.assertNotIn("@SLOT@", g)
                for value in ("清单 & 说明", "负责人", "同名", "C27", "孔雀蓝"):
                    self.assertNotIn(value, g)

    def test_typed_all_office_arities_scope_only_selected_slots(self):
        # One-file Word is typed too; a pure Office batch never claims TXT support.
        word, book = self.inputs()[1], self.inputs()[3]
        for n in range(1, 9):
            originals = tuple((word, book)[i % 2] for i in range(n))
            with self.subTest(n=n), peer(response(payload())) as (port, captures):
                req = prepare_request(LocalModelConfig("demo/model:tiny", port, True), "q", originals,
                                      sealed_manifest=self.pins(originals))
                self.assertEqual(req.send(lambda i: i is req.intent).state, "received")
            data = json.loads(captures[0][1])
            g = data["grammar"]
            self.assertNotIn("cite-txt", g)
            self.assertEqual("cite-xlsx" in g, n > 1)
            for fmt, start in (("docx", 1), ("xlsx", 2)):
                if start <= n:
                    rules = [r for r in g.splitlines() if r.startswith("cite-" + fmt + " ::=")]
                    self.assertEqual(len(rules), 1)
                    self.assertIn("(" + " | ".join(f'"{j}"' for j in range(start,n+1,2)) + ")", rules[0])
            self.assertEqual(len(json.loads(data["messages"][1]["content"])["originals"]), n)

    def test_rejected_typed_grammar_is_not_retried_as_free_json(self):
        src = self.inputs()
        with peer(as_http(b'{"error":"unknown grammar"}', code=b"400 Bad Request")) as (port, captures):
            req = prepare_request(LocalModelConfig("demo/model:tiny", port, True),
                                  "q", src, sealed_manifest=self.pins(src))
            result = req.send(lambda i: i.grammar)
            self.assertEqual((result.state, result.attempted, result.raw_reply), ("invalid_response", True, None))
            self.assertEqual(req.send(lambda _: True).state, "already_used")
        self.assertEqual(len(captures), 1)
        self.assertIn("grammar", json.loads(captures[0][1]))

    def test_typed_failures_no_network_no_fallback_and_separate_manifest_required(self):
        from attachment_typed_sources import TypedSourceError
        src = self.inputs()
        pins = self.pins(src)
        renamed = (src[0], ("other.docx", *src[1][1:]), *src[2:])
        changed = (src[0], (src[1][0], b"not a ZIP", sha(b"not a ZIP")), *src[2:])
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0)); listener.listen(1); listener.settimeout(.04)
            for grammar in (False, True):
                cfg = LocalModelConfig("demo/model:tiny", listener.getsockname()[1], grammar)
                for originals, manifest in ((src, None), (src, pins[:-1]), (src, pins[::-1]),
                        (renamed, pins), (changed, self.pins(changed)), (src[::-1], pins)):
                    with self.subTest(grammar=grammar), self.assertRaises(TypedSourceError):
                        prepare_request(cfg, "where?", originals, sealed_manifest=manifest)
            with self.assertRaises(TimeoutError):
                listener.accept()

    def test_typed_consent_denial_or_same_name_swap_emits_no_http(self):
        src = self.inputs()
        changed = (src[0], src[2], src[1], src[3])
        with peer(b"unused") as (port, captured):
            cfg = LocalModelConfig("demo/model:tiny", port, True)
            old = prepare_request(cfg, "q", src, sealed_manifest=self.pins(src))
            new = prepare_request(cfg, "q", changed, sealed_manifest=self.pins(changed))
            self.assertNotEqual(old.intent.request_sha256, new.intent.request_sha256)
            self.assertNotEqual(old.intent.sources, new.intent.sources)
            result = new.send(lambda intent: intent == old.intent)
            self.assertEqual((result.state, result.attempted), ("not_authorized", False))
            self.assertEqual(new.send(lambda _: True).state, "already_used")
        self.assertEqual(captured, [b""])


if __name__ == "__main__":
    unittest.main()
