"""Drive the real stock chat, staged files, SQLite and Tk; inference is intentionally synthetic."""
import gc
from hashlib import sha256
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ordinary_attachment_model_entry import AttachmentModelPreview, _preview, _result, install_product_attachment_entry
from evidence.desktop import test_ordinary_memory_native as native


class ProjectionBoundary(unittest.TestCase):
    def test_fixed_states_and_invalid_projection_never_render_transport_prose(self):
        for kind in ("timeout","unavailable","incomplete","revoked","already_attempted","new_state",None):
            with self.subTest(kind=kind):
                self.assertNotIn("raw-secret", _result({"kind":kind,"owner_text":"raw-secret","raw":"raw-secret"}))
        for kind in ("candidate_answer","insufficient","conflict","candidate_conflict","candidate_insufficient"):
            with self.subTest(kind=kind):
                self.assertIn("引用 1", _result(SimpleNamespace(kind=kind, owner_text="引用 1")))
                self.assertNotIn("raw-secret", _result({"kind":kind,"raw":"raw-secret"}))

    def test_invalid_or_partial_manifest_not_presented_for_consent(self):
        files = tuple(("同名.txt", str(i)*64) for i in range(3))
        def preview(**override):
            return _preview(AttachmentModelPreview(**(dict(question="问题?", files=files, model="example",port=8000) | override)))
        self.assertEqual(preview().files,files)
        for bad in ({"files":files[:2]}, {"files":(("bad\n.txt","a"*64),)+files[1:]},
                    {"port":True}, {"model":"x\ny"}, {"question":" "},{"grammar":1}):
            with self.subTest(bad=bad):
                self.assertIsNone(preview(**bad))


class Backend:
    def __init__(self, preview):
        self.preview, self.setup = preview, False
        self.past, self.asked, self.tries, self.sent = None, [], 0, 0
        self.release, self.started = Event(), Event()

    def setup_needed(self):
        return self.setup

    def open(self, thread, task, revision):
        self.asked.append((thread,task,revision))
        self.last = Lease(self)
        return self.last


class Lease:
    def __init__(self, host):
        self.host, self.preview, self.live = host, host.preview, True
        self.prior_status = host.past
    def current(self):
        return self.live
    def close(self):
        self.live = False
    def approve(self):
        assert self.live and self.prior_status is None
        self.host.tries += 1
        return True
    def run_once(self):
        host = self.host
        host.sent += 1
        host.started.set()
        if not host.release.wait(4):
            raise RuntimeError("raw exception must not enter UI")
        return SimpleNamespace(kind="candidate_answer", owner_text="仅针对合成原件的候选（1，第 1 行）")


