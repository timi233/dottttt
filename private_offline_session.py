"""Fresh Windows workspace only: a private, in-process, no-socket session.

This module has no launcher, phone, model or generic action interface.
Trusted controller code and its thread are the boundary, not adversarial
Python code executing inside the same process.
"""
from contextlib import closing
from dataclasses import dataclass, field
from enum import Enum, auto
import os
import re
import sqlite3
from threading import Condition, Thread, current_thread
from time import monotonic_ns

from assistant_store import AssistantStore
from mobile_windows_private_workspace import _PrivateWorkspaceFirstOpen, _new_private_workspace_owner
from server import Workbench


_START_NS = 5_000_000_000
_COMMAND_NS = 2_000_000_000
_SESSION_NS = 900_000_000_000
_SLICE = 0.25
_MAX_THREADS, _MAX_MESSAGES = 32, 64
_ID = re.compile(r"[0-9a-f]{32}\Z")


class SessionState(Enum):
    STARTING = auto()
    READY = auto()
    RETIRING = auto()
    CLOSED = auto()
    UNAVAILABLE = auto()
    UNCERTAIN = auto()


class ReplyOutcome(Enum):
    CREATED = auto()
    READ = auto()
    SAVED = auto()
    REJECTED = auto()
    EXPIRED = auto()
    UNCERTAIN = auto()


