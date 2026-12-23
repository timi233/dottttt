"""Stock no-argument Unix desktop, independent processes, native X11 chooser.

All inputs live under a disposable private HOME. The only HTTP model peer is
a synthetic observer. The archive itself never gets transport authority.
"""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from uuid import uuid4

from assistant_store import AssistantStore
from desktop_local_model_settings import LocalModelPreferences, preview_model_setting
from evidence.desktop import test_ordinary_text_one_shot_unix as stock
from server import Workbench

ROOT=Path(__file__).resolve().parents[2]
TITLE="同名合成故事"
A1="  A 的原话，保留两端空格。  "
A2="A 的本地回信：折好纸船。"
N1="A 的一次性模型消息：纸船⛵"
N2="A 的一次性回复：\n蓝色船帆。"
B1="B 的私有合成标记 B-CD91"
FILE="真实附件测试标记 F-Q955"
MEMORY="合成记忆 M-U80"
DRAFT="合成操作草稿 D-L32"
EDIT="B 的未发送草稿；打开存档不能碰它。"
ALI="local-archive-test-adapter"
EXPORT="导出当前聊天记录…"
OPEN="打开聊天存档（只读）…"
A_ROWS=[("user",A1),("assistant",A2),("user",N1),("assistant",N2)]


def live_state(db):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as c:
        return tuple(c.iterdump())


def menu_action(app,label):
    bar=app.root.nametowidget(str(app.root.cget("menu")))
    seen=[]
    def descend(menu):
        end=menu.index("end")
        if end is None:
            return
        for i in range(end+1):
            kind=menu.type(i)
            if kind=="cascade":
                descend(app.root.nametowidget(str(menu.entrycget(i,"menu"))))
            elif kind=="command" and menu.entrycget(i,"label")==label:
                seen.append((menu,i))
    descend(bar)
    if len(seen)!=1 or seen[0][0].entrycget(seen[0][1],"state")=="disabled":
        raise AssertionError("expected enabled stock menu item "+label)
    seen[0][0].invoke(seen[0][1])


def dialog(app,title):
    # The native chooser is Tcl-created, not registered in Python's widget
    # map. Only look for the product's own Toplevel among Python children.
    def walk(w):
        for child in w.children.values():
            if child.winfo_class()=="Toplevel" and child.title()==title and child.winfo_viewable():
                return child
            if found:=walk(child):
                return found
    return walk(app.root)


def picker(root, path, *, reading=False, while_open=None):
    # Schedule real user controls inside tk_get{Save,Open}File's nested
    # event loop. Do not stub the dialog, network, disk or store methods.
    expected="选择要只读查看的聊天存档" if reading else "另存聊天存档（勿覆盖已有文件）"
    tk=root.tk
    observed=[]
    end=monotonic()+4
    def find(name):
        for ch in tk.splitlist(tk.call("winfo","children",name)):
            w=str(ch)
            if (str(tk.call("winfo","class",w))=="TkFDialog"
                    and int(tk.call("winfo","viewable",w)) and str(tk.call("wm","title",w))==expected):
                return w
            if found:=find(w):
                return found
    def choose():
        w=find(".")
        if not w:
            if monotonic()>=end:
                raise AssertionError("stock chooser did not open: "+expected)
            root.after(12,choose)
            return
        observed.append(str(tk.call("wm","title",w)))
        if while_open:
            while_open()
        if path is None:
            tk.call(w+".contents.f2.cancel","invoke")
        else:
            field=w+".contents.f2.ent"
            tk.call(field,"delete",0,"end")
            tk.call(field,"insert",0,str(path))
            tk.call(w+".contents.f2.ok","invoke")
    root.after(12,choose)
    return observed


