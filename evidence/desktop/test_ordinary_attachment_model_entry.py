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
        for count in range(1, 9):
            rows = tuple(("同名.TXT", f"{i:064x}") for i in range(count))
            self.assertEqual(preview(files=rows).files, rows)
        for bad in ({"files":()}, {"files":files * 3}, {"files":list(files)},
                    {"files":(("x.pdf","a"*64),)}, {"files":(("a/x.txt","a"*64),)},
                    {"files":(("x.txt","a"*63),)}, {"question":"问"*1366}, {"files":(("bad\n.txt","a"*64),)+files[1:]},
                    {"port":True}, {"model":"x\ny"}, {"question":" "},{"grammar":1}):
            with self.subTest(bad=bad):
                self.assertIsNone(preview(**bad))


class Backend:
    def __init__(self, preview):
        self.preview, self.setup = preview, False
        self.checked, self.eligible = [], "eligible"
        self.past, self.asked, self.tries, self.sent = None, [], 0, 0
        self.release, self.started = Event(), Event()

    def source_eligibility(self, thread, task, revision):
        self.checked.append((thread,task,revision))
        return self.eligible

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
    def test_single_file_compact_large_text(self):
        self.exercise_batch(1)

    def test_eight_files_compact_large_text(self):
        self.exercise_batch(8)

    def test_user_selects_real_chat_batch_previews_cancels_sends_once_and_no_stale_return(self):
        self.exercise_batch(3)

    def exercise_batch(self, count):
        self.addCleanup(gc.collect)
        fixture = native.OrdinaryMemoryNative()
        with TemporaryDirectory(prefix="dot-model-card-") as temp:
            base = Path(temp)
            paths=[]
            files=[]
            for i in range(count):
                d=base/str(i); d.mkdir()
                path=d/("同名.txt" if i % 2 == 0 else f"同名记录{i}.txt")
                raw=f"合成一行 {i}".encode()
                path.write_bytes(raw)
                paths.append(str(path)); files.append((path.name, sha256(raw).hexdigest()))
            q=f"请根据这 {count} 份合成原件核对记录。"
            backend=Backend(AttachmentModelPreview(q,tuple(files),"synthetic",18322,True))
            step=0
            opened=[]
            entry=task=tid=None

            def drive(app):
                nonlocal step,entry,task,tid
                if not app.snapshot or app.active:
                    return False
                if step==0:
                    if count != 3:
                        app.root.tk.call("font", "configure", "TkTextFont", "-size", 20)
                        app.root.tk.call("font", "configure", "TkDefaultFont", "-size", 16)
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
                    self.assertEqual(app.attachment_list.size(),count)
                    app.compose.insert("1.0",q)
                    app.send_button.invoke()
                elif step==3:
                    task,state=app.attachment_links.get(tid,(None,None))
                    if state!="complete" or app.attachment_history_phase!="ready":
                        return False
                    app.toggle_attachment_history()
                    backend.setup=True
                    backend.eligible="unsupported"
                elif step==4:
                    entry.refresh()
                    if not entry.hint.winfo_viewable():
                        return False
                    self.assertIn("1–8 份",entry.hint.cget("text"))
                    self.assertIn("16 KiB",entry.hint.cget("text"))
                    for _ in range(4):
                        entry.refresh()
                    self.assertEqual(backend.checked.count((tid,task,app.attachment_card_revision)),1)
                    self.assertFalse(entry.button.winfo_viewable())
                    entry.button.invoke()
                    self.assertEqual((backend.asked,opened,backend.sent),([],[],0))
                    backend.eligible="unavailable"; app.reset_attachment_card()
                    entry.refresh()
                    app.root.update_idletasks()
                    self.assertTrue(entry.button.winfo_viewable())
                    self.assertIn("重新检查附件条件",entry.button.cget("text"))
                    self.assertFalse(entry.hint.winfo_viewable())
                    backend.eligible="eligible"
                    entry.button.invoke()
                    self.assertEqual((backend.asked,opened,backend.sent),([],[],0))
                elif step==5:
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
                    self.assertIn(f"将发送 {count} 份",text)
                    self.assertIn(f"共 {count} 份",text)
                    for pos,(name,h) in enumerate(files,1):
                        self.assertIn(f"{pos}. {name}\nSHA-256  {h}",text)
                    if count != 3:
                        entry.dialog.geometry("600x400")
                        entry.dialog.update_idletasks()
                        self.assertEqual((entry.dialog.winfo_width(),entry.dialog.winfo_height()),(600,400))
                        self.assertLess(entry.reader.yview()[1],1.0)
                        for pos,(name,h) in enumerate(files,1):
                            index=entry.reader.search(f"{pos}. {name}","1.0")
                            entry.reader.see(index)
                            self.assertIsNotNone(entry.reader.dlineinfo(index))
                            endhash=entry.reader.search(h,"1.0") + " +63c"
                            entry.reader.see(endhash)
                            self.assertIsNotNone(entry.reader.dlineinfo(endhash))
                        entry.reader.see("end-1c")
                        self.assertGreater(entry.reader.yview()[0],0.0)
                        for button in entry.allow_button.master.winfo_children():
                            self.assertTrue(button.winfo_viewable())
                            left=button.winfo_rootx()-entry.dialog.winfo_rootx()
                            top=button.winfo_rooty()-entry.dialog.winfo_rooty()
                            self.assertGreaterEqual(left,0)
                            self.assertGreaterEqual(top,entry.reader.winfo_rooty()-entry.dialog.winfo_rooty()+
                                                     entry.reader.winfo_height())
                            self.assertLessEqual(left+button.winfo_width(),600)
                            self.assertLessEqual(top+button.winfo_height(),400)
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
                elif step==6:
                    if not entry.allow_button.winfo_viewable():return False
                    entry.allow_button.invoke()
                    entry.approve()
                    self.assertEqual(backend.tries,1)
                elif step==7:
                    if not backend.started.is_set():return False
                    self.assertEqual(backend.sent,1)
                    # Switch the largest batch away to a second real chat
                    # before releasing the synthetic response.
                    if count == 8:
                        with patch("tkinter.simpledialog.askstring",new=lambda *a,**kw: "另一个合成会话"):
                            app.new_button.invoke()
                        step=71
                        return False
                    app.toggle_attachment_history()
                    self.assertFalse(backend.last.live)
                    self.assertIsNone(entry.dialog)
                    backend.release.set()
                    backend.past="received"
                    app.toggle_attachment_history()
                elif step==71:
                    if not app.chat_id or app.chat_id == tid:
                        return False
                    self.assertFalse(backend.last.live)
                    self.assertIsNone(entry.dialog)
                    self.assertIsNone(entry.reader)
                    self.assertNotIn("仅针对合成",app.attachment_card.get("1.0","end-1c"))
                    backend.release.set()
                    backend.past="received"
                    app.activate(tid)
                    step=72
                    return False
                elif step==72:
                    if app.chat_id != tid or (task,"complete") not in app.attachment_history_rows:
                        return False
                    if not app.attachment_history_open:
                        app.attachment_history_button.invoke()
                    step=8
                    return False
                elif step==8:
                    entry.refresh()
                    if not entry.button.winfo_viewable():return False
                    entry.button.invoke()
                    self.assertIn("不保存或恢复",entry.reader.get("1.0","end-1c"))
                    self.assertNotIn("仅针对合成",entry.reader.get("1.0","end-1c"))
                    entry.dismiss()
                    # A fresh fixture approval (same UI flow) exercises visible projected completion.
                    backend.past=None; backend.started.clear()
                    entry.button.invoke()
                elif step==9:
                    if not entry.allow_button.winfo_viewable():return False
                    entry.allow_button.invoke()
                elif step==10:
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
                def no_second_backend(*_args, **_kwargs):
                    raise ValueError("isolated fixture")
                with patch("attachment_model_workbench.NativeProductControls", new=no_second_backend):
                    fixture.run_app(base/"desktop.sqlite",drive)
            finally:
                backend.release.set()
