"""Ordinary Unix first typed draft, model preference (not authority), exact new chat."""
from pathlib import Path
import os
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from evidence.desktop import test_ordinary_memory_native as native
from desktop import ClientError

TITLE = "合成首会话"
ASK = "  合成首条草稿：比较海棠和紫藤的花期。\n保留第二行和空格。  "
OTHER = "另一个会话的独立草稿"


def click_dialog(entry, text):
    def find(w):
        if w.winfo_class() == "TButton" and w.cget("text") == text:
            return w
        return next((b for c in w.winfo_children() if (b := find(c)) is not None),None)
    button = find(entry.dialog)
    if button is None:
        raise AssertionError("native button not found: "+text)
    button.invoke()


def exercise(folder, scenario):
    case = native.OrdinaryMemoryNative()
    request = AssistantAPI.request
    posts = []
    held, release = Event(), Event()
    ids = {}
    step = 0
    bad_intro = False

    def observed(api, path, data=None, *args, **kwargs):
        if data is not None:
            posts.append((path, data.copy()))
        reply = request(api,path,data,*args,**kwargs)
        if scenario=="unresolved-list" and path==BASE and data is None and bad_intro:
            raise ClientError("合成：会话列表仍未核对")
        if path==BASE+"/threads" and data and data.get("title")==TITLE and scenario=="known-id-reply":
            ids["new"]=reply["id"]
            return {**reply,"id":ids["known"]}
        if path==BASE+"/threads" and data and data.get("title")==TITLE and scenario not in ("normal","known-list","known-id-reply","unresolved-list"):
            ids["new"]=reply["id"]
            held.set()
            if not release.wait(7):
                raise AssertionError("synthetic held thread receipt was not released")
            if scenario=="bad-receipt":
                return {**reply,"title":"another response"}
        return reply

    def select(app, ident):
        rows=[r["id"] for r in app.thread_rows]
        index=rows.index(ident)
        app.threads.selection_clear(0,"end")
        app.threads.selection_set(index)
        app.threads.event_generate("<<ListboxSelect>>")
        app.root.update_idletasks()

    # The observer is a harmless empty listening socket, not a model/an API.
    # Any connection (including a probe) would invalidate the test.
    with socket.socket() as observer:
        observer.bind(("127.0.0.1",0))
        observer.listen(1)
        observer.setblocking(False)
        port=observer.getsockname()[1]

        def driver(app):
            nonlocal step,bad_intro
            if not app.snapshot or (app.active and not held.is_set()):
                return False
            case.assertFalse(app.snapshot["model_enabled"])
            entry=app._native_text_entry
            if step==0:
                case.assertEqual(app.thread_rows,[])
                case.assertIsNone(app.chat_id)
                case.assertIsNotNone(entry.preferences)
                app.compose.insert("1.0",ASK)
                if scenario=="unresolved-list":
                    bad_intro=True
                    app.refresh(explicit=True)
                if scenario in ("known-list","known-id-reply"):
                    ids["known"]=request(app.api,BASE+"/threads",{"title":
                        TITLE if scenario=="known-id-reply" else "已有合成会话"})["id"]
                    app.refresh()
            elif step==1:
                if scenario=="unresolved-list":
                    case.assertFalse(app._intro_snapshot_ok)
                    with patch("tkinter.simpledialog.askstring",return_value=TITLE):
                        app.new_button.invoke()
                    case.assertIn("尚未核对会话列表",app.status.get())
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(posts,[])
                    bad_intro=False
                    app.refresh(explicit=True)
                    step+=1
                    return False
                if scenario in ("known-list","known-id-reply"):
                    case.assertEqual([r["id"] for r in app.thread_rows],[ids["known"]])
                    case.assertIsNone(app.chat_id)
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                if scenario=="correct-target-fields":
                    entry.button.invoke()
                    app.root.update()
                    field=entry._model_edit
                    port_field,=[w for w in field.master.winfo_children()
                                if w.winfo_class()=="TEntry" and w is not field]
                    # Submit from the real keyboard focus on the save button.
                    # Unmodified next keystrokes must correct only the bad field.
                    def submit():
                        entry.dialog.focus_force()
                        entry._save_button.focus_set()
                        app.root.update()
                        entry._save_button.event_generate("<Key-space>")
                        app.root.update()
                    entry.model_var.set("incorrect alias")
                    entry.port_var.set(str(port))
                    submit()
                    case.assertIs(app.root.focus_get(),field)
                    case.assertTrue(field.selection_present())
                    case.assertIn("模型名",entry.hint.cget("text"))
                    field.event_generate("<Key-x>")
                    app.root.update()
                    case.assertEqual(entry.model_var.get(),"x")
                    case.assertEqual(entry.port_var.get(),str(port))
                    entry.port_var.set("65536")
                    submit()
                    case.assertIs(app.root.focus_get(),port_field)
                    case.assertTrue(port_field.selection_present())
                    case.assertIn("有效本机端口",entry.hint.cget("text"))
                    port_field.event_generate("<Key-4>")
                    app.root.update()
                    case.assertEqual(entry.port_var.get(),"4")
                    case.assertEqual(entry.model_var.get(),"x")
                    case.assertEqual(entry.preferences.load().status,"missing")
                    entry.dialog.event_generate("<Escape>")
                    app.root.update()
                    case.assertIsNone(entry.dialog)
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(app.thread_rows,[])
                    case.assertEqual(posts,[])
                    return True
                if scenario=="already-remembered":
                    entry.button.invoke()
                    entry.dialog.focus_force()
                    app.root.update()
                    entry.model_var.set("local-first")
                    entry.port_var.set(str(port))
                    button=entry._save_button
                    def activate():
                        entry.dialog.focus_force()
                        button.focus_set()
                        app.root.update()
                        button.event_generate("<Key-space>")
                        app.root.update()
                    profile=entry.preferences
                    with patch.object(profile,"save",wraps=profile.save) as saves:
                        activate()
                        case.assertEqual(saves.call_count,1)
                        # A second physical activation without changing the
                        # target must not rewrite this workspace preference.
                        activate()
                        case.assertEqual(saves.call_count,1)
                        case.assertTrue(button.instate(["disabled"]))
                        entry.model_var.set("local-other")
                        case.assertTrue(button.instate(["!disabled"]))
                        entry.model_var.set("local-first")
                        case.assertTrue(button.instate(["disabled"]))
                        click_dialog(entry,"关闭")
                        entry.button.invoke()
                        app.root.update()
                        case.assertTrue(entry._save_button.instate(["disabled"]))
                        case.assertTrue(entry._clear_button.instate(["!disabled"]))
                        entry.model_var.set("local-other")
                        button=entry._save_button
                        case.assertTrue(button.instate(["!disabled"]))
                        activate()
                        case.assertEqual(saves.call_count,2)
                        case.assertEqual(profile.load().selection.name,"local-other")
                        click_dialog(entry,"关闭")
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(posts,[])
                    return True
                if scenario=="edited-preference":
                    entry.button.invoke()
                    entry.model_var.set("synthetic-original")
                    entry.port_var.set(str(port))
                    click_dialog(entry,"记住此目标")
                    case.assertIn("已记住",entry.hint.cget("text"))
                    # Edit the actual native Entry; a cached saved target is not a save of this edit.
                    field=entry._model_edit
                    field.delete(0,"end")
                    field.insert(0,"synthetic-unsaved")
                    app.root.update_idletasks()
                    case.assertIn("尚未记住",entry.hint.cget("text"))
                    case.assertIn("synthetic-original",entry.pref_note.cget("text"))
                    case.assertEqual(entry.preferences.load().selection.name,"synthetic-original")
                    field.delete(0,"end")
                    field.insert(0,"synthetic-original")
                    case.assertIn("与已记目标一致",entry.hint.cget("text"))
                    entry.port_var.set("0")
                    case.assertIn("尚未记住",entry.hint.cget("text"))
                    click_dialog(entry,"记住此目标")
                    case.assertIn("有效本机端口",entry.hint.cget("text"))
                    click_dialog(entry,"关闭")
                    entry.button.invoke()
                    case.assertEqual((entry.model_var.get(),entry.port_var.get()),("synthetic-original",str(port)))
                    click_dialog(entry,"关闭")
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(app.thread_rows,[])
                    case.assertEqual(posts,[])
                    return True
                if scenario=="normal":
                    case.assertEqual(entry.button.cget("text"),"本机模型目标…")
                    case.assertTrue(entry.button.instate(["!disabled"]))
                    entry.button.invoke()
                    case.assertIsNone(entry.review)
                    entry.model_var.set("synthetic-endpoint")
                    entry.port_var.set(str(port))
                    click_dialog(entry,"记住此目标")
                    case.assertEqual(entry.preferences.load().selection.name,"synthetic-endpoint")
                    click_dialog(entry,"关闭")
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(posts,[])
                with patch("tkinter.simpledialog.askstring",return_value=TITLE):
                    app.new_button.invoke()
            elif scenario=="unresolved-list":
                if step==2:
                    case.assertTrue(app._intro_snapshot_ok)
                    with patch("tkinter.simpledialog.askstring",return_value=TITLE):
                        app.new_button.invoke()
                elif step==3:
                    case.assertIsNotNone(app.chat_id)
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                    case.assertEqual(request(app.api,thread_path(app.chat_id))["messages"],[])
                    return True
            elif scenario=="known-id-reply":
                case.assertIsNone(app.chat_id)
                case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                case.assertIn("尚未核对",app.status.get())
                case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                case.assertEqual(set(r["id"] for r in app.thread_rows),{ids["known"],ids["new"]})
                case.assertEqual(request(app.api,thread_path(ids["known"]))["messages"],[])
                case.assertEqual(request(app.api,thread_path(ids["new"]))["messages"],[])
                return True
            elif scenario in ("normal","known-list"):
                if app.active:
                    return False
                if step==2:
                    case.assertIsNotNone(app.chat_id)
                    ids["new"]=app.chat_id
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    case.assertNotIn(None,app.typed)
                    if scenario=="known-list":
                        case.assertNotEqual(ids["new"],ids["known"])
                        case.assertNotEqual(app.typed.get(ids["known"]),ASK)
                        case.assertEqual(request(app.api,thread_path(ids["known"]))["messages"],[])
                        case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                        case.assertEqual(request(app.api,thread_path(ids["new"]))["messages"],[])
                        return True
                    case.assertEqual(entry.button.cget("text"),"本条用本机模型…")
                    case.assertTrue(entry.button.instate(["!disabled"]),(
                        entry._scope(), app.threads.curselection(), len(app.thread_rows), app.active,
                        app._thread_visit_current(app.chat_id,app._attachment_selection_revision),
                        app.snapshot.get("turn_resume_enabled"), entry._text_ok(ASK), app.tracked_turn))
                    entry.button.invoke()
                    case.assertEqual((entry.model_var.get(),entry.port_var.get()),("synthetic-endpoint",str(port)))
                    click_dialog(entry,"核对本条发送…")
                    case.assertEqual(entry.offer.text,ASK)
                    click_dialog(entry,"取消")
                    case.assertEqual(request(app.api,thread_path(app.chat_id))["messages"],[])
                    case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                    ids["other"]=request(app.api,BASE+"/threads",{"title":"另一个合成会话"})["id"]
                    app.refresh()
                elif step==3:
                    case.assertIn(ids["other"],[r["id"] for r in app.thread_rows])
                    # Real listbox changes before the queued handler changes
                    # chat_id. The render-time sync must not enable old scope.
                    index=[r["id"] for r in app.thread_rows].index(ids["other"])
                    app.threads.selection_clear(0,"end")
                    app.threads.selection_set(index)
                    entry.sync()
                    case.assertEqual(app.chat_id,ids["new"])
                    case.assertFalse(entry._scope())
                    case.assertTrue(entry.button.instate(["disabled"]))
                    entry.button.invoke()
                    case.assertIsNone(entry.dialog)
                    select(app,ids["other"])
                elif step==4:
                    case.assertEqual(app.chat_id,ids["other"])
                    case.assertEqual(app.compose.get("1.0","end-1c"),"")
                    case.assertEqual(app.typed[ids["new"]],ASK)
                    return True
            else:
                if step==2:
                    if not held.is_set():
                        return False
                    ids["other"]=request(app.api,BASE+"/threads",{"title":"另一个实际会话"})["id"]
                    app.refresh()
                elif step==3:
                    if set(ids.values())!={r["id"] for r in app.thread_rows}:
                        return False
                    # The genuine broad list may appear before the held POST.
                    case.assertIsNone(app.chat_id)
                    case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                    if scenario=="late-switch":
                        select(app,ids["other"])
                    elif scenario=="changed-text":
                        app.compose.insert("end-1c","加上新内容")
                    else:
                        release.set()
                elif step==4:
                    if scenario=="late-switch":
                        if app.chat_id!=ids["other"]:
                            return False
                        app.compose.insert("1.0",OTHER)
                        release.set()
                    else:
                        release.set()
                elif step==5:
                    if app.active:
                        return False
                    if scenario=="late-switch":
                        case.assertEqual(app.chat_id,ids["other"])
                        case.assertEqual(app.compose.get("1.0","end-1c"),OTHER)
                        case.assertEqual(app.typed.get(None),ASK)
                        case.assertNotEqual(app.typed.get(ids["new"]),ASK)
                    elif scenario=="changed-text":
                        case.assertIsNone(app.chat_id)
                        case.assertEqual(app.compose.get("1.0","end-1c"),ASK+"加上新内容")
                    else:
                        case.assertIsNone(app.chat_id)
                        case.assertEqual(app.compose.get("1.0","end-1c"),ASK)
                        case.assertIn("尚未核对",app.status.get())
                    case.assertEqual(request(app.api,thread_path(ids["new"]))["messages"],[])
                    case.assertEqual(posts,[(BASE+"/threads",{"title":TITLE})])
                    return True
            step+=1
            return False

        try:
            with patch.object(AssistantAPI,"request",observed):
                case.run_app(folder/"fixture.sqlite",driver, discard_verified_text=True)
        finally:
            release.set()
        with case.assertRaises(BlockingIOError):
            observer.accept()