def phase(name, a, b, leaf):
    root=Path.home().resolve()
    if (not stock.private_display() or root.parent!=Path("/tmp") or not root.name.startswith("archive-e2e-")
            or leaf not in ("main.json","occupied.json","link.json","blocked.json","broken.json","never.json")):
        raise RuntimeError("disposable archive display required")
    db=root/".local/share/dottttt/assistant.sqlite"
    path=root/"chosen"/leaf
    case=stock.OrdinaryOneShot()
    def scenario(app):
        yield lambda: app.snapshot and not app.active
        case.assertFalse(app.snapshot["model_enabled"])
        if name=="warm":
            return
        bar=app.root.nametowidget(str(app.root.cget("menu")))
        top_labels={bar.entrycget(i,"label") for i in range(bar.index("end")+1) if bar.type(i)=="cascade"}
        case.assertTrue({"本机服务","聊天存档"} <= top_labels,top_labels)
        original=live_state(db)
        if name=="attachment-chat":
            yield from case.active(app,b)
            try:
                menu_action(app,EXPORT)
            except AssertionError as exc:
                case.assertIn("expected enabled stock menu item",str(exc))
            yield lambda: not app.active
            if review:=dialog(app,"导出当前聊天记录"):
                seen=picker(app.root,path)
                stock.click(review,"另存为…")
                yield lambda: bool(seen) and not app.active
            case.assertIsNone(dialog(app,"导出当前聊天记录"))
            case.assertEqual(live_state(db),original)
            return
        if name in ("reopen","broken"):
            yield from case.active(app,b)
            case.typed(app,EDIT)
            old_history=app.history.get("1.0","end-1c")
            old_snap=live_state(db)
            seen=picker(app.root,path,reading=True)
            menu_action(app,OPEN)
            yield lambda: bool(seen)
            if name=="broken":
                yield lambda: not app.active
                case.assertIsNone(dialog(app,"聊天存档 · 只读"))
            else:
                yield lambda: dialog(app,"聊天存档 · 只读") is not None
                viewer=dialog(app,"聊天存档 · 只读")
                nodes=list(stock.widgets(viewer))
                content=stock.displayed(viewer)
                for _, text in A_ROWS:
                    case.assertIn(text,content)
                for text in (B1,EDIT,FILE,MEMORY,DRAFT,a,b):
                    case.assertNotIn(text,content)
                case.assertIn(TITLE,content)
                readers=[w for w in nodes if w.winfo_class()=="Text"]
                case.assertTrue(readers and all(w.cget("state")=="disabled" for w in readers))
                case.assertEqual([str(w.cget("text")) for w in nodes if w.winfo_class()=="TButton"],["关闭"])
                stock.click(viewer,"关闭")
            case.assertEqual(app.chat_id,b)
            case.assertEqual(app.history.get("1.0","end-1c"),old_history)
            case.assertEqual(app.compose.get("1.0","end-1c"),EDIT)
            case.assertEqual(live_state(db),old_snap)
        else:
            yield from case.active(app,a)
            menu_action(app,EXPORT)
            yield lambda: dialog(app,"导出当前聊天记录") is not None
            confirm=dialog(app,"导出当前聊天记录")
            description=stock.displayed(confirm)
            case.assertIn(TITLE,description)
            case.assertIn("明文",description)
            if name=="cancel-review":
                stock.click(confirm,"取消")
            else:
                seen=picker(app.root,None if name=="cancel-picker" else path,
                            while_open=(lambda:app.activate(b)) if name=="switch-in-picker" else None)
                stock.click(confirm,"另存为…")
                yield lambda: bool(seen)
                if name=="save":
                    yield lambda: not app.active
                    case.assertTrue(path.exists(),app.status.get())
                else:
                    yield lambda: not app.active
                    if name=="switch-in-picker":
                        case.assertEqual(app.chat_id,b)
            case.assertEqual(live_state(db),original)
    case.run_stock(scenario)


