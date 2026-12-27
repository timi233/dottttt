"""Real native owner confirmation and one enrolled current-only synthetic operation."""
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing
import os
import sqlite3
import ssl
import shutil
import subprocess
import sys
from unittest import TestCase, main, skipUnless
from uuid import uuid4

from mobile_enrolled_text import SEND_ROUTE, REPLY_ROUTE, EnrolledTextPermission, open_enrolled_text_channel
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_native_enrolled_desktop import open_enrolled_desktop_pilot
from test_task_alerts import running_httpd
import test_mobile_enrolled_text as text_fixture
import test_mobile_native_enrolled_desktop as desktop_fixture
import test_mobile_native_enrolled_send as send_fixture

PROMPT="Synthetic owner-approved one new message."
ANSWER=text_fixture._ANSWER


def exercise(mode):
    # Local class avoids inheriting/discovering a large already-passed suite.
    # This genuinely mounts its existing explicitly opted-in source pilot.
    class Harness(desktop_fixture.EnrolledDesktopPilotNative):
        boot=text_fixture.EnrolledTextKernel.boot
        state=text_fixture.EnrolledTextKernel.state
        text_wire=text_fixture.EnrolledTextKernel.text_wire
        tasks=text_fixture.EnrolledTextKernel.tasks
        wait_result=text_fixture.EnrolledTextKernel.wait_result
        share_from_main_window=send_fixture.NativeEnrolledSendTests.share_from_main_window
        def runTest(self):
            pass

    case=Harness()
    root=app=None
    try:
        Harness.setUpClass()
        case.setUp()
        # Two physical conversations with the same visible title.
        with closing(sqlite3.connect(case.app_path)) as db, db:
            db.execute("UPDATE assistant_threads SET title=? WHERE id=?",
                       (case.selected["title"],case.other["id"]))
        case.synthetic=text_fixture._Synthetic()
        case.addCleanup(case.synthetic.close)
        provider=LoopbackMobileTextProvider("synthetic-not-a-real-model",case.synthetic.server_port,
                                             enabled=True,timeout_seconds=4)
        case.channel=open_enrolled_text_channel(enabled=True,confirmed=True,owner=case.owner,local_model=provider)
        case.assertIsNotNone(case.channel)
        case.addCleanup(case.channel.close)
        case.editor_grant=None
        root=case.make_root()
        app=open_enrolled_desktop_pilot(enabled=True,root=root,service=case.service,owner=case.owner,
                                        send_channel=case.channel)
        case.cookie=case.confirm()
        case.conversation=scope=case.share_from_main_window(root,app)
        case.assertEqual({row["title"] for row in app.thread_rows},{case.selected["title"]})
        panel=app._outbound_ui._send
        case.pump(root,lambda:panel._allow.winfo_viewable())
        case.assertIsNone(case.channel._permission)
        case.assertEqual(case.text_wire(REPLY_ROUTE,{}),b"")
        operation=str(uuid4())
        body={"operation_id":operation,"text":PROMPT,"grant":"0"*32}
        case.assertEqual(case.text_wire(SEND_ROUTE,body),b"")
        case.assertEqual(case.tasks(),[])
        old_port=app.api.port
        seen=[]
        widget=".__tk__messagebox"

        def approve(*, replacement_port=None):
            if not int(root.tk.call("winfo","exists",widget)) or not int(root.tk.call("winfo","viewable",widget)):
                root.after(15,lambda:approve(replacement_port=replacement_port))
                return
            title=root.tk.call("wm","title",widget)
            labels=[]
            for candidate in root.tk.splitlist(root.tk.call("winfo","children",widget)):
                if root.tk.call("winfo","class",candidate) in ("Label","TLabel"):
                    labels.append(str(root.tk.call(candidate,"cget","-text")))
            seen.append((title,"\n".join(labels)))
            # A selection notification can lag behind a native widget's
            # physical choice. Simulate that event boundary without calling
            # product mutation/owner APIs for the new selection.
            if mode=="queued":
                other=next(i for i,r in enumerate(app.thread_rows) if r["id"]==case.other["id"])
                app.threads.selection_clear(0,"end")
                app.threads.selection_set(other)
                case.assertEqual(app.chat_id,scope.thread)
            if replacement_port is not None:
                app.api.port=replacement_port
            root.tk.call(widget+".yes","invoke")

        def click(replacement_port=None):
            alarm=root.after(3000,lambda:root.tk.call("destroy",widget) if int(
                root.tk.call("winfo","exists",widget)) else None)
            root.after(20,lambda:approve(replacement_port=replacement_port))
            try:
                panel._allow.invoke()
            finally:
                root.after_cancel(alarm)
            case.assertEqual(len(seen),1,"exact real approval messagebox was not shown")
            case.assertEqual(str(seen[0][0]),"允许从手机发一条新消息？")

        if mode=="stale-service":
            with TemporaryDirectory() as folder,running_httpd(Path(folder)/"other.sqlite") as other:
                try:
                    click(other.server_port)
                    case.assertIsNone(case.channel._permission,
                                      "old native approval granted send after changing current service")
                    case.assertEqual(case.text_wire(REPLY_ROUTE,{}),b"")
                    case.assertEqual(case.tasks(),[])
                finally:
                    app.api.port=old_port
        elif mode=="queued":
            click()
            case.assertIsNone(case.channel._permission,
                              "queued physical thread selection still granted old conversation send")
            case.assertEqual(case.text_wire(REPLY_ROUTE,{}),b"")
            case.assertEqual(case.tasks(),[])
        else:
            click()
            permit=case.channel._permission
            case.assertIs(type(permit),EnrolledTextPermission)
            case.assertIs(permit.scope,scope)
            case.assertLessEqual(permit.expires,scope.expires)
            # The separate SEND review identifies its exact local conversation,
            # not merely a phone label or an ambiguous same-title tab.
            case.assertIn(case.selected["title"],seen[0][1])
            case.assertIn(scope.thread,seen[0][1])
            case.assertNotIn(case.other["id"],seen[0][1])
            case.assertNotIn(permit.selector,seen[0][1])
            case.assertIn("许可最多 120 秒",seen[0][1])
            ready=case.state(case.text_wire(REPLY_ROUTE,{}))
            case.assertEqual(ready,{"state":"send_ready","expires_at":permit.expires,"grant":permit.selector})
            case.editor_grant=ready["grant"]
            body={"operation_id":operation,"text":PROMPT}
            if mode=="expiry":
                # Existing fixture-controlled pairing wall clock, not the
                # host clock and not a mocked permission or model reply.
                case.wall[0]=permit.expires
                case.assertEqual(case.text_wire(REPLY_ROUTE,{}),b"")
                case.assertEqual(case.text_wire(SEND_ROUTE,body),b"")
                case.pump(root,lambda:case.channel._permission is None)
                case.wall[0]-=1
                case.assertEqual(case.text_wire(REPLY_ROUTE,{}),b"")
                case.assertEqual(case.text_wire(SEND_ROUTE,body),b"")
                case.assertEqual(case.tasks(),[])
            else:
                case.assertEqual(case.text_wire(SEND_ROUTE,body,cert=case.probe),b"")
                case.assertEqual(case.text_wire(SEND_ROUTE,body|{"thread_id":case.other["id"]}),b"")
                case.assertEqual(case.tasks(),[])
                case.assertEqual(case.state(case.text_wire(SEND_ROUTE,body)),
                                 {"state":"pending","operation_id":operation})
                case.assertTrue(case.synthetic.begin.wait(2))
                case.pump(root,lambda:"额度已使用" in panel._status.get())
                case.assertEqual(case.text_wire(SEND_ROUTE,body),b"")
                case.assertEqual(case.text_wire(SEND_ROUTE,body|{"operation_id":str(uuid4())}),b"")
                case.synthetic.finish.set()
                case.assertEqual(case.wait_result(operation),{"state":"complete","operation_id":operation,"text":ANSWER})
                case.assertEqual(case.tasks(),[(operation,scope.thread,"complete",1,PROMPT)])
                case.assertEqual(len(case.synthetic.requests),1)
                _,doc=case.synthetic.requests[0]
                case.assertEqual([m["role"] for m in doc["messages"]],["system","user"])
                case.assertEqual(doc["messages"][1],{"role":"user","content":PROMPT})
                case.assertNotIn("tools",doc)
                case.assertEqual(case.assistant.history(scope.thread)[-1]["text"],ANSWER)
                case.assertEqual(case.assistant.history(case.other["id"]),[])
                panel._revoke.invoke()
                case.assertEqual(case.text_wire(REPLY_ROUTE,{"operation_id":operation}),b"")
                case.assertEqual(case.text_wire(SEND_ROUTE,body),b"")
        case.assertLessEqual(len(case.synthetic.requests),int(mode=="positive"))
    finally:
        if root is not None:
            case.clean(root,app)
        root=app=None
        case.assertTrue(case.doCleanups(),"native enrolled fixture cleanup failed")
        Harness.doClassCleanups()
        case.assertFalse(Harness.tearDown_exceptions,"synthetic TLS class cleanup failed")


@skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS")
            and ssl.HAS_TLSv1_3 and shutil.which("openssl")
            and not ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).cert_store_stats()["x509"],
            "private native display, isolated mTLS and no ambient trust required")
class NativeEnrolledOwnerSendExact(TestCase):
    def scenario(self,mode):
        result=subprocess.run([sys.executable,"-B",__file__,"--fixture",mode],
                              capture_output=True,text=True,timeout=50)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr[-3500:])

    def test_actual_owner_yes_one_operation_exact_thread_and_original_reply(self):
        self.scenario("positive")
    def test_explicit_permission_expires_without_renewal_or_clock_rollback(self):
        self.scenario("expiry")
    def test_queued_physical_conversation_change_does_not_grant_old_send(self):
        self.scenario("queued")
    def test_old_service_review_does_not_grant_after_destination_replacement(self):
        self.scenario("stale-service")


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(sys.argv[2])
    else:
        main()
