"""Real Tk acceptance of the command contract, no sockets or publisher."""
from dataclasses import dataclass
from enum import Enum, auto
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import current_thread, main_thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop.windows_private_offline_command_trial import CommandTrial


class SessionState(Enum):
    STARTING = auto()
    READY = auto()
    RETIRING = auto()
    CLOSED = auto()
    UNAVAILABLE = auto()
    UNCERTAIN = auto()


class ReplyOutcome(Enum):
    CREATED = auto()
    SAVED = auto()
    READ = auto()
    REJECTED = auto()
    EXPIRED = auto()
    UNCERTAIN = auto()


class Ticket:
    pass


@dataclass(frozen=True)
class Message:
    id: str
    conversation_id: str
    text: str


@dataclass(frozen=True)
class Conversation:
    id: str
    title: str
    messages: tuple


@dataclass(frozen=True)
class Reply:
    ticket: Ticket
    outcome: ReplyOutcome
    value: object


class CommandSessionFixture:
    """Contract double; the rehearsal does not prove the owner's stores."""
    def __init__(self):
        self.state = SessionState.STARTING
        self.calls = []
        self.ticket = self.result = None
        self.closed = 0

    def status(self):
        assert current_thread() is main_thread()
        return self.state

    def _admit(self, kind, *args):
        assert self.state is SessionState.READY and self.ticket is None
        assert current_thread() is main_thread()
        self.calls.append((kind, *args))
        self.ticket = Ticket()
        return self.ticket

    def create_conversation(self, title):
        return self._admit("create", title)

    def read_conversation(self, conversation_id):
        return self._admit("read", conversation_id)

    def save_message(self, conversation_id, text):
        return self._admit("save", conversation_id, text)

    def resolve(self, outcome, value, *, exact=True):
        assert self.ticket is not None and self.result is None
        self.result = Reply(self.ticket if exact else Ticket(), outcome, value)

    def poll(self, ticket):
        assert ticket is self.ticket and self.state is SessionState.READY
        if self.result is None:
            return None
        reply, self.result, self.ticket = self.result, None, None
        return reply

    def close(self):
        self.closed += 1
        self.state = SessionState.RETIRING


_CONVERSATION = "a" * 32
_MESSAGE = "b" * 32