@unittest.skipUnless(stock.private_display(),"requires isolated Linux display and loopback")
class OrdinaryArchiveAcceptance(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.home=Path(self.enterContext(TemporaryDirectory(prefix="archive-e2e-")))
        self.enterContext(patch.dict(os.environ,HOME=str(self.home)))
        self.db=self.home/".local/share/dottttt/assistant.sqlite"
        self.db.parent.mkdir(mode=0o700,parents=True)
        self.out=self.home/"chosen"; self.out.mkdir(mode=0o700)
        self.peer=self.enterContext(stock.peer())
        with closing(AssistantStore(self.db)) as st:
            self.a,self.b=(st.new_thread(TITLE)["id"] for _ in range(2))
            for role,text in A_ROWS[:2]:
                st.append(self.a,role,text)
            st.append(self.b,"user",B1)
            st.save_memory(MEMORY)
            st.draft(DRAFT)
            self.op,scope=str(uuid4()),b"X"*32
            st.begin_native_model_turn(self.a,self.op,N1,origin_binding=scope)
            turn=st.claim_native_model_turn(self.a,self.op,origin_binding=scope)
            st.complete_native_model_turn(self.a,self.op,turn["attempt_id"],N2,origin_binding=scope)
        with closing(Workbench(self.db)) as wb:
            rid=uuid4().hex
            _,created=wb.new_chat_batch(self.b,{"request_id":rid,"instruction":"合成附件", "expected":1,
                 "files":[{"filename":"private-fixture.txt","sha256":sha256(FILE.encode()).hexdigest()}]})
            self.batch=created["batch_id"]
            wb.upload(self.batch,{"event_id":rid+":0","filename":"private-fixture.txt","data":b64encode(FILE.encode()).decode()})
            end=monotonic()+6
            while wb.status(self.batch)["state"]!="complete":
                if monotonic()>end: self.fail("synthetic attachment did not finish")
                sleep(.025)
        settings=LocalModelPreferences(self.db.parent)
        setting=preview_model_setting(enabled=True,name=ALI,port=str(self.peer.server_port),assistant_port=8765)
        settings.save(setting,checked=settings.load(),confirmed=True)
        self.launch("warm","never.json")
        self.original=live_state(self.db)

    def launch(self,name,leaf):
        product=Path(stock.unix_launcher.__file__).resolve().parent
        job=("import pathlib,sys; sys.path[:0]=sys.argv[1:3]; "
             "import ordinary_history_archive,ordinary_history_snapshot,unix_launcher,unix_frozen_entry,server; "
             "assert all(pathlib.Path(m.__file__).resolve().parent==pathlib.Path(sys.argv[1]) "
             "for m in (ordinary_history_archive,ordinary_history_snapshot,unix_launcher,unix_frozen_entry,server)); "
             "from evidence.desktop.test_ordinary_history_archive_e2e import phase; phase(*sys.argv[3:])")
        cmd=[sys.executable,"-IBS","-c",job,str(product),str(ROOT),name,self.a,self.b,leaf]
        proc=subprocess.run(cmd,cwd=self.home,capture_output=True,text=True,timeout=18)
        self.assertEqual(proc.returncode,0,proc.stdout+"\n"+proc.stderr)
        self.assertIn("Local Desktop: ready (x11",proc.stdout)
        if name!="warm":
            self.assertEqual(live_state(self.db),self.original)
        self.assertEqual(self.peer.accepted,[])
        self.assertEqual(self.peer.requests,[])

    def test_save_selected_one_shot_content_and_reopen_from_other_chat(self):
        self.launch("save","main.json")
        archive=self.out/"main.json"
        raw=archive.read_bytes()
        self.assertEqual(archive.stat().st_mode & 0o777,0o600)
        self.assertEqual(json.loads(raw),{"format":"dottttt-chat-history","version":1,"title":TITLE,
                            "messages":[{"role":r,"text":t} for r,t in A_ROWS]})
        for token in (self.op,self.batch,self.a,self.b,ALI,FILE,B1,MEMORY,DRAFT,"private-fixture.txt"):
            self.assertNotIn(token,raw.decode())
        self.launch("reopen","main.json")
        self.assertEqual(archive.read_bytes(),raw)
        with closing(AssistantStore(self.db)) as store:
            receipt=store.turn_status(self.a,self.op)
            self.assertEqual((receipt["origin"],receipt["state"],receipt["retryable"],receipt["attempts"]),
                             ("native_once","complete",False,1))
        self.assertEqual(live_state(self.db),self.original)

    def test_attachment_linked_chat_never_archived_as_complete_history(self):
        self.launch("attachment-chat","never.json")
        self.assertEqual(list(self.out.iterdir()),[])

    def test_cancel_product_review_and_system_chooser(self):
        for case in ("cancel-review","cancel-picker"):
            self.launch(case,"never.json")
        self.assertEqual(list(self.out.iterdir()),[])

    def test_existing_or_symlink_destination_never_overwritten(self):
        occupy=self.out/"occupied.json"; occupy.write_text("keep unrelated synthetic data")
        before=(occupy.read_bytes(),occupy.stat().st_ino)
        link=self.out/"link.json"; link.symlink_to(occupy)
        for leaf in (occupy.name,link.name):
            self.launch("refuse",leaf)
            self.assertEqual((occupy.read_bytes(),occupy.stat().st_ino),before)
            self.assertTrue(link.is_symlink())
            self.assertEqual({p.name for p in self.out.iterdir()},{occupy.name,link.name})

    def test_switch_at_save_picker_discards_selected_snapshot(self):
        self.launch("switch-in-picker","blocked.json")
        self.assertEqual(list(self.out.iterdir()),[])

    def test_open_disallows_symlink_to_an_otherwise_valid_archive(self):
        self.launch("save","main.json")
        (self.out/"link.json").symlink_to(self.out/"main.json")
        self.launch("broken","link.json")
        self.assertTrue((self.out/"link.json").is_symlink())

    def test_invalid_file_does_not_change_chat_or_display_partial_records(self):
        bad=self.out/"broken.json"
        bad.write_text('{"format":"not-a-conversation","messages":[]}')
        self.launch("broken",bad.name)
        self.assertEqual(bad.read_text(),'{"format":"not-a-conversation","messages":[]}')