@dataclass(frozen=True, slots=True, eq=False)
class Ticket:
    """One exact object, not a restorable or transferable authorization."""


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    conversation_id: str
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class Conversation:
    id: str
    title: str = field(repr=False)
    messages: tuple[Message, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class Reply:
    ticket: Ticket
    outcome: ReplyOutcome
    value: Conversation | Message | None = field(default=None, repr=False)


class _Verb(Enum):
    CREATE = auto()
    READ = auto()
    SAVE = auto()


@dataclass(frozen=True, slots=True)
class _Command:
    ticket: Ticket
    verb: _Verb
    target: str | None
    text: str | None = field(repr=False)
    expires: int


def _text(value, *, title=False):
    if type(value) is not str or not value.strip():
        raise ValueError("invalid local text")
    if len(value) > (160 if title else 8192):
        raise ValueError("invalid local text")
    allowed = "" if title else "\r\n\t"
    if any((ord(c) < 32 or ord(c) == 127) and c not in allowed for c in value):
        raise ValueError("invalid local text")
    if title and any(c in value for c in ("\x85", "\u2028", "\u2029")):
        raise ValueError("title must be one line")
    try:
        if len(value.encode("utf-8")) > (640 if title else 8192):
            raise ValueError("invalid local text")
    except UnicodeEncodeError:
        raise ValueError("invalid local text") from None
    return value


def _id(value):
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise ValueError("invalid local conversation identity")
    return value


def _read_exact(store, key):
    # Bounded exact storage projection. No app history import, generic store
    # API, caller SQL, instructions, system or assistant message roles.
    with store._tx():
        row = store._db.execute(
            """SELECT CASE WHEN length(CAST(title AS BLOB)) BETWEEN 1 AND 640 THEN title END
               FROM assistant_threads WHERE id=?""", (key,)).fetchone()
        if row is None:
            raise ValueError("conversation missing")
        # Filter on byte length in SQL before Python allocates text for the
        # result; an oversized row must not silently disappear.
        values = store._db.execute(
            """SELECT CASE WHEN length(id)=32 THEN id END, role='user',
                      CASE WHEN length(CAST(text AS BLOB)) BETWEEN 1 AND 8192
                      THEN text END FROM assistant_messages
               WHERE thread_id=? ORDER BY rowid LIMIT ?""", (key, _MAX_MESSAGES + 1)).fetchall()
        if len(values) > _MAX_MESSAGES or any(user != 1 for _, user, _ in values):
            raise ValueError("unreviewed local conversation")
        rows = tuple(Message(_id(mid), key, _text(text)) for mid, _, text in values)
        return Conversation(key, _text(row[0], title=True), rows)


def _execute(store, allowed, command):
    verb, key, text = command.verb, command.target, command.text
    if verb is _Verb.CREATE:
        if len(allowed) >= _MAX_THREADS:
            return ReplyOutcome.REJECTED, None
        row = store.new_thread(text)
        result = Conversation(_id(row["id"]), _text(row["title"], title=True), ())
        allowed[result.id] = 0
        return ReplyOutcome.CREATED, result
    if key not in allowed:
        return ReplyOutcome.REJECTED, None
    if verb is _Verb.READ:
        return ReplyOutcome.READ, _read_exact(store, key)
    if verb is _Verb.SAVE:
        if allowed[key] >= _MAX_MESSAGES:
            return ReplyOutcome.REJECTED, None
        row = store.append(key, "user", text)
        allowed[key] += 1
        if row["thread_id"] != key or row["role"] != "user" or row["text"] != text:
            raise ValueError("unverified local save receipt")
        return ReplyOutcome.SAVED, Message(_id(row["id"]), key, text)
    raise ValueError("unsupported local operation")


class _PrivateOfflineSession:
    def __init__(self, *, confirmed=False):
        if confirmed is not True:
            raise ValueError("explicit fresh workspace creation required")
        self._controller = (os.getpid(), current_thread())
        self._cv = Condition()
        self._state = SessionState.STARTING
        self._deadline = monotonic_ns() + _START_NS
        self._pending = self._active = self._reply = None
        self._admitted = self._late_reported = self._read_only = False
        self._thread = Thread(target=self._run, name="independent-offline-owner", daemon=True)
        self._thread.start()

    def _controller_only(self):
        if self._controller != (os.getpid(), current_thread()):
            raise RuntimeError("local session belongs to another controller")

    def _retire_locked(self):
        self._state = SessionState.RETIRING
        self._pending = self._reply = None
        self._cv.notify_all()

    def _expire_locked(self):
        state = self._state
        if state in (SessionState.STARTING, SessionState.READY) and (
            monotonic_ns() >= self._deadline or not self._controller[1].is_alive()
        ):
            self._retire_locked()

    def status(self):
        self._controller_only()
        with self._cv:
            self._expire_locked()
            return self._state

    def close(self):
        """Request retirement. Only later CLOSED confirms cleanup."""
        self._controller_only()
        with self._cv:
            if self._state in (SessionState.STARTING, SessionState.READY):
                self._retire_locked()

    def _submit(self, verb, key=None, text=None):
        self._controller_only()
        with self._cv:
            self._expire_locked()
            if (self._state is not SessionState.READY or self._pending is not None
                    or self._active is not None or self._reply is not None
                    or self._read_only and verb is not _Verb.READ):
                return None
            ticket = Ticket()
            self._pending = _Command(ticket, verb, key, text, monotonic_ns() + _COMMAND_NS)
            self._cv.notify_all()
            return ticket

    def create_conversation(self, title):
        return self._submit(_Verb.CREATE, text=_text(title, title=True))

    def read_conversation(self, conversation_id):
        return self._submit(_Verb.READ, key=_id(conversation_id))

    def save_message(self, conversation_id, text):
        return self._submit(_Verb.SAVE, key=_id(conversation_id), text=_text(text))

    def poll(self, ticket):
        """Observe once; never replay or convert a late write into a receipt."""
        self._controller_only()
        with self._cv:
            self._expire_locked()
            if self._state is not SessionState.READY:
                return None
            if self._reply is not None and self._reply.ticket is ticket:
                result, self._reply = self._reply, None
                return result
            now = monotonic_ns()
            if (self._pending is not None and self._pending.ticket is ticket
                    and now >= self._pending.expires):
                self._pending = None
                return Reply(ticket, ReplyOutcome.EXPIRED)
            if (self._active is not None and self._active.ticket is ticket
                    and not self._late_reported and now >= self._active.expires):
                self._late_reported = True
                if not self._admitted:
                    return Reply(ticket, ReplyOutcome.EXPIRED)
                self._read_only |= self._active.verb is not _Verb.READ
                return Reply(ticket, ReplyOutcome.UNCERTAIN)
            return None

    def _run(self):
        terminal = SessionState.UNAVAILABLE
        ready = False
        try:
            with self._cv:
                self._expire_locked()
                if self._state is not SessionState.STARTING:
                    terminal = SessionState.CLOSED
                    return
            with _new_private_workspace_owner(confirmed=True) as claim:
                if type(claim) is not _PrivateWorkspaceFirstOpen:
                    raise ValueError("invalid new-workspace ownership")
                with claim.open() as (app, verify):
                    with self._cv:
                        self._expire_locked()
                        if self._state is not SessionState.STARTING:
                            terminal = SessionState.CLOSED
                            return
                    # The private session needs the ordinary lifetime lease, not
                    # its task executor. Only the owner loop may accept commands.
                    with closing(Workbench(app, model=None, _defer_worker=True)) as work, closing(AssistantStore(app)) as store:
                        store._db.execute("PRAGMA busy_timeout=0")
                        if not work.owner.in_transaction:
                            raise ValueError("offline service lease missing")
                        verify()
                        with self._cv:
                            self._expire_locked()
                            if self._state is SessionState.STARTING:
                                self._state = SessionState.READY
                                self._deadline = monotonic_ns() + _SESSION_NS
                                ready = True
                        try:
                            if ready:
                                self._own_commands(store, verify)
                            terminal = SessionState.CLOSED
                        finally:
                            # Retract acceptance before unwinding any store,
                            # including after an identity or storage fault.
                            with self._cv:
                                if self._state is SessionState.READY:
                                    self._retire_locked()
        except BaseException:
            # A startup failure has no usable session. If one has already
            # been published, stop publishing results; teardown uncertain.
            terminal = SessionState.UNCERTAIN if ready else SessionState.UNAVAILABLE
        finally:
            with self._cv:
                self._pending = self._active = self._reply = None
                self._admitted = False
                self._state = terminal
                self._cv.notify_all()

    def _own_commands(self, store, verify):
        allowed = {}
        while True:
            with self._cv:
                self._expire_locked()
                if self._state is not SessionState.READY:
                    return
                if self._pending is None:
                    self._cv.wait(_SLICE)
                    continue
                command, self._pending = self._pending, None
                if monotonic_ns() >= command.expires:
                    self._reply = Reply(command.ticket, ReplyOutcome.EXPIRED)
                    continue
                self._active, self._admitted, self._late_reported = command, False, False
            verify()
            with self._cv:
                self._expire_locked()
                if self._state is not SessionState.READY:
                    return
                # The same lock arbitrates expiry observation, close, and
                # admission. Metadata recheck is not admission. After this
                # point close cannot promise a write was cancelled.
                self._admitted = not self._late_reported and monotonic_ns() < command.expires
                admitted = self._admitted
            if not admitted:
                outcome, value = ReplyOutcome.EXPIRED, None
            else:
                try:
                    outcome, value = _execute(store, allowed, command)
                except (ValueError, sqlite3.Error):
                    outcome = ReplyOutcome.REJECTED if command.verb is _Verb.READ else ReplyOutcome.UNCERTAIN
                    value = None
                verify()
            with self._cv:
                self._expire_locked()
                self._active, self._admitted = None, False
                if self._state is not SessionState.READY:
                    return
                if not self._late_reported:
                    if outcome is not ReplyOutcome.EXPIRED and monotonic_ns() >= command.expires:
                        outcome, value = ReplyOutcome.UNCERTAIN, None
                    if outcome is ReplyOutcome.UNCERTAIN and command.verb is not _Verb.READ:
                        self._read_only = True
                    self._reply = Reply(command.ticket, outcome, value)
                # _execute is called once at most and never replayed.
                # Once a write is uncertain, only exact readback is allowed.


def start_private_offline(*, confirmed=False):
    """Start a fresh internal session; call status/poll/close only on this thread."""
    if confirmed is not True:
        raise ValueError("explicit fresh workspace creation required")
    if os.name != "nt":
        raise ValueError("fresh private storage is only supported on Windows")
    return _PrivateOfflineSession(confirmed=True)
