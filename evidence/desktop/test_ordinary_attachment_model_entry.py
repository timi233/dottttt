"""Drive the real stock chat, staged files, SQLite and Tk; inference is intentionally synthetic."""
from contextlib import closing
import gc
import sqlite3
from hashlib import sha256
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from attachment_model_workbench import ReviewResult
import unittest
from unittest.mock import patch

from ordinary_attachment_model_entry import AttachmentModelPreview, _preview, _result, install_product_attachment_entry
from evidence.desktop import test_ordinary_memory_native as native
from evidence.office.docx_fixture import document
from test_xlsx_intake import packed, parts, sheet


class ProjectionBoundary(unittest.TestCase):
    def test_fixed_states_and_invalid_projection_never_render_transport_prose(self):
        for kind in ("timeout","unavailable","incomplete","revoked","already_attempted","unsupported_source",
                     "invalid_response","withheld","connection_unavailable","candidate_insufficient","candidate_answer",
                     "conflict","candidate_conflict","new_state",None):
            with self.subTest(kind=kind):
                self.assertNotIn("raw-secret", _result(ReviewResult(kind, "raw-secret")))
        self.assertIn("未向模型发送", _result(ReviewResult("unsupported_source")))
        self.assertIn("未自动切换模式", _result(ReviewResult("unsupported_profile")))
        self.assertIn("不代表原件中一定没有", _result(ReviewResult("candidate_insufficient")))
        for kind in ("source_excerpts","literal_field_agreement"):
            with self.subTest(kind=kind):
                self.assertIn("引用 1", _result(ReviewResult(kind, "引用 1")))
                for untrusted in ({"kind":kind,"owner_text":"raw-secret"},
                                  SimpleNamespace(kind=kind,owner_text="raw-secret")):
                    self.assertNotIn("raw-secret", _result(untrusted))

    def test_result_scope_is_complete_approved_metadata_only_and_never_on_refusal(self):
        # Test the exact formatter, not semantic trust. Same file name in every
        # slot still maps independently by consent order and complete digest.
        files = tuple(("same-" + "A" * 88 + ".txt", f"{n:064x}") for n in range(8))
        preview = AttachmentModelPreview("原任务问题：\n编号是什么？", files, "fixture", 18222)
        marker = "本次核对范围（按获批原件顺序）"
        expected = "\n".join(f"附件 {i}：{name}\nSHA-256  {digest}"
                              for i, (name, digest) in enumerate(files, 1))
        for kind in ("source_excerpts", "literal_field_agreement"):
            result = _result(ReviewResult(kind, "引用 1"), preview=preview)
            self.assertIn(marker, result)
            self.assertIn("本次问题（原文）\n" + preview.question, result)
            self.assertIn(expected, result)
            self.assertEqual(result.count("SHA-256"), 8)
            self.assertIn("未引用的原件不代表没有相关证据", result)
        for untrusted in (ReviewResult("withheld", "fake"), ReviewResult("timeout", "fake"),
                          ReviewResult("candidate_insufficient", "fake"),
                          ReviewResult("source_excerpts", "bad\0"),
                          {"kind": "source_excerpts", "owner_text": "fake"}):
            result = _result(untrusted, preview=preview)
            self.assertNotIn(marker, result)
            self.assertNotIn(preview.question, result)
            self.assertNotIn(files[0][0], result)
        invalid = AttachmentModelPreview(preview.question, files + files[:1], "fixture", 18222)
        result = _result(ReviewResult("source_excerpts", "fake"), preview=invalid)
        self.assertNotIn(marker, result)
        self.assertNotIn("fake", result)

    def test_invalid_or_partial_manifest_not_presented_for_consent(self):
        files = tuple(("同名.txt", str(i)*64) for i in range(3))
        def preview(**override):
            return _preview(AttachmentModelPreview(**(dict(question="问题?", files=files, model="example",port=8000) | override)))
        for count in range(1, 9):
            rows = tuple(("同名.TXT", f"{i:064x}") for i in range(count))
            self.assertEqual(preview(files=rows).files, rows)
        for bad in ({"files":()}, {"files":files * 3}, {"files":list(files)},
                    {"files":(("x.pdf","a"*64),)}, {"files":((".docx","a"*64),)},
                    {"files":(("ok.txt","b"*64),("x.xlsx.bak","c"*64))}, {"files":(("x.xlsm","a"*64),)},
                    {"files":(("x\u2066.docx","a"*64),)}, {"files":(("a/x.txt","a"*64),)},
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
        self.rejection = None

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
        if host.rejection:
            # A prepared request was refused BEFORE any send; untrusted
            # owner_text for a refusal must never reach the display.
            return ReviewResult(host.rejection, "raw-secret")
        host.sent += 1
        host.started.set()
        if not host.release.wait(4):
            raise RuntimeError("raw exception must not enter UI")
        return ReviewResult("source_excerpts", "仅针对合成原件的片段（1，第 1 行）")


@unittest.skipUnless(sys.platform=="linux" and os.environ.get("DISPLAY"), "private Linux X11 required")
class ActualDesktopEntry(unittest.TestCase):
    def test_single_file_compact_large_text(self):
        self.exercise_batch(1)

    def test_eight_files_compact_large_text(self):
        self.exercise_batch(8)

    def test_user_selects_real_chat_batch_previews_cancels_sends_once_and_no_stale_return(self):
        self.exercise_batch(3)

    def test_same_named_word_excel_text_consent_on_narrow_desktop(self):
        self.exercise_batch(4, mixed=True)

    def test_unsupported_or_over_budget_selection_keeps_existing_task_readable(self):
        # Real metadata owner and ordinary launcher, no model configured. A
        # completed CSV task or an oversized TXT must not open model setup.
        for name, body in (("over.txt", b"X" * 8193), ("report.csv", b"state,number\nA,2\n")):
            with self.subTest(name=name), TemporaryDirectory(prefix="dot-ui-refused-") as temp:
                self.addCleanup(gc.collect)
                base = Path(temp)
                db, source = base / "desktop.sqlite", base / name
                source.write_bytes(body)
                step = 0
                def drive(app):
                    nonlocal step
                    if not app.snapshot or app.active:
                        return False
                    entry = app._product_attachment_entry
                    if step == 0:
                        with patch("tkinter.simpledialog.askstring", return_value="附件范围"):
                            app.new_button.invoke()
                    elif step == 1:
                        if not app.chat_id:
                            return False
                        with patch("tkinter.filedialog.askopenfilenames", return_value=(str(source),)):
                            app.attach_button.invoke()
                    elif step == 2:
                        self.assertEqual(app.attachment_list.size(), 1)
                        app.compose.insert("1.0", "请核对这份记录。")
                        app.send_button.invoke()
                    elif step == 3:
                        if not app.attachment_history_rows or app.attachment_history_rows[0][1] != "complete":
                            return False
                        if not app.attachment_history_open:
                            app.attachment_history_button.invoke()
                    else:
                        if not entry.hint.winfo_viewable():
                            return False
                        text = entry.hint.cget("text")
                        for expected in ("8 KiB", "DOCX", "XLSX", "256 KiB", "1 MiB", "查看原任务"):
                            self.assertIn(expected, text)
                        self.assertFalse(entry.button.winfo_viewable())
                        entry.button.invoke()
                        self.assertIsNone(entry.dialog)
                        self.assertFalse(app.attachment_read.instate(["disabled"]))
                        return True
                    step += 1
                    return False
                native.OrdinaryMemoryNative().run_app(db, drive)
                with closing(sqlite3.connect(db)) as stored:
                    self.assertIsNone(stored.execute("SELECT 1 FROM sqlite_schema WHERE "
                        "name='native_attachment_model_attempt_v1'").fetchone())

    def exercise_batch(self, count, mixed=False):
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
                if mixed:
                    mixed_rows = (("同名.DOCX", document("第一版合成内容")),
                                  ("备注.TXT", b"synthetic input"),
                                  ("附表.xlsx", packed(parts(sheet('<row r="8"><c r="F8"><v>135</v></c></row>')))),
                                  ("同名.DOCX", document("第二版合成内容")))
                    name, raw = mixed_rows[i]
                    path = d / name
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
                    self.assertIn(f"本次核对 {count} 份",text)
                    self.assertNotIn("份原件及下面的问题",text)
                    if mixed:
                        self.assertIn("TXT 1 份、DOCX 2 份、XLSX 1 份",text)
                        for clause in ("同意后，先在本机读取原件", "简单正文段落", "可见单元格里的原始值",
                                       "隐藏内容、公式", "整批不发送", "16 KiB、256 处",
                                       "工作表与单元格", "不发送 Word 或 Excel 原文件"):
                            self.assertIn(clause,text)
                        self.assertNotIn("第一版合成内容",text)
                    else:
                        self.assertIn(f"TXT {count} 份",text)
                        self.assertNotIn("单元格里的原始值",text)
                    self.assertIn(f"共 {count} 份",text)
                    for pos,(name,h) in enumerate(files,1):
                        self.assertIn(f"{pos}. {name}\nSHA-256  {h}",text)
                    if count != 3:
                        w, h = (320, 310) if mixed else (600, 400)
                        entry.dialog.geometry(f"{w}x{h}")
                        entry.dialog.update_idletasks()
                        self.assertEqual((entry.dialog.winfo_width(),entry.dialog.winfo_height()),(w,h))
                        self.assertLess(entry.reader.yview()[1],1.0)
                        for pos,(name,digest) in enumerate(files,1):
                            index=entry.reader.search(f"{pos}. {name}","1.0")
                            entry.reader.see(index)
                            self.assertIsNotNone(entry.reader.dlineinfo(index))
                            endhash=entry.reader.search(digest,"1.0") + " +63c"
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
                            self.assertLessEqual(left+button.winfo_width(),w)
                            self.assertLessEqual(top+button.winfo_height(),h)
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
                    if mixed:
                        backend.rejection = "unsupported_source"
                elif step==6:
                    if not entry.allow_button.winfo_viewable():return False
                    entry.allow_button.invoke()
                    entry.approve()
                    self.assertEqual(backend.tries,1)
                elif step==7:
                    if mixed and backend.rejection:
                        text=entry.reader.get("1.0","end-1c")
                        if "未向模型发送" not in text:
                            return False
                        self.assertNotIn("raw-secret",text)
                        self.assertFalse(entry.allow_button.winfo_manager())
                        self.assertEqual(backend.sent,0)
                        if backend.rejection == "unsupported_source":
                            self.assertIn("可查看原任务",text)
                            backend.rejection = "unsupported_profile"
                        else:
                            self.assertIn("未自动切换模式",text)
                            backend.rejection = None
                        entry.dismiss()
                        entry.button.invoke()
                        entry.dialog.update_idletasks()
                        entry.allow_button.invoke()
                        return False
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
                    self.assertEqual((backend.tries,backend.sent),(4 if mixed else 2,2))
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
