"""R80 native unbound draft, ordinary owner with real Tk, HTTP, and SQLite."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, brief, thread_path
from assistant_store import OFFLINE
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

RAW = "  合成新草稿\n保留末尾空格。  "
TEXT = RAW.strip()
TITLE = brief(TEXT, 32)
A = "  第一会话保留的草稿\n "
B = "第二会话独立输入"


def exercise(folder, mode):
    case = native.OrdinaryMemoryNative()
    real = AssistantAPI.request
    real_chat = AssistantAPI.chat_post
    writes, verified, reads = [], [], []
    route = BASE + "/first-offline-turn"
    phase = 0
    allow = False
    ids = []

    def request(api, path, data=None, **kwargs):
        if data is not None:
            writes.append(path)
        result = real(api, path, data, **kwargs)
        if path == route:
            verified.append(result)
            if mode == "lost":
                raise ClientError("合成：真实事务提交后丢失回执")
        if path.startswith(route + "/"):
            reads.append(path)
            if not allow:
                raise ClientError("合成：原回执未收到")
        if mode in ("legacy-loss", "legacy-normal") and path == BASE + "/threads" and data:
            verified.append(result)
            if mode == "legacy-loss":
                raise ClientError("合成：真实会话创建提交后丢失回执")
        return result

    def chat(api, path, data):
        writes.append(path)
        return real_chat(api, path, data)

    def select(app, key):
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(next(i for i,row in enumerate(app.thread_rows) if row["id"] == key))
        app.threads.event_generate("<<ListboxSelect>>")

    def rows(app):
        return real(app.api, BASE)["threads"]

    def messages(app, key):
        return real(app.api, thread_path(key))["messages"]

    def driver(app):
        nonlocal phase, allow
        if not app.snapshot or app.active:
            return False
        if phase == 0:
            case.assertIsNone(app.chat_id)
            ids[:] = [real(app.api, BASE + "/threads", {"title":TITLE})["id"] for _ in range(2)]
            # Both same-title physical conversations contain distinct history.
            for i,key in enumerate(ids):
                real_chat(app.api, thread_path(key), {"text":f"existing history {i}"})
            app.refresh(explicit=True)
            phase = 1
            return False
        if phase == 1:
            if app.chat_id != ids[0]:
                select(app, ids[0])
                return False
            app.compose.insert("1.0", A)
            case.assertIsNotNone(getattr(app,"new_draft_button",None),"no explicit unbound view from an existing chat")
            case.assertTrue(app.new_draft_button.winfo_ismapped())
            app.new_draft_button.invoke()
            phase = 2
            return False
        if phase == 2:
            case.assertIsNone(app.chat_id)
            case.assertFalse(app.threads.curselection())
            case.assertEqual(app.compose.get("1.0","end-1c"), "")
            case.assertNotIn("existing history",app.history.get("1.0","end-1c"))
            case.assertEqual(app.typed[ids[0]], A)
            case.assertEqual(writes,[])
            case.assertEqual(len(rows(app)),2)
            app.refresh(explicit=True)  # Empty draft: old default first-row selection must not win.
            phase = 3
            return False
        if phase == 3:
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            case.assertTrue(app.first_offline_button.winfo_ismapped())
            app.compose.insert("1.0",RAW)
            select(app,ids[1])
            phase = 4
            return False
        if phase == 4:
            case.assertEqual(app.chat_id,ids[1])
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            case.assertIn("existing history 1",app.history.get("1.0","end-1c"))
            app.compose.insert("1.0", B)
            select(app,ids[0])
            phase = 5
            return False
        if phase == 5:
            case.assertEqual(app.chat_id,ids[0])
            case.assertEqual(app.compose.get("1.0","end-1c"),A)
            case.assertRaises(app.tk.TclError, app.compose.edit_undo)
            app.new_draft_button.invoke()
            phase = 6
            return False
        if phase == 6:
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0","end-1c"),RAW)
            case.assertRaises(app.tk.TclError, app.compose.edit_undo)
            case.assertNotIn(None,app.typed)
            case.assertEqual(writes,[])
            case.assertEqual(len(rows(app)),2)
            if mode in ("legacy-loss", "legacy-normal"):
                app.send_key()
            else:
                app.first_offline_button.invoke()
            phase = 7
            return False
        if phase == 7:
            case.assertEqual(len(verified),1)
            if mode == "legacy-normal":
                key = verified[0]["id"]
                case.assertEqual(app.chat_id,key)
                case.assertEqual(key[12],"4")
                case.assertEqual(writes,[BASE+"/threads",thread_path(key)+"/proposals",thread_path(key)+"/turns"])
                case.assertEqual([r["text"] for r in messages(app,key)],[TEXT,OFFLINE])
                case.assertEqual(app.compose.get("1.0","end-1c"),"")
                case.assertEqual(len(rows(app)),3)
                return True
            if mode == "legacy-loss":
                case.assertTrue(app._auto_create_unconfirmed)
                case.assertEqual(writes,[BASE+"/threads"])
            else:
                case.assertEqual(writes,[route])
                if mode == "lost":
                    case.assertIsNotNone(app._first_offline_pending)
            if mode in ("lost","legacy-loss"):
                case.assertIsNone(app.chat_id)
                case.assertEqual(app.compose.get("1.0","end-1c"),RAW)
                select(app,ids[1])
                phase = 8
                return False
            key = verified[0]["thread"]["id"]
            case.assertEqual(app.chat_id,key)
            case.assertEqual(key[12],"8")
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            case.assertEqual([r["text"] for r in messages(app,key)],[TEXT,OFFLINE])
            select(app,ids[0])
            phase = 11
            return False
        if phase == 8:
            case.assertEqual(app.chat_id,ids[1])
            case.assertEqual(app.compose.get("1.0","end-1c"), B)
            case.assertTrue(app.new_draft_button.instate(["!disabled"]))
            case.assertEqual(app.typed[None], RAW)
            app.new_draft_button.invoke()
            phase = 9
            return False
        if phase == 9:
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0","end-1c"),RAW)
            case.assertFalse(app.first_offline_button.winfo_ismapped())
            app.send_key()
            if mode == "legacy-loss":
                case.assertEqual(writes,[BASE+"/threads"])
                case.assertTrue(app._auto_create_unconfirmed)
                case.assertIn("尚未核对",app.status.get())
                case.assertEqual(messages(app,verified[0]["id"]),[])
                return True
            case.assertEqual(writes,[route])
            case.assertEqual(len(reads),1)
            # Pack/unpack is scheduled for Tk idle geometry. Require the real
            # button to be viewable after that layout settles, before invoking
            # it; merely a pack-manager assignment is not enough.
            app.root.update_idletasks()
            button = app.turn_receipt_button
            case.assertTrue(button.winfo_ismapped() and button.winfo_viewable(),
                            (button.winfo_manager(), button.winfo_width(), button.winfo_height(),
                             button.master.winfo_width(), button.master.winfo_height(),
                             app._first_offline_epoch_retired, app.chat_id is None,
                             app._first_offline_pending is not None))
            case.assertTrue(app.new_button.instate(["disabled"]))
            allow = True
            app.turn_receipt_button.invoke()
            phase = 10
            return False
        if phase == 10:
            # A newer unbound visit is not the old send's selection target.
            case.assertIsNone(app.chat_id)
            case.assertEqual(app.compose.get("1.0","end-1c"),"")
            case.assertIsNone(app._first_offline_pending)
            case.assertEqual(len(reads),2)
            case.assertEqual(reads[0],reads[1])
            case.assertEqual(writes,[route])
            case.assertEqual(len(rows(app)),3)
            key = verified[0]["thread"]["id"]
            case.assertEqual([r["text"] for r in messages(app,key)],[TEXT,OFFLINE])
            return True
        if phase == 11:
            case.assertEqual(app.chat_id,ids[0])
            case.assertEqual(app.compose.get("1.0","end-1c"),A)
            app.new_draft_button.invoke()
            phase = 12
            return False
        case.assertIsNone(app.chat_id)
        case.assertEqual(app.compose.get("1.0","end-1c"),"")
        case.assertEqual(writes,[route])
        case.assertEqual(len(rows(app)),3)
        case.assertEqual([r["text"] for r in messages(app,ids[0])],["existing history 0",OFFLINE])
        case.assertEqual([r["text"] for r in messages(app,ids[1])],["existing history 1",OFFLINE])
        return True

    with patch.object(AssistantAPI,"request",request), patch.object(AssistantAPI,"chat_post",chat):
        case.run_app(folder/"draft.sqlite",driver,discard_verified_text=True)


@skipUnless(sys.platform=="linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
            "private native display and isolated loopback required")
class NativeUnboundDraft(TestCase):
    def scenario(self,mode):
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),"--fixture",directory,mode],
                                    capture_output=True,text=True,timeout=35)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr[-4000:])

    def test_existing_same_title_chats_and_local_draft_survive_roundtrip(self):
        self.scenario("normal")

    def test_uncertain_atomic_first_receipt_can_return_without_replay(self):
        self.scenario("lost")

    def test_ordinary_shortcut_on_new_draft_keeps_original_route(self):
        self.scenario("legacy-normal")

    def test_legacy_unknown_creation_guard_survives_return_to_unbound_draft(self):
        self.scenario("legacy-loss")


if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        exercise(Path(sys.argv[2]),sys.argv[3])
    else:
        main()