@unittest.skipUnless(sys.platform=="linux" and os.environ.get("DISPLAY"), "private Linux X11 required")
class ActualDesktopEntry(unittest.TestCase):
    def test_user_selects_real_chat_batch_previews_cancels_sends_once_and_no_stale_return(self):
        self.addCleanup(gc.collect)
        fixture = native.OrdinaryMemoryNative()
        with TemporaryDirectory(prefix="dot-model-card-") as temp:
            base = Path(temp)
            paths=[]
            files=[]
            for i in range(3):
                d=base/str(i); d.mkdir()
                path=d/"同名.txt"
                raw=f"合成一行 {i}".encode()
                path.write_bytes(raw)
                paths.append(str(path)); files.append((path.name, sha256(raw).hexdigest()))
            q="请根据这三份原件核对记录。"
            backend=Backend(AttachmentModelPreview(q,tuple(files),"synthetic",18322,True))
            step=0
            opened=[]
            entry=task=tid=None

            def drive(app):
                nonlocal step,entry,task,tid
                if not app.snapshot or app.active:
                    return False
                if step==0:
                    self.assertIsNone(install_product_attachment_entry(app,None))
                    self.assertEqual(backend.asked,[])
                    entry=install_product_attachment_entry(app,backend,open_settings=lambda:opened.append(True))
                    self.assertIsNotNone(entry)
                    with patch("tkinter.simpledialog.askstring", new=lambda *a, **kw: "合成桌面入口"):
                        app.new_button.invoke()
                elif step==1:
                    tid=app.chat_id
                    with patch("tkinter.filedialog.askopenfilenames",new=lambda *a, **kw: paths):
                        app.attach_button.invoke()
                elif step==2:
                    self.assertEqual(app.attachment_list.size(),3)
                    app.compose.insert("1.0",q)
                    app.send_button.invoke()
                elif step==3:
                    task,state=app.attachment_links.get(tid,(None,None))
                    if state!="complete" or app.attachment_history_phase!="ready":
                        return False
                    app.toggle_attachment_history()
                    backend.setup=True
                elif step==4:
                    entry.refresh()
                    if not entry.button.winfo_viewable():
                        return False
                    self.assertEqual(entry.button.cget("text"),"设置本机附件模型…")
                    entry.button.invoke()
                    self.assertEqual((opened,backend.asked,backend.sent),([True],[],0))
                    backend.setup=False
                    entry.refresh()
                    entry.button.invoke()
                    self.assertEqual(backend.asked,[(tid,task,app.attachment_card_revision)])
                    self.assertEqual(backend.tries,0)
                    self.assertIsNotNone(entry.dialog)
                    text=entry.reader.get("1.0","end-1c")
                    for name,h in files:
                        self.assertIn(h,text)
                    self.assertEqual([text.index(h) for _,h in files],sorted(text.index(h) for _,h in files))
                    self.assertIn("127.0.0.1:18322",text)
                    self.assertIn(q,text)
                    fixture.click(entry.dialog,"关闭")
                    self.assertFalse(backend.last.live)
                    self.assertIsNone(entry.dialog)
                    self.assertEqual(backend.sent,0)
                    backend.past="deadline"
                    entry.button.invoke()
                    self.assertIn("上次请求超时",entry.reader.get("1.0","end-1c"))
                    self.assertFalse(entry.allow_button.winfo_manager())
                    entry.allow_button.invoke()  # hidden control is inert, too
                    self.assertEqual(backend.tries,0)
                    entry.dismiss()
                    backend.past=None
                    entry.button.invoke()
                elif step==5:
                    if not entry.allow_button.winfo_viewable():return False
                    entry.allow_button.invoke()
                    entry.approve()
                    self.assertEqual(backend.tries,1)
                elif step==6:
                    if not backend.started.is_set():return False
                    self.assertEqual(backend.sent,1)
                    # Exact production view event; old result cannot appear after leaving.
                    app.toggle_attachment_history()
                    self.assertFalse(backend.last.live)
                    self.assertIsNone(entry.dialog)
                    backend.release.set()
                    backend.past="received"
                    app.toggle_attachment_history()
                elif step==7:
                    entry.refresh()
                    if not entry.button.winfo_viewable():return False
                    entry.button.invoke()
                    self.assertIn("不保存或恢复",entry.reader.get("1.0","end-1c"))
                    self.assertNotIn("仅针对合成",entry.reader.get("1.0","end-1c"))
                    entry.dismiss()
                    # A fresh fixture approval (same UI flow) exercises visible projected completion.
                    backend.past=None; backend.started.clear()
                    entry.button.invoke()
                elif step==8:
                    if not entry.allow_button.winfo_viewable():return False
                    entry.allow_button.invoke()
                elif step==9:
                    if "仅针对合成" not in entry.reader.get("1.0","end-1c"):return False
                    self.assertEqual((backend.tries,backend.sent),(2,2))
                    app.reset_attachment_card()
                    self.assertIsNone(entry.dialog)
                    self.assertFalse(backend.last.live)
                    self.assertNotIn("仅针对合成",app.attachment_card.get("1.0","end-1c"))
                    entry.close()
                    self.assertIsNone(app._product_attachment_entry)
                    return True
                step+=1
                return False
            try:
                # This component test injects its explicitly fake owner.
                # Do not double-mount the actual launcher product adapter;
                # the separate ordinary integration verifies that real path.
                with patch("attachment_model_workbench.NativeProductControls", side_effect=ValueError("isolated fixture")):
                    fixture.run_app(base/"desktop.sqlite",drive)
            finally:
                backend.release.set()
