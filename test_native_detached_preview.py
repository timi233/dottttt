"""Native late first-draft preview, genuine private Tk, loopback HTTP and SQLite."""
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, brief, thread_path
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

RAW = "  十分钟后提醒我核对项目材料  "
TITLE = brief(RAW.strip(), 32)
NEXT = RAW + "\n  "
OTHER = "同名旧会话里的新输入"


def fixture(folder, mode):
    case = native.OrdinaryMemoryNative()
    phase = 0
    held, release = Event(), Event()
    real = AssistantAPI.request
    writes, made, proof_reads = [], [], []
    seed = None

    def request(api, path, data=None, **kwargs):
        result = real(api, path, data, **kwargs)
        if (mode == "read-loss" and made and release.is_set() and data is None
                and path == thread_path(made[0]) and not proof_reads):
            proof_reads.append(path)
            raise ClientError("合成：真实只读核验回执丢失")
        if data is not None:
            writes.append(path)
            if path == BASE + "/threads":
                made.append(result["id"])
            elif path.endswith("/proposals"):
                expected = "clarify" if mode == "clarify" else "proposal"
                case.assertEqual(result["status"], expected)
                held.set()
                case.assertTrue(release.wait(6), "owner did not switch before receipt")
                if mode == "foreign":
                    # Real write committed; returned preview instead claims another physical thread.
                    return dict(result, proposal=dict(result["proposal"], thread_id=seed))
                if mode == "wrong-source":
                    return dict(result, proposal=dict(result["proposal"], message_id=seed))
        return result

    def select(app, key):
        ix = next(i for i, row in enumerate(app.thread_rows) if row["id"] == key)
        app.threads.selection_clear(0, "end")
        app.threads.selection_set(ix)
        app.threads.event_generate("<<ListboxSelect>>")

    def driver(app):
        nonlocal phase, seed
        if not app.snapshot or (phase not in (3, 4) and app.active):
            return False
        if phase == 0:
            seed = real(app.api, BASE + "/threads", {"title": TITLE})["id"]
            app.refresh(explicit=True)
        elif phase == 1:
            if app.chat_id != seed:
                if any(row["id"] == seed for row in app.thread_rows):
                    select(app, seed)
                return False
            app.new_draft_button.invoke()
        elif phase == 2:
            case.assertIsNone(app.chat_id)
            app.proposal_timezone.set("invalid/test" if mode == "clarify" else "+08:00")
            app.compose.insert("1.0", RAW)
            app.compose.focus_force()
            app.compose.event_generate("<Control-Return>")
        elif phase == 3:
            if not held.is_set():
                return False
            if mode == "edited":
                app.compose.insert("end-1c", "\n  ")
            select(app, seed)
        elif phase == 4:
            if app.chat_id != seed:
                return False
            case.assertEqual(app.typed.get(None), NEXT if mode == "edited" else RAW)
            app.compose.insert("1.0", OTHER)
            app.compose.focus_force()
            release.set()
        elif phase == 5:
            case.assertEqual(app.chat_id, seed)
            case.assertEqual(app.compose.get("1.0", "end-1c"), OTHER)
            case.assertIs(app.root.focus_get(), app.compose)
            app.new_draft_button.invoke()
        elif phase == 6:
            case.assertIsNone(app.chat_id)
            expected = "" if mode == "verified" else NEXT if mode == "edited" else RAW
            case.assertEqual(app.compose.get("1.0", "end-1c"), expected)
            case.assertEqual(app.typed.get(seed), OTHER)
            if mode == "read-loss":
                case.assertEqual(proof_reads, [thread_path(made[0])])
            if mode == "verified":
                # Re-entering an untouched preview must not create it again.
                app.compose.focus_force()
                app.compose.event_generate("<Control-Return>")
            app.refresh(explicit=True)
        elif phase == 7:
            case.assertEqual(len(made), 1)
            case.assertNotEqual(made[0], seed)
            case.assertEqual(writes, [BASE + "/threads", thread_path(made[0]) + "/proposals"])
            state = real(app.api, BASE)
            case.assertEqual({row["id"] for row in state["threads"]}, {seed, made[0]})
            case.assertEqual(state["reminders"], [])
            case.assertEqual(real(app.api, thread_path(seed) + "/proposals")["proposals"], [])
            case.assertEqual(real(app.api, thread_path(seed))["messages"], [])
            messages = real(app.api, thread_path(made[0]))["messages"]
            previews = real(app.api, thread_path(made[0]) + "/proposals")["proposals"]
            if mode == "clarify":
                case.assertEqual((messages, previews), ([], []))
                return True
            case.assertEqual([(m["id"], m["text"]) for m in messages], [(previews[0]["message_id"], RAW.strip())])
            case.assertEqual([(p["thread_id"], p["state"]) for p in previews], [(made[0], "pending")])
            select(app, made[0])
        else:
            case.assertEqual(app.chat_id, made[0])
            case.assertEqual(len(app.chat_proposals), 1)
            if not app.proposal_frame.winfo_ismapped():  # native pack/map finishes on idle
                return False
            case.assertEqual(app.chat_proposals[0]["state"], "pending")
            return True
        phase += 1
        return False

    with patch.object(AssistantAPI, "request", request):
        try:
            case.run_app(folder / "draft.sqlite", driver, discard_verified_text=True)
        finally:
            release.set()


@skipUnless(sys.platform == "linux" and os.getenv("DISPLAY") and os.getenv("DOT_TEST_PARENT_NETNS"),
            "requires isolated native X display and private loopback")
class NativeDetachedPreview(TestCase):
    def check(self, mode):
        with TemporaryDirectory() as folder:
            p = subprocess.run([sys.executable, "-B", __file__, "--fixture", folder, mode],
                               capture_output=True, text=True, timeout=35)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr[-3500:])

    def test_intact_first_draft_is_not_offered_again_after_committed_preview(self):
        self.check("verified")

    def test_even_whitespace_edit_is_kept(self):
        self.check("edited")

    def test_foreign_receipt_does_not_discard_draft(self):
        self.check("foreign")

    def test_wrong_source_id_in_correct_thread_keeps_draft(self):
        self.check("wrong-source")

    def test_unavailable_verification_get_keeps_draft(self):
        self.check("read-loss")

    def test_clarification_without_saved_message_keeps_draft(self):
        self.check("clarify")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--fixture":
        from evidence.desktop.frozen_unix_acceptance import loopback_only_linux
        loopback_only_linux()
        fixture(Path(sys.argv[2]), sys.argv[3])
    else:
        main()
