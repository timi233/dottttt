"""Manual ordinary followup requests: exact replay/read, linked reminder, real Tk."""
from contextlib import closing
from datetime import datetime, timedelta
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_to_utc
from assistant_store import AssistantStore
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native
from test_proposal_http import local_app, request
from test_web_review_create_receipts_http import _lost_post

ROUTE = BASE + "/followups"
TEXT, STEP = "合成本机跟进", "核对样例并整理"
DUE = "2099-03-01T10:00:00.000000+00:00"


class FollowupReceipt(unittest.TestCase):
    def test_linked_plan_is_atomic_exact_and_cannot_be_revived(self):
        with TemporaryDirectory() as tmp, closing(AssistantStore(Path(tmp) / "fixture.sqlite")) as store:
            payload = {"text": TEXT, "next_step": STEP, "due_at": DUE, "request_id": "a"*32}
            receipt = store.new_followup(**payload)
            row, reminder = receipt["followup"], receipt["reminder"]
            self.assertEqual((row["id"], row["reminder_id"], reminder["text"], reminder["due_at"]),
                             (payload["request_id"], reminder["id"], f"跟进：{TEXT} · {STEP}", DUE))
            self.assertEqual(store.followup_receipt(row["id"]), receipt)
            self.assertEqual(store.new_followup(**payload), receipt)
            for change in ({"text":"different"}, {"next_step":"wrong"}, {"due_at":None},
                           {"due_at":"2099-03-02T10:00:00Z"}):
                with self.assertRaises(ValueError):
                    store.new_followup(**{**payload, **change})
            self.assertEqual((len(store.followups()), len(store.reminders())), (1, 1))
            store.complete_followup(row["id"])
            terminal = store.followup_receipt(row["id"])
            self.assertEqual((terminal["followup"]["state"], terminal["reminder"]["state"]), ("done", "cancelled"))
            self.assertEqual(store.new_followup(**payload), terminal)
            self.assertEqual(store.tick("2100-01-01T00:00:00Z"), [])
            self.assertEqual(store.alerts(), [])
            undated = store.new_followup(TEXT, STEP, request_id="b"*32)
            self.assertIsNone(undated["reminder"])
            self.assertIsNone(undated["followup"]["reminder_id"])
            self.assertEqual(store.new_followup(TEXT, STEP, request_id="b"*32), undated)
            self.assertNotEqual(store.new_followup(TEXT, STEP)["id"], undated["followup"]["id"])
            # Corrupt synthetic linkage must withhold both exact receipt and
            # same-ID duplicate request rather than creating a replacement.
            with store._tx(True):
                store._db.execute("UPDATE assistant_reminders SET text=? WHERE id=?", ("wrong",reminder["id"]))
            with self.assertRaises(ValueError):
                store.followup_receipt(row["id"])
            with self.assertRaises(ValueError):
                store.new_followup(**payload)
            self.assertEqual((len(store.followups()), len(store.reminders())), (3,1))

    def test_real_http_lost_response_restart_and_origin_duplicate_guards(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp).resolve() / "fixture.sqlite"
            ident = "c"*32
            payload = {"text":TEXT, "next_step":STEP, "due_at":DUE, "request_id":ident}
            exact = ROUTE + "/" + ident
            def assert_call(port,path,data=None,status=200):
                code, value = request(port,path,data)
                self.assertEqual(code,status,value)
                return value
            with local_app(db) as port:
                def raw(body, *, path=ROUTE, headers=None, status):
                    with closing(HTTPConnection("127.0.0.1",port,timeout=6)) as conn:
                        conn.request("GET" if body is None else "POST", path, body,
                                     {"Content-Type":"application/json", **(headers or {})})
                        reply = conn.getresponse()
                        self.assertEqual(reply.status,status)
                        self.assertEqual(reply.getheader("Cache-Control"),"no-store")
                        return json.loads(reply.read())
                encoded = json.dumps(payload)
                same={"Sec-Fetch-Site":"same-origin","Origin":f"http://127.0.0.1:{port}"}
                for key in payload:
                    ambiguous = encoded[:-1] + "," + json.dumps(key) + ':"other"}'
                    raw(ambiguous, headers=same, status=400)
                for site in ("same-site","cross-site","none"):
                    raw(encoded,headers={**same,"Sec-Fetch-Site":site},status=403)
                    self.assertNotIn("followup",raw(None,path=exact,headers={"Sec-Fetch-Site":site},status=403))
                self.assertEqual(assert_call(port,BASE)["followups"],[])
                _lost_post(port,ROUTE,payload)
            with local_app(db) as port:
                saved=assert_call(port,exact)
                row, reminder = saved["followup"], saved["reminder"]
                self.assertEqual(row["reminder_id"], reminder["id"])
                self.assertEqual(assert_call(port,ROUTE,payload),saved)
                assert_call(port,ROUTE,{**payload,"next_step":"wrong"},status=400)
                self.assertEqual(request(port,exact,origin="https://different.invalid")[0],403)
                _lost_post(port,ROUTE,{"id":ident,"complete":True})
            with local_app(db) as port:
                ended=assert_call(port,exact)
                self.assertEqual((ended["followup"]["state"],ended["reminder"]["state"]),("done","cancelled"))
                self.assertEqual(assert_call(port,ROUTE,payload),ended)
                overview=assert_call(port,BASE)
                self.assertEqual((len(overview["followups"]),len(overview["reminders"]),overview["alerts"]),(1,1,[]))