class CommandTrialUX(TestCase):
    def setUp(self):
        import tkinter as tk
        self.home = Path(self.enterContext(TemporaryDirectory(prefix="offline-command-ui-"))).resolve(strict=True)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "LOCALAPPDATA": str(self.home)}))
        old = self.home / "Dottttt" / "data"
        old.mkdir(parents=True)
        before = {"assistant.sqlite": b"old profile byte canary", "model": b"settings canary"}
        for file, content in before.items():
            (old / file).write_bytes(content)
        self.touched = []

        def deny(*args, **kwargs):
            self.touched.append(True)
            raise AssertionError("unexpected private path, socket, legacy service or model")

        def check_untouched():
            self.assertEqual(self.touched, [])
            self.assertEqual({p.name: p.read_bytes() for p in old.iterdir()}, before)
            self.assertEqual(list(old.parent.iterdir()), [old])

        self.addCleanup(check_untouched)
        for target in ("mobile_windows_private_workspace._local_vendor", "sqlite3.connect", "socket.socket",
                       "socket.create_connection", "socket.getaddrinfo", "server.serve", "server.ask_model",
                       "mobile_pairing_owner.OwnerMobilePairing.new_invitation", "webbrowser.open"):
            self.enterContext(patch(target, new=deny))
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Native Tk required")
        self.prior = tk.Text(self.root, width=32, height=5)
        self.prior.insert("1.0", "旧草稿 reference")
        self.prior.pack()
        self.root.update()
        self.root.focus_force()
        self.prior.focus_set()
        self.errors, self.starts = [], []
        self.root.report_callback_exception = lambda _exc, err, _trace: self.errors.append(err)
        self.addCleanup(self._cleanup)
        self.backend = CommandSessionFixture()

        def start(*, confirmed):
            self.assertIs(confirmed, True)
            self.assertIs(current_thread(), main_thread())
            self.starts.append(confirmed)
            return self.backend

        self.command_module = SimpleNamespace(
            start_private_offline=start, _PrivateOfflineSession=CommandSessionFixture, SessionState=SessionState,
            Reply=Reply, ReplyOutcome=ReplyOutcome, Ticket=Ticket, Conversation=Conversation, Message=Message
        )
        self.ui = CommandTrial(self.root, commands=self.command_module)
        self.root.update()
        self.ui.window.focus_force()
        self.ui.back.focus_set()
        self._pump(lambda: self.ui.window.focus_get() is self.ui.back)

    def _cleanup(self):
        self.assertEqual(self.prior.get("1.0", "end-1c"), "旧草稿 reference")
        self.root.destroy()
        del self.root.report_callback_exception
        self.ui = self.root = self.prior = None
        gc.collect()
        self.assertEqual(self.errors, [])

    def _pump(self, predicate):
        end = monotonic() + 4
        while monotonic() < end:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if predicate():
                return
            sleep(.005)
        self.fail("expected native control/state did not appear")

    def _open(self):
        self.ui.accept.invoke()
        self.assertEqual(self.starts, [True])
        self.assertEqual(self.ui.phase, "starting")
        self.assertFalse(self.ui.body.winfo_ismapped())
        self.assertIn("还不能操作", self.ui.notice["text"])
        self.backend.state = SessionState.READY
        self._pump(lambda: self.ui.phase == "open" and self.ui.body.winfo_ismapped())
        self.ui.title.insert(0, "合成私有对话")
        self.ui.create.invoke()
        self.backend.resolve(ReplyOutcome.CREATED, Conversation(_CONVERSATION, "合成私有对话", ()))
        self._pump(lambda: self.ui.editor.winfo_ismapped())
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "")

    def test_default_return_and_stale_confirmation_leave_original_untouched(self):
        self.assertEqual(str(self.ui.back["default"]), "active")
        self.ui.back.event_generate("<Return>")
        self._pump(lambda: self.ui.phase == "closed")
        self.ui._begin()
        self.assertEqual(self.starts, [])
        self.assertEqual(self.backend.calls, [])

    def test_late_ready_after_close_does_not_open_or_create(self):
        self.ui.accept.invoke()
        self.ui._begin()
        self.assertEqual(self.starts, [True])
        self.ui.back.invoke()
        self.assertEqual(self.ui.phase, "closing")
        self.assertIn("尚未确认", self.ui.heading["text"])
        self.backend.state = SessionState.READY
        for _ in range(8):
            self.root.update()
            sleep(.008)
        self.assertFalse(self.ui.body.winfo_ismapped())
        self.assertEqual(self.backend.calls, [])
        self.backend.state = SessionState.CLOSED
        self._pump(lambda: self.ui.phase == "finished")
        self.assertIn("已退出", self.ui.heading["text"])
        self.assertEqual(self.backend.closed, 1)

    def test_exact_save_then_read_only_recap_retains_later_draft(self):
        self._open()
        exact = "  离线草稿\n保留原空格。  "
        self.ui.draft.insert("1.0", exact)
        self.ui.save.invoke()
        self.ui.save.invoke()
        self.assertEqual(self.backend.calls[-1], ("save", _CONVERSATION, exact))
        self.assertEqual(len(self.backend.calls), 2)
        self.backend.resolve(ReplyOutcome.SAVED, Message(_MESSAGE, _CONVERSATION, exact))
        self._pump(lambda: self.ui.pending is None)
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "")

        self.ui.draft.insert("1.0", "新草稿，不在回顾里")
        self.ui.read.invoke()
        self.backend.resolve(ReplyOutcome.READ, Conversation(
            _CONVERSATION, "合成私有对话", (Message(_MESSAGE, _CONVERSATION, exact),)
        ))
        self._pump(lambda: self.ui.recap_frame.winfo_ismapped())
        self.assertEqual(self.ui.recap.get("1.0", "end-1c"), exact)
        self.assertEqual(self.ui.recap["state"], "disabled")
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "新草稿，不在回顾里")
        self.assertIn("不", self.ui.notice["text"])

    def test_save_receipt_or_read_never_overrides_newer_draft(self):
        self._open()
        self.ui.draft.insert("1.0", "保存中的旧副本")
        self.ui.save.invoke()
        self.ui.draft.insert("end-1c", " + edited in flight")
        self.backend.resolve(ReplyOutcome.SAVED, Message(_MESSAGE, _CONVERSATION, "保存中的旧副本"))
        self._pump(lambda: self.ui.pending is None)
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "保存中的旧副本 + edited in flight")

    def test_wrong_ticket_preserves_draft_and_disallows_repeat_even_after_recap(self):
        self._open()
        self.ui.draft.insert("1.0", "不应擦除")
        self.ui.save.invoke()
        self.backend.resolve(ReplyOutcome.SAVED, Message(_MESSAGE, _CONVERSATION, "不应擦除"), exact=False)
        self._pump(lambda: self.ui.pending is None)
        self.assertIn("未核实", self.ui.heading["text"])
        self.assertTrue(self.ui.save.instate(["disabled"]))
        self.ui.read.invoke()
        self.backend.resolve(ReplyOutcome.READ, Conversation(
            _CONVERSATION, "合成私有对话", (Message(_MESSAGE, _CONVERSATION, "不应擦除"),)
        ))
        self._pump(lambda: self.ui.recap_frame.winfo_ismapped())
        self.assertTrue(self.ui.save.instate(["disabled"]))
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "不应擦除")
        self.assertEqual(self.backend.calls, [("create", "合成私有对话"),
                                             ("save", _CONVERSATION, "不应擦除"), ("read", _CONVERSATION)])

    def test_dirty_close_defaults_to_keep_and_unseen_save_never_claimed(self):
        self._open()
        self.ui.draft.insert("1.0", "保留直到特别确认")
        self.ui.save.invoke()
        self.ui.back.invoke()
        self.assertIn("丢弃", self.ui.heading["text"])
        self.ui.back.invoke()
        self.assertEqual(self.ui.phase, "open")
        self.assertEqual(self.backend.closed, 0)
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "保留直到特别确认")
        self.ui.back.invoke()
        self.ui.discard.invoke()
        self.assertEqual(self.ui.phase, "closing")
        self.assertIn("写入结果未核实", self.ui.notice["text"])
        self.backend.resolve(ReplyOutcome.SAVED, Message(_MESSAGE, _CONVERSATION, "保留直到特别确认"))
        self.backend.state = SessionState.UNCERTAIN
        self._pump(lambda: self.ui.phase == "finished")
        self.assertIn("无法确认", self.ui.heading["text"])
        self.assertIn("不代表没有写入", self.ui.notice["text"])


    def test_wrong_conversation_read_not_displayed(self):
        self._open()
        self.ui.draft.insert("1.0", "保留我")
        self.ui.read.invoke()
        wrong = "c" * 32
        self.backend.resolve(ReplyOutcome.READ, Conversation(
            wrong, "同名但不同身份", (Message(_MESSAGE, wrong, "other-workspace-canary"),)
        ))
        self._pump(lambda: self.ui.pending is None)
        self.assertFalse(self.ui.recap_frame.winfo_ismapped())
        self.assertNotIn("other-workspace-canary", self.ui.notice["text"])
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "保留我")

    def test_timed_out_save_is_not_retried(self):
        self._open()
        self.ui.draft.insert("1.0", "保存还未收到回执")
        self.ui.save.invoke()
        self.backend.resolve(ReplyOutcome.EXPIRED, None)
        self._pump(lambda: self.ui.pending is None)
        self.ui.save.invoke()
        self.assertEqual(self.backend.calls, [("create", "合成私有对话"),
                                             ("save", _CONVERSATION, "保存还未收到回执")])
        self.assertEqual(self.ui.draft.get("1.0", "end-1c"), "保存还未收到回执")
        self.assertIn("未核实", self.ui.heading["text"])
