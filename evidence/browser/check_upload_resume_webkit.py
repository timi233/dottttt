"""Explicit WebKit retry of a partially received selection. No actual model or device.

Run: bash evidence/mobile/run_webkit_relay_draft.sh upload-resume
"""
from base64 import b64decode
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
import json
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler, Problem, Workbench
from test_task_alerts import running_httpd


class ResumeOriginalSelection(unittest.TestCase):
    def scenario(self, fault, unsafe_read=None):
        originals = [("同名.txt", "标记：A-013"), ("同名.txt", "标记：B-027"), ("第三份.txt", "标记：C-044")]
        digests = [sha256(s.encode()).hexdigest() for _, s in originals]
        with ExitStack() as stack:
            root = Path(stack.enter_context(TemporaryDirectory()))
            db, cert = root / "private.sqlite", root / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                            "-nodes", "-days", "1", "-subj", "/CN=Disposable fixture",
                            "-keyout", str(root / "leaf.key"), "-out", str(cert)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
            svc = stack.enter_context(running_httpd(db))
            api = AssistantAPI(svc.server_port)
            instruction = "查原文字段：标记"
            key = api.request("/api/tasks", {"instruction": instruction, "expected": 3})["batch_id"]
            path = "/api/tasks/" + key
            posts, reads = [], []
            retry = []
            real_upload, real_reply = Workbench.upload, Handler.reply

            def upload(wb, key_, payload):
                if wb is svc.workbench and key_ == key:
                    digest = sha256(b64decode(payload["data"], validate=True)).hexdigest()
                    posts.append((payload["event_id"], digest))
                    # Refuse exactly one upload BEFORE the real write.
                    if len(posts) == 2 and fault == "not-committed":
                        raise Problem(503, "本次收件暂不可用。")
                return real_upload(wb, key_, payload)

            def reply(handler, status, body, *a, **kw):
                if handler.server is svc:
                    if handler.command == "POST" and handler.path == path + "/files" and status == 200:
                        if len(posts) == 2 and fault == "committed":
                            # Real second commit, lost usable response on its own connection.
                            status, body = 503, {"error": "本次回执暂不可用。"}
                    if handler.command == "GET" and handler.path == path and retry and body.get("state") == "collecting":
                        reads.append(tuple(row["sha256"] for row in body["files"]))
                        if unsafe_read == "unavailable" and len(reads) == 1:
                            status, body = 503, {"error": "合成读取失败。"}
                        if unsafe_read == "changed" and len(reads) == 1:
                            # All public identity and filenames are unchanged. A row's original
                            # bytes no longer agree with the *same selected* second File.
                            body = {**body, "files": [{**f, "sha256": digests[0]} if i == 1 else f
                                                     for i, f in enumerate(body["files"])]}
                return real_reply(handler, status, body, *a, **kw)

            stack.enter_context(patch.object(Workbench, "upload", upload))
            stack.enter_context(patch.object(Handler, "reply", reply))
            page = Browser(stack, cert)
            page.navigate(f"http://127.0.0.1:{svc.server_port}/#task={key}")
            page.expect("document.querySelector('#instruction').textContent===" + json.dumps(instruction),
                        "exact collecting task")
            files = json.dumps(originals, ensure_ascii=True)
            page.act("const transfer=new DataTransfer();for(const [name,content] of " + files
                     + ")transfer.items.add(new File([content],name,{type:'text/plain'}));"
                     "document.querySelector('#picker').files=transfer.files;document.querySelector('#upload').click()")
            n = 1 if fault == "not-committed" else 2
            page.expect("!document.querySelector('#upload').disabled && document.querySelector('#picker').files.length===3"
                        f"&&document.querySelector('#counts').textContent==='已就绪 {n} / 3'"
                        "&&document.querySelector('#notice').textContent.includes('暂不可用')", "picker retained")
            self.assertEqual([d for _, d in posts], digests[:2])
            # Give WebKit several real memory-pressure/idle cycles. The
            # retained FileList is unchanged, and no fixture stores its File
            # wrappers. A WeakMap alone can lose the first two event keys.
            page.act("""window.resumeChurn=0;function churn(){
                const scratch=Array.from({length:80000},(_,i)=>[i,'fixture-'+i,{index:i},new Uint8Array(8)]);
                window.churnWitness=scratch.length;
                window.resumeChurn++;
                if(window.resumeChurn<4)setTimeout(churn,0);
            }setTimeout(churn,0);""")
            page.expect("window.resumeChurn===4 && window.churnWitness===80000", "bounded wrapper pressure")
            page.expect("document.querySelector('#picker').files.length===3 && "
                        "document.querySelector('#upload').textContent==='核对并补齐所选文件'",
                        "same retained selection remains resumable")
            retry.append(True)
            page.act("document.querySelector('#upload').click()")
            if unsafe_read:
                notice = "没有收到匹配" if unsafe_read == "changed" else "未补传任何文件"
                page.expect("!document.querySelector('#upload').disabled && document.querySelector('#picker').files.length===3"
                            "&&document.querySelector('#notice').textContent.includes(" + json.dumps(notice) + ")",
                            "changed original stops whole selection, including fresh third file")
                self.assertEqual(len(posts), 2)
                self.assertEqual(len(reads), 1)
                page.expect("document.querySelector('#upload').textContent==='核对并补齐所选文件'",
                            "refused receipt keeps active pick resumable")
                page.act("document.querySelector('#upload').click()")
            page.expect("document.querySelector('#state').textContent==='已完成' && "
                        "document.querySelector('#picker').files.length===0 && !document.querySelector('#downloadResult').hidden",
                        "one completed result, picker cleared after all receipts")
            expected = digests[:2] + (digests[1:] if fault == "not-committed" else digests[2:])
            self.assertEqual([d for _, d in posts], expected, "received original bytes transmitted again")
            if fault == "not-committed":
                self.assertEqual(posts[1][0], posts[2][0], "absent file must retain initial event")
            self.assertEqual(len(set(event for event, _ in posts)), 3)
            self.assertTrue(reads and list(reads[0]) == digests[:n], "explicit resume reconciles exact task")
            with closing(HTTPConnection("127.0.0.1", svc.server_port, timeout=5)) as conn:
                conn.request("GET", path + "/result.md")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                artifact = response.read().decode()
            self.assertIn("有多处匹配（共 3 处），原文值不一致，无法唯一确定", artifact)
            for (name, raw), digest in zip(originals, digests):
                self.assertIn(f"{name}\t{len(raw.encode())}\t{digest}", artifact)
            with sqlite3.connect(db) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM outbox WHERE batch_id=?", (key,)).fetchone(), (1,))
                self.assertEqual(conn.execute("SELECT filename,content FROM files WHERE batch_id=? ORDER BY seq", (key,)).fetchall(),
                                 [(name, text.encode()) for name, text in originals])

    def test_lost_response_does_not_resend_two_received_originals(self):
        self.scenario("committed")

    def test_not_committed_retries_only_missing_bytes_same_event(self):
        self.scenario("not-committed")

    def test_changed_same_name_read_receipt_never_skips_or_posts(self):
        self.scenario("committed", unsafe_read="changed")

    def test_unavailable_reconciliation_sends_nothing_and_keeps_selection(self):
        self.scenario("not-committed", unsafe_read="unavailable")


if __name__ == "__main__":
    private_display()
    unittest.main(verbosity=2)