@unittest.skipUnless(sys.platform in ("linux","darwin") and (sys.platform=="darwin" or os.getenv("DISPLAY")),
                     "native Unix display required")
class NativeFollowupReceipt(unittest.TestCase):
    def test_real_followup_button_lost_create_only_reads_exact_and_keeps_terminal_across_restart(self):
        # Each actual GUI lifetime has its own interpreter. Do not retain a
        # destroyed Tk interpreter for a later service thread's cyclic GC.
        with TemporaryDirectory() as tmp:
            for phase in ("arrange", "restart"):
                child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                                        "--native-lifetime", tmp, phase],
                                       capture_output=True, text=True, timeout=45)
                self.assertEqual(child.returncode,0,child.stdout + child.stderr[-3000:])

    def native_lifetime(self, folder, lifetime):
        from tkinter import Toplevel
        case=native.OrdinaryMemoryNative()
        real=AssistantAPI.request
        when=(datetime.now()+timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
        posts,reads=[],[]
        proof_path = folder / "witness.json"
        proof = {} if lifetime=="arrange" else json.loads(proof_path.read_text(encoding="utf-8"))
        due = datetime.fromisoformat(local_to_utc(when)).isoformat(timespec="microseconds")
        bad_read=True
        bad_overview=False
        phase=0

        def wrapped(api,path,data=None):
            if path==ROUTE and data and "text" in data:
                posts.append(data.copy())
                reply=real(api,path,data)
                self.assertEqual(reply["followup"]["state"],"open")
                raise ClientError("真实本机保存完成，合成回执断线")
            if path.startswith(ROUTE+"/") and data is None:
                reads.append(path)
                receipt=real(api,path,data)
                if bad_read:
                    return {**receipt,"reminder":{**receipt["reminder"],"text":"错误的关联提醒"}}
                return receipt
            result=real(api,path,data)
            if path==BASE and data is None and bad_overview:
                return {**result,"followups":[proof["open"]],
                         "reminders":[proof["open_reminder"], proof["decoy"]]}
            return result

        def review(app, choice):
            errors, clicked=[],[]
            deadline=monotonic()+4
            def descendants(w):
                for child in w.winfo_children():
                    yield child
                    yield from descendants(child)
            def drive():
                dialogs=[w for w in app.root.winfo_children() if isinstance(w,Toplevel)]
                dialog=next((w for w in dialogs if w.title()=="未确认的跟进" and w.winfo_viewable()),None)
                if dialog is None:
                    if monotonic()<deadline:
                        app.root.after(15,drive); return
                    errors.append(AssertionError("实际核对对话框未出现"))
                    for w in dialogs: w.destroy()
                    return
                try:
                    widgets=list(descendants(dialog))
                    labels="\n".join(w.cget("text") for w in widgets if w.winfo_class()=="TLabel")
                    self.assertIn(proof["id"],labels)
                    self.assertIn(proof["open"]["due_at"],labels)
                    text,=[w for w in widgets if w.winfo_class()=="Text"]
                    self.assertEqual(text.get("1.0","end-1c"),"跟进：\n"+TEXT+"\n\n下一步：\n"+STEP)
                    self.assertEqual(text.cget("state"),"disabled")
                    button,=[w for w in widgets if w.winfo_class()=="TButton" and w.cget("text")==choice]
                    clicked.append(choice); button.invoke()
                except BaseException as exc:
                    errors.append(exc); dialog.destroy()
            app.root.after(15,drive)
            case.click(app.panels["followups"][0],"查看并核对跟进…")
            if errors: raise errors[0]
            self.assertEqual(clicked,[choice])

        def driver(app):
            nonlocal phase,bad_read,bad_overview
            if not app.snapshot or app.active:
                return False
            self.assertFalse(app.snapshot["model_enabled"])
            frame=app.panels["followups"][0]
            app.tabs.select(frame)
            if phase==0:
                real(app.api,BASE+"/reminders",{"text":f"跟进：{TEXT} · {STEP}","due_at":due})
                with patch.object(app,"prompt_text",side_effect=[TEXT,STEP]),patch.object(
                        app,"prompt_reminder_time",return_value=when):
                    case.click(frame,"新建跟进")
            elif phase==1:
                state=real(app.api,BASE)
                row,=state["followups"]
                reminder,=[r for r in state["reminders"] if r["id"]==row["reminder_id"]]
                decoy,=[r for r in state["reminders"] if r["id"]!=row["reminder_id"]]
                proof.update(id=row["id"],open=row,open_reminder=reminder,decoy=decoy,
                             epoch=state["memory_create_epoch"])
                self.assertEqual((reminder["text"],reminder["due_at"]),(decoy["text"],decoy["due_at"]))
                self.assertEqual(posts,[{"request_id":row["id"],"text":TEXT,"next_step":STEP,
                                        "due_at":row["due_at"],"epoch":proof["epoch"]}])
                self.assertEqual(app.snapshot["followups"],[])
                self.assertEqual(app.snapshot["reminders"],[decoy])  # same text/time sibling remains
                self.assertEqual(reads,[])
                review(app,"关闭")
                self.assertEqual(reads,[])
                review(app,"仅核对保存状态")
            elif phase==2:
                self.assertEqual(app.snapshot["followups"],[])
                self.assertEqual(app.snapshot["reminders"],[proof["decoy"]])
                self.assertEqual(reads,[ROUTE+"/"+proof["id"]+"/epoch/"+proof["epoch"]])
                # Another authorized local control has completed the same
                # saved followup. The exact new read must not reactivate it.
                real(app.api,ROUTE,{"id":proof["id"],"complete":True})
                bad_read=False
                bad_overview=True
                review(app,"仅核对保存状态")
            elif phase==3:
                row,=app.snapshot["followups"]
                self.assertEqual((row["id"],row["state"]),(proof["id"],"done"))
                self.assertEqual(len(posts),1)
                self.assertEqual(reads,[ROUTE+"/"+proof["id"]+"/epoch/"+proof["epoch"]]*2)
                self.assertIsNone(app._pending_followup_create)
                saved=real(app.api,ROUTE+"/"+proof["id"])
                linked,=[r for r in app.snapshot["reminders"] if r["id"]==row["reminder_id"]]
                self.assertEqual(linked,saved["reminder"])
                self.assertEqual(linked["state"],"cancelled")
                self.assertIn(proof["decoy"],app.snapshot["reminders"])
                remframe,_,box,_=app.panels["reminders"]
                app.tabs.select(remframe)
                box.selection_clear(0,"end");box.selection_set(box._row_ids.index(linked["id"]))
                app.panel_detail("reminders")
                self.assertTrue(app._cancel_plan_button.instate(["disabled"]))
                bad_overview=False
                app.refresh()
            elif phase==4:
                row,=app.snapshot["followups"]
                self.assertEqual(row["state"],"done")
                self.assertEqual(len(posts),1)
                return True
            phase+=1
            return False

        def restart(app):
            if not app.snapshot or app.active:
                return False
            row,=app.snapshot["followups"]
            reminder,=[r for r in app.snapshot["reminders"] if r["id"]==row["reminder_id"]]
            self.assertIn(proof["decoy"], app.snapshot["reminders"])
            self.assertEqual((row["id"],row["state"],reminder["state"]),(proof["id"],"done","cancelled"))
            self.assertEqual(app.snapshot["alerts"],[])
            self.assertEqual((posts,reads),([],[]))
            return True

        with patch.object(AssistantAPI,"request",wrapped):
            db=folder.resolve()/"fixture.sqlite"
            case.run_app(db,driver if lifetime=="arrange" else restart)
        if lifetime=="arrange":
            proof_path.write_text(json.dumps(proof,ensure_ascii=False),encoding="utf-8")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--native-lifetime" and sys.argv[3] in ("arrange","restart"):
        NativeFollowupReceipt().native_lifetime(Path(sys.argv[2]),sys.argv[3])
    else:
        unittest.main(verbosity=2)
