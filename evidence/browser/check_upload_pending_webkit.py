"""Private WebKit/HTTP/SQLite proof of an honest pending upload, never a Windows acceptance.

Run: bash evidence/mobile/run_webkit_relay_draft.sh upload-pending
The exact receipt is deliberately corrupted on its original connection. The
content and task are real disposable SQLite records, and there is no model.
"""
from contextlib import ExitStack, closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.browser.mismatched_upload_wire import mismatched_upload_wire
from evidence.mobile.run_webkit_relay_draft import Browser
from server import Handler
from test_task_alerts import running_httpd


CONTENT = b"synthetic proof"
DIGEST = sha256(CONTENT).hexdigest()
LABEL = "Unconfirmed synthetic write task"


class UploadPendingWebKit(unittest.TestCase):
    def scenario(self, *, contend):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            db, cert = folder / "assistant.sqlite", folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048",
                            "-nodes", "-days", "1", "-subj", "/CN=Disposable local fixture",
                            "-keyout", str(folder / "key"), "-out", str(cert)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15)
            service = stack.enter_context(running_httpd(db))
            api = AssistantAPI(service.server_port)
            key = api.request("/api/tasks", {"instruction": LABEL, "expected": None})["batch_id"]
            origin = f"http://127.0.0.1:{service.server_port}"
            fallback, original_reply = Event(), Handler.reply

            def respond(handler, status, body, html=False):
                if handler.server is service:
                    if handler.path == "/" and html:
                        # Suppress only passive 2.5s list ticks. Real action,
                        # upload and fallback fetch remain untouched.
                        clock = (b"const oldInterval=window.setInterval;window.setInterval=(fn,ms,...args)=>"
                                 b"ms===2500?0:oldInterval(fn,ms,...args);")
                        body = body.replace(b"'use strict';", b"'use strict';" + clock, 1)
                    elif handler.path == "/api/tasks" and handler.command == "GET" and fallback.is_set():
                        status, body = 503, {"error": "Synthetic list failure"}
                return original_reply(handler, status, body, html)

            with patch.object(Handler, "reply", respond):
                browser = Browser(stack, cert)
                browser.navigate(origin + "/#task=" + key)
                browser.expect("document.querySelector('#instruction').textContent===" + json.dumps(LABEL)
                               + "&&!document.querySelector('#upload').disabled", "stock exact task")
                with mismatched_upload_wire(service, key, DIGEST) as (_, phases):
                    # A separate real SQLite writer holds only the fixture's
                    # database. No injected sleep, fake commit or fake POST.
                    blocker = stack.enter_context(closing(sqlite3.connect(db, timeout=1, isolation_level=None)))
                    if contend:
                        blocker.execute("BEGIN IMMEDIATE")
                    fallback.set()
                    try:
                        began = monotonic()
                        browser.act("""const dt=new DataTransfer();
                            dt.items.add(new File(['synthetic proof'],'unconfirmed.txt',{type:'text/plain'}));
                            document.querySelector('#picker').files=dt.files;
                            window.audit={start:performance.now(), settled:null, pending:null,
                                posts:0, lists:0, headers:null};
                            window.fetch=(orig=>async function(input,init){
                                const path=new URL(input,location.href).pathname;
                                if(init?.method==='POST'&&path.endsWith('/files')) audit.posts++;
                                if((!init?.method||init.method==='GET')&&path==='/api/tasks')audit.lists++;
                                const res=await orig.call(this,input,init);
                                if(init?.method==='POST'&&path.endsWith('/files'))audit.headers=res.status;
                                return res;
                            })(window.fetch);
                            const n=document.querySelector('#notice');
                            new MutationObserver(()=>{
                                if(n.textContent.includes('等待本机确认')&&audit.pending===null)
                                    audit.pending=performance.now()-audit.start;
                                if(n.textContent.includes('没有收到匹配')&&!document.querySelector('#new').disabled&&audit.settled===null)
                                    audit.settled=performance.now()-audit.start;
                            }).observe(document.body,{subtree:true,childList:true,attributes:true,characterData:true});
                            document.querySelector('#upload').click();""")
                        if contend:
                            # At the unchanged 5s UI receipt gate the real
                            # writer is still awaiting BEGIN. Pending is not
                            # success or permission to switch/replay/clear.
                            while monotonic() < began + 5.1:
                                browser.spin(.025)
                            self.assertIn("inbox-write-begin", phases)
                            self.assertNotIn("inbox-write-admitted", phases)
                            self.assertNotIn("exact-receipt-altered", phases)
                            browser.expect("audit.posts===1&&audit.lists===0&&audit.headers===null&&"
                                           "audit.settled===null&&audit.pending!==null&&audit.pending<=5000&&"
                                           "document.querySelector('#notice').textContent.includes('等待本机确认')&&"
                                           "document.querySelector('#notice').textContent.includes('不要重复提交')&&"
                                           "document.querySelector('#new').disabled&&document.querySelector('#picker').disabled&&"
                                           "document.querySelector('#picker').files.length===1&&document.querySelector('#upload').disabled&&"
                                           "document.querySelector('#start').disabled&&Array.from(document.querySelectorAll('#list button')).every(b=>b.disabled)",
                                           "show only pending while original SQLite upload still waits")
                    finally:
                        if blocker.in_transaction:
                            blocker.rollback()
                    browser.expect("!document.querySelector('#new').disabled&&"
                                   "document.querySelector('#notice').textContent.includes('没有收到匹配的任务回执')&&"
                                   "document.querySelector('#notice').textContent.includes('不要重复提交')&&"
                                   "document.querySelector('#counts').textContent==='已就绪 0 / 手动收齐'&&"
                                   "document.querySelector('#picker').files.length===1&&audit.posts===1&&"
                                   "audit.lists===1&&audit.headers===200&&audit.settled!==null",
                                   "original mismatched receipt retained picker and did not replay")
                    if not contend:
                        browser.expect("audit.settled<=5000", "ordinary mismatch must still settle within 5s")
                    self.assertEqual(phases.count("server-post"), 1)
                    self.assertEqual(phases.count("exact-receipt-altered"), 1)
                    row = api.request("/api/tasks/" + key)
                    self.assertEqual((row["ready"], [f["sha256"] for f in row["files"]]), (1, [DIGEST]))

    def test_normal_mismatched_receipt_still_settles_in_five_seconds(self):
        self.scenario(contend=False)

    def test_contended_original_shows_pending_without_unlock_or_replay(self):
        self.scenario(contend=True)


if __name__ == "__main__":
    private_display()
    unittest.main(verbosity=2)
