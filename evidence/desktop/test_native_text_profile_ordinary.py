"""Remembering one native text target is not permission to send to it.

The test process owns a real loopback HTTP observer and a synthetic HOME.
Each named step below launches the ordinary no-argument app in a NEW Python
process; no Tcl interpreter, Python cache or owner object survives a restart.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

from desktop_local_model_settings import LocalModelPreferences, preview_model_setting
from evidence.desktop import test_ordinary_text_one_shot_unix as stock

ROOT = Path(__file__).resolve().parents[2]
OLD_PROFILE = "fixture-attachment-only"
SECOND = "请介绍一只纸船。"
ALT = "fixture-other-writer"
BAD = b'{"broken":'


def profile_path(db):
    key = sha256(os.fsencode(db.name)).hexdigest()
    return db.parent / "native-text-endpoint" / f"selection-v1-{key}.json"


def enabled(window, prefix):
    return any(w.winfo_class()=="TButton" and w.winfo_ismapped()
               and str(w.cget("text")).startswith(prefix) and not w.instate(["disabled"])
               for w in stock.widgets(window))


def phase(name, thread, model_port):
    # Never open any real account workspace if invoked outside this harness.
    home = Path.home().resolve()
    if (not stock.private_display() or home.parent != Path("/tmp")
            or not home.name.startswith("dot-ordinary-one-shot-")
            or not re.fullmatch("[0-9a-f]{32}",thread)
            or not 0 < model_port < 65536 or model_port==8765):
        raise RuntimeError("isolated synthetic setup required")
    db = home / ".local/share/dottttt/assistant.sqlite"
    probe = stock.OrdinaryOneShot()
    probe.db = db
    target = profile_path(db)

    def update_elsewhere():
        from desktop_local_model_settings import NativeTextEndpointProfile
        other=NativeTextEndpointProfile(db.parent,assistant_port=8765,alive=lambda:True,workspace_db=db)
        other.save(ALT,model_port,checked=other.load(),confirmed=True)

    def scenario(app):
        yield lambda: app.snapshot and not app.active
        probe.assertFalse(app.snapshot["model_enabled"])
        yield from probe.active(app,thread)
        if name=="blank-manager":
            probe.assertEqual(app.compose.get("1.0","end-1c"),"")
            entry=app._native_text_entry
            yield lambda: str(entry.button.cget("text"))=="本机模型目标…" and not entry.button.instate(["disabled"])
            entry.button.invoke()
            yield lambda: entry.dialog and entry.dialog.winfo_viewable()
            probe.assertEqual((entry.model_var.get(),entry.port_var.get()),("",""))
            probe.assertFalse(enabled(entry.dialog,"核对本条发送"))
            probe.assertFalse(enabled(entry.dialog,"仅发送这一条"))
            entry.model_var.set(stock.MODEL);entry.port_var.set(str(model_port))
            yield lambda: True
            stock.click(entry.dialog,"记住此目标")
            yield lambda: target.exists() and json.loads(target.read_bytes()).get("model")==stock.MODEL
            stock.click(entry.dialog,"关闭")
            return
        if name=="ordinary-send":
            probe.typed(app,stock.OFFLINE)
            app.send_button.invoke()
            yield lambda: stock.OFFLINE in app.history.get("1.0","end-1c") and not app.active
            return
        q = SECOND if name=="send-second" else stock.QUESTION
        probe.typed(app,q)
        yield lambda: True
        entry=app._native_text_entry
        entry.button.invoke()
        yield lambda: entry.dialog and entry.dialog.winfo_viewable()
        model,port=entry.model_var,entry.port_var
        if name in ("initial","remember","malformed","manual-only","send-manual"):
            probe.assertEqual((model.get(),port.get()),("",""))
        elif name=="external-result":
            probe.assertEqual((model.get(),port.get()),(ALT,str(model_port)))
        else:
            probe.assertEqual((model.get(),port.get()),(stock.MODEL,str(model_port)))
        if name=="malformed":
            model.set(stock.MODEL); port.set(str(model_port))
            yield lambda: True
            for action in ("记住此目标","清除已记目标"):
                if enabled(entry.dialog,action):
                    stock.click(entry.dialog,action)
                    yield lambda: True
                probe.assertEqual(target.read_bytes(),BAD)
            stock.click(entry.dialog,"取消")
            return
        if name=="external-result":
            stock.click(entry.dialog,"取消")
            return
        if name=="initial":
            stock.click(entry.dialog,"取消")
            return
        if name in ("remember","manual-only","send-manual"):
            model.set(stock.MODEL); port.set(str(model_port))
            yield lambda: True
            if name=="remember":
                stock.click(entry.dialog,"记住此目标")
                yield lambda: target.exists() and json.loads(target.read_bytes()).get("model")==stock.MODEL
                probe.assertEqual(json.loads(target.read_bytes()),{"version":1,"model":stock.MODEL,"port":model_port})
                stock.click(entry.dialog,"取消")
                return
        if name in ("stale-save","stale-clear"):
            # Legitimate second writer changes the exact observed selection.
            update_elsewhere()
            newer=target.read_bytes()
            probe.assertEqual(json.loads(newer)["model"],ALT)
            if name=="stale-save":
                model.set("another-edited-model")
            yield lambda: True
            act="记住此目标" if name=="stale-save" else "清除已记目标"
            if enabled(entry.dialog,act):
                stock.click(entry.dialog,act)
                yield lambda: True
            probe.assertEqual(target.read_bytes(),newer)
            stock.click(entry.dialog,"取消")
            return
        if name=="clear":
            stock.click(entry.dialog,"清除已记目标")
            yield lambda: target.exists() and json.loads(target.read_bytes())=={"version":1}
            stock.click(entry.dialog,"取消")
            return
        stock.click(entry.dialog,"核对本条发送")
        yield lambda: entry.dialog is not None and enabled(entry.dialog,"仅发送这一条")
        text=stock.displayed(entry.dialog)
        for shown in (q,stock.MODEL,f"127.0.0.1:{model_port}","不发送聊天历史、记忆或附件"):
            probe.assertIn(shown,text)
        if name=="stale-confirm":
            update_elsewhere()
            stock.click(entry.dialog,"仅发送这一条")
            yield lambda: entry.dialog is None
            probe.assertIn("未发送",app.status.get())
            probe.assertEqual(app.compose.get("1.0","end-1c"),q)
            return
        if name in ("cancel-preview","manual-only"):
            stock.click(entry.dialog,"取消")
            probe.assertEqual(app.compose.get("1.0","end-1c"),q)
        else:
            probe.assertIn(name,("send-first","send-second","send-manual"))
            count=sum(row[2]==stock.ANSWER for row in probe.rows())
            stock.click(entry.dialog,"仅发送这一条")
            yield lambda: sum(row[2]==stock.ANSWER for row in probe.rows())==count+1
            yield lambda: stock.ANSWER in app.history.get("1.0","end-1c") and not app.active
    probe.run_stock(scenario)


@unittest.skipUnless(stock.private_display(),"requires private X11 and loopback-only namespace")
class EndpointProfileAcceptance(unittest.TestCase):
    setUp_base = stock.OrdinaryOneShot.setUp
    rows = stock.OrdinaryOneShot.rows

    def setUp(self):
        self.setUp_base()
        # A real independent attachment/startup setting is a backing-store
        # sentinel. Native-prefill actions must never use, change or clear it.
        self.legacy=LocalModelPreferences(self.db.parent)
        p=preview_model_setting(enabled=True,name=OLD_PROFILE,port=str(self.peer.server_port),
                                assistant_port=8765,attachment_review_mode="json")
        self.legacy.save(p,checked=self.legacy.load(),confirmed=True)
        self.legacy_file=self.db.parent/"model-preferences"/"startup-v1.json"
        self.legacy_bytes=self.legacy_file.read_bytes()
        self.profile=profile_path(self.db)

    def launch(self, name, *, calls, user_rows):
        # -I -S prevents user site hooks. The first path is the particular
        # product being exercised; the evidence package lives in the checkout.
        bootstrap=("import sys;sys.path[:0]=sys.argv[1:3];"
                   "import pathlib,desktop_local_model_settings as settings,ordinary_native_text_owner as owner,"
                   "ordinary_native_text_entry as entry,unix_launcher as launcher,unix_frozen_entry as app,server;"
                   "assert all(pathlib.Path(m.__file__).resolve().parent==pathlib.Path(sys.argv[1]) "
                   "for m in (settings,owner,entry,launcher,app,server));"
                   "from evidence.desktop.test_native_text_profile_ordinary import phase;"
                   "phase(sys.argv[3],sys.argv[4],int(sys.argv[5]))")
        product = Path(stock.unix_launcher.__file__).resolve().parent
        args=[sys.executable,"-IBS","-c",bootstrap,str(product),str(ROOT),name,self.a,str(self.peer.server_port)]
        result=subprocess.run(args,cwd=str(self.db.parent),capture_output=True,text=True,timeout=28)
        self.assertEqual(result.returncode,0,result.stdout+"\n"+result.stderr)
        self.assertIn("Local Desktop: ready (x11",result.stdout)
        self.assertEqual((len(self.peer.accepted),len(self.peer.requests)),(calls,calls),
                         f"unexpected connection during {name}")
        self.assertEqual([x[2] for x in self.rows() if x[1]=="user"],user_rows)
        self.assertEqual(self.legacy_file.read_bytes(),self.legacy_bytes)

    def test_cancel_without_remember_never_creates_a_profile(self):
        self.launch("initial",calls=0,user_rows=[stock.OLD])
        self.launch("manual-only",calls=0,user_rows=[stock.OLD])
        self.assertFalse(self.profile.parent.exists())
        self.launch("initial",calls=0,user_rows=[stock.OLD])

    def test_unremembered_one_time_send_does_not_save_target(self):
        self.launch("send-manual",calls=1,user_rows=[stock.OLD,stock.QUESTION])
        self.assertFalse(self.profile.parent.exists())
        self.launch("initial",calls=1,user_rows=[stock.OLD,stock.QUESTION])

    def test_empty_composer_only_offers_settings_not_send(self):
        self.launch("blank-manager",calls=0,user_rows=[stock.OLD])
        self.launch("cancel-preview",calls=0,user_rows=[stock.OLD])

    def test_remember_restart_two_consents_and_clear(self):
        self.launch("remember",calls=0,user_rows=[stock.OLD])
        saved=self.profile.read_bytes()
        self.launch("ordinary-send",calls=0,user_rows=[stock.OLD,stock.OFFLINE])
        users=[stock.OLD,stock.OFFLINE]
        self.launch("cancel-preview",calls=0,user_rows=users)
        users.append(stock.QUESTION)
        self.launch("send-first",calls=1,user_rows=users)
        self.launch("cancel-preview",calls=1,user_rows=users)
        users.append(SECOND)
        self.launch("send-second",calls=2,user_rows=users)
        self.assertEqual(self.profile.read_bytes(),saved)
        self.launch("clear",calls=2,user_rows=users)
        self.launch("initial",calls=2,user_rows=users)
        self.assertEqual(json.loads(self.profile.read_bytes()),{"version":1})
        actual=[]
        for verb,path,raw in self.peer.requests:
            self.assertEqual((verb,path),("POST","/v1/chat/completions"))
            doc=json.loads(raw); self.assertEqual(doc["model"],stock.MODEL)
            self.assertEqual([m["role"] for m in doc["messages"]],["system","user"])
            actual.append(doc["messages"][1]["content"])
        self.assertEqual(actual,[stock.QUESTION,SECOND])
        self.assertEqual(sum(row[1:] == ("assistant",stock.ANSWER) for row in self.rows()),2)

    def test_bad_profile_cannot_overwrite_or_be_used_as_target(self):
        self.launch("remember",calls=0,user_rows=[stock.OLD])
        self.profile.write_bytes(BAD)
        self.launch("malformed",calls=0,user_rows=[stock.OLD])
        self.assertEqual(self.profile.read_bytes(),BAD)

    def test_stale_confirmation_cannot_contact_the_former_or_new_target(self):
        self.launch("remember",calls=0,user_rows=[stock.OLD])
        self.launch("stale-confirm",calls=0,user_rows=[stock.OLD])
        self.launch("external-result",calls=0,user_rows=[stock.OLD])

    def test_stale_save_does_not_replace_second_writers_target(self):
        self.launch("remember",calls=0,user_rows=[stock.OLD])
        self.launch("stale-save",calls=0,user_rows=[stock.OLD])
        self.launch("external-result",calls=0,user_rows=[stock.OLD])

    def test_stale_clear_does_not_remove_second_writers_target(self):
        self.launch("remember",calls=0,user_rows=[stock.OLD])
        self.launch("stale-clear",calls=0,user_rows=[stock.OLD])
        self.launch("external-result",calls=0,user_rows=[stock.OLD])