@unittest.skipUnless(sys.platform in ("linux","darwin") and (sys.platform=="darwin" or os.getenv("DISPLAY")),
                     "native Unix display required")
class NativeFirstDraftOnboarding(unittest.TestCase):
    def run_scenario(self,scenario):
        with TemporaryDirectory() as tmp:
            child=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),
                                  "--fixture",tmp,scenario],capture_output=True,text=True,timeout=40)
            self.assertEqual(child.returncode,0,child.stdout+child.stderr[-3000:])
    def test_saved_target_is_not_rewritten_by_unchanged_keyboard_activation(self):
        self.run_scenario("already-remembered")
    def test_correct_invalid_target_at_the_field_without_extra_navigation_or_save(self):
        self.run_scenario("correct-target-fields")
    def test_editing_saved_target_updates_feedback_without_saving_or_sending(self):
        self.run_scenario("edited-preference")
    def test_first_draft_can_configure_target_and_reaches_exact_new_thread_without_send(self):
        self.run_scenario("normal")
    def test_unbound_draft_with_known_list_moves_only_to_explicit_new_chat(self):
        self.run_scenario("known-list")
    def test_late_create_receipt_does_not_steal_other_selected_chat_or_text(self):
        self.run_scenario("late-switch")
    def test_changed_unbound_draft_is_not_moved_after_held_receipt(self):
        self.run_scenario("changed-text")
    def test_malformed_new_thread_receipt_preserves_visible_unbound_text(self):
        self.run_scenario("bad-receipt")
    def test_receipt_for_existing_same_title_id_cannot_capture_unbound_text(self):
        self.run_scenario("known-id-reply")
    def test_unverified_list_leaves_first_draft_visible_until_refresh_and_explicit_create(self):
        self.run_scenario("unresolved-list")


if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        exercise(Path(sys.argv[2]).resolve(),sys.argv[3])
    else:
        unittest.main(verbosity=2)
