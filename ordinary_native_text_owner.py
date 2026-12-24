"""One explicitly approved, current-only ordinary native chat turn; no HTTP authority.

NativeWorkspacePin is made by the foreground launcher around AssistantStore's
open, not reconstructed later from the pathname. Its DB fd is released only
after the launcher's SQLite connections have closed (POSIX record locks).
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import stat
import sys
from threading import Lock, Timer, current_thread, main_thread
from time import monotonic
from uuid import uuid4

from assistant_store import AssistantStore, existing_thread_stamp
from desktop_local_model_settings import preview_model_setting
from mobile_loopback_text_provider import LocalMobileTextUnavailable, _read_body, _reply


SYSTEM_TEXT = ("以用户当前的语言简洁回答这条消息。你只能生成文本，不能执行操作、访问附件、"
               "查看历史或读取记忆；不要声称已执行这些操作。")
_PATH = "/v1/chat/completions"
_HOST = "127.0.0.1"
_TIMEOUT = 20
_EXPIRES = 90


def _private(info, folder):
    return (info.st_ino != 0 and info.st_uid == os.geteuid() and not info.st_mode & 0o077
            and (stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


class NativeArchiveAnchorRefused(ValueError):
    """No directory lease admitted. This is before a child consumes it."""


class NativeArchiveAnchorLost(RuntimeError):
    """Lease failed its exit proof; a consumer's publication is unconfirmed."""


class NativeWorkspacePin:
    def __init__(self, db):
        self.path = Path(db)
        self._origin = self.path
        self._lock, self._dir, self._file = Lock(), None, None
        self._retired = False
        if (sys.platform not in ("linux", "darwin") or not self.path.is_absolute()
                or self.path.resolve(strict=True) != self.path or not _private(self.path.parent.lstat(), True)
                or not _private(self.path.lstat(), False)):
            raise ValueError("无法核对本机私有工作区。")
        try:
            self._dir = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            self._file = os.open(self.path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=self._dir)
            if not self.current():
                raise ValueError("本机工作区已变化。")
        except BaseException:
            self.close()
            raise

    def _current_locked(self):
        try:
            if not self._retired and self.path == self._origin:
                entries = ((self._dir, self._origin.parent, True), (self._file, self._origin, False))
                if self._origin.resolve(strict=True) == self._origin and all(
                        fd is not None and _private(held := os.fstat(fd), folder)
                        and _private(actual := path.lstat(), folder) and os.path.samestat(held, actual)
                        for fd, path, folder in entries):
                    return True
        except (OSError, RuntimeError, ValueError):
            pass
        self._retired = True  # Never revive a witnessed replacement.
        return False

    def current(self):
        with self._lock:
            return self._current_locked()

    @contextmanager
    def archive_anchor_lease(self):
        """Candidate-only synchronous directory borrowing from the foreground pin.

        The trusted consumer gets (directory dup, fixed original absolute
        parent). Hold the pin's existing lock for the entire *bounded* child
        operation, including its wait/termination, so close cannot race use.
        No callbacks, UI waits, reentry to pin methods or child surviving the
        context. Only this context owns/closes the dup. No opening, duplicate
        or closure of any DB descriptor. This is NOT authorization; even
        matching Unix directory identity/mode does not prove APFS/ACL, selected
        child directory, or publication. Native helper and user review still
        required. No existing product call site depends on this candidate.
        """
        if not self._lock.acquire(blocking=False):
            raise NativeArchiveAnchorRefused("本机工作区正忙，未借出归档目录。")
        fd = None
        identity = None
        admitted = False
        try:
            if not self._current_locked() or not os.geteuid() or os.geteuid() != os.getuid():
                raise NativeArchiveAnchorRefused("无法核对本机私有归档目录。")
            try:
                info = os.fstat(self._dir)
                if not _private(info, True) or stat.S_IMODE(info.st_mode) != 0o700:
                    raise NativeArchiveAnchorRefused("归档工作区必须是私有目录。")
                # Only duplicate the *directory*, never the held SQLite inode.
                # On Unix Python's dup is non-inheritable; pass explicitly to
                # a reviewed child, never permit ambient inheritance.
                identity = info
                fd = os.dup(self._dir)
                duplicate = os.fstat(fd)
                if (fd < 3 or not os.path.samestat(identity, duplicate)
                        or not _private(duplicate, True) or os.get_inheritable(fd)
                        or stat.S_IMODE(duplicate.st_mode) != 0o700
                        or not self._current_locked()):
                    raise NativeArchiveAnchorRefused("归档工作区在借出时未通过核验。")
            except OSError as exc:
                raise NativeArchiveAnchorRefused("无法持有本机私有归档目录。") from exc
            admitted = True
            yield fd, str(self._origin.parent)
        finally:
            try:
                # Defensive: if faulty internal code substituted the leased
                # number, do not close a potentially unrelated SQLite fd.
                same = still_private = False
                if fd is not None and identity is not None:
                    try:
                        actual = os.fstat(fd)
                        same = stat.S_ISDIR(actual.st_mode) and os.path.samestat(identity, actual)
                        still_private = (same and _private(actual, True)
                                         and stat.S_IMODE(actual.st_mode) == 0o700
                                         and not os.get_inheritable(fd))
                    except OSError:
                        pass
                valid = admitted and same and self._current_locked() and still_private
                if same:
                    try:
                        os.close(fd)
                    except OSError:
                        valid = False
                if admitted and not valid:
                    self._retired = True
                    raise NativeArchiveAnchorLost("归档目录在借用期间变化，不能确认发布结果。")
            finally:
                self._lock.release()

    def close(self):
        with self._lock:
            self._retired = True
            for attr in ("_file", "_dir"):
                fd = getattr(self, attr)
                setattr(self, attr, None)
                if fd is not None:
                    os.close(fd)


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class NativeTextOffer:
    thread_id: str
    operation: str
    selection_epoch: int
    text: str
    model: str
    port: int
    _once: object = field(default_factory=Lock, init=False)

    @property
    def text_sha256(self):
        return sha256(self.text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class NativeTextResult:
    state: str
    operation: str


def _halt(sock):
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class NativeTextOwner:
    def __init__(self, db, store, *, service_port, alive):
        self._pin = getattr(store, "_ordinary_native_text_pin", None)
        if (current_thread() is not main_thread() or type(store) is not AssistantStore
                or type(self._pin) is not NativeWorkspacePin or self._pin.path != Path(db)
                or type(service_port) is not int or not 1 <= service_port <= 65535 or not callable(alive)):
            raise ValueError("无法核对本次桌面服务。")
        self._store, self._alive, self._port = store, alive, service_port
        self._secret, self._generation = secrets.token_bytes(32), 0
        self._lock = Lock()
        self._closed = self._approved = False
        self._offer = self._stamp = self._binding = self._sock = self._delivery = None
        self._transport = Lock()
        self._expiry = 0
        if not self._profile():
            raise ValueError("本次桌面服务不可用。")

    def _profile(self):
        try:
            return (not self._closed and self._alive() is True
                    and getattr(self._store, "_ordinary_native_text_pin", None) is self._pin
                    and self._pin.current())
        except (OSError, ValueError, RuntimeError, AttributeError):
            return False

    # Same process-local order throughout: store first, then private owner lock.
    # Do not wait for a competing SQLite connection, or hold either lock while
    # connecting/reading a provider. Only the one nonblocking send is in scope.
    @contextmanager
    def _short_store(self):
        if not self._store._lock.acquire(timeout=.05):
            raise ValueError("工作区忙，请稍后重试。")
        try:
            if not self._profile():
                raise ValueError("本机工作区已关闭或变化。")
            conn = self._store._db
            previous = int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
            try:
                conn.execute("PRAGMA busy_timeout=0")
                yield
            finally:
                conn.execute(f"PRAGMA busy_timeout={previous}")
        finally:
            self._store._lock.release()

    def _retire(self):
        self._generation += 1
        self._approved = False
        self._offer = self._binding = self._stamp = None

    def invalidate(self):
        with self._lock:
            self._retire()

    def close(self):
        with self._lock:
            self._closed = True
            self._retire()
            self._delivery = None
            _halt(self._sock)

    def _seal(self, offer, stamp):
        scope = [self._generation, offer.selection_epoch, offer.thread_id, offer.operation, stamp.hex(),
                 offer.text_sha256, offer.model, offer.port]
        return sha256(self._secret + json.dumps(scope, ensure_ascii=True, separators=(",", ":")).encode()).digest()

    def _current(self, offer):
        return (self._offer is offer and self._profile() and monotonic() < self._expiry
                and self._binding == self._seal(offer, self._stamp))

    def prepare(self, thread_id, selection_epoch, text, model, port):
        if current_thread() is not main_thread():
            raise ValueError("只能从当前桌面窗口确认。")
        self.invalidate()  # Even an invalid new choice retires the previous one.
        if (type(thread_id) is not str or re.fullmatch("[0-9a-f]{32}", thread_id) is None
                or type(selection_epoch) is not int or not 0 <= selection_epoch < 2**63
                or type(text) is not str or not text.strip() or len(text) > 8000 or "\0" in text
                or type(port) not in (int, str)):
            raise ValueError("请输入本条文字和有效本机模型设置。")
        try:
            text.encode("utf-8", "strict")
        except UnicodeError:
            raise ValueError("这条文字无法完整发送。") from None
        setting = preview_model_setting(enabled=True, name=model, port=str(port), assistant_port=self._port)
        with self._short_store(), self._lock:
            if not self._profile():
                raise ValueError("本机工作区已变化。")
            # Only this row's identity; never read its title, messages or notes.
            row = self._store._db.execute("SELECT rowid,created_at FROM assistant_threads WHERE id=?",
                                          (thread_id,)).fetchone()
            stamp = existing_thread_stamp(thread_id, *row) if row is not None else None
            if stamp is None:
                raise ValueError("请选择当前工作区已有的会话。")
            offer = NativeTextOffer(thread_id, str(uuid4()), selection_epoch, text, setting.name, setting.port)
            self._stamp, self._offer = stamp, offer
            self._binding, self._expiry = self._seal(offer, stamp), monotonic() + _EXPIRES
            return offer

    def approve(self, offer):
        with self._lock:
            if (current_thread() is not main_thread() or type(offer) is not NativeTextOffer
                    or self._approved or not self._current(offer)):
                return False
            self._approved = True
            return True

    def run(self, offer):
        if type(offer) is not NativeTextOffer:
            return NativeTextResult("not_authorized", "")
        def result(state):
            return NativeTextResult(state, offer.operation)
        with self._lock:
            if offer._once.locked():
                return result("already_used")
            if not self._approved or not self._current(offer):
                return result("not_authorized")
            offer._once.acquire(False)
            if not self._transport.acquire(False):
                return result("unavailable")
            stamp, binding = self._stamp, self._binding
        args = (offer.thread_id, offer.operation)
        body = json.dumps({"model": offer.model, "stream": False, "max_tokens": 1536,
                           "messages": [{"role": "system", "content": SYSTEM_TEXT},
                                        {"role": "user", "content": offer.text}]},
                          ensure_ascii=False, separators=(",", ":")).encode()
        wire = (f"POST {_PATH} HTTP/1.1\r\nHost: {_HOST}:{offer.port}\r\n"
                f"Content-Type: application/json\r\nAccept: application/json\r\n"
                f"Connection: close\r\nContent-Length: {len(body)}\r\n\r\n").encode("ascii") + body
        admitted, attempt, timer, sock = False, None, None, None
        delivery = object()  # Only this dispatched turn may commit its ordinary reply.
        deadline = monotonic() + _TIMEOUT
        try:
            with closing(http.client.HTTPConnection(_HOST, offer.port, timeout=_TIMEOUT)) as conn:
                conn.connect()  # State may change during TCP setup; no HTTP bytes yet.
                sock = conn.sock
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return result("unavailable")
                timer = Timer(remaining, _halt, (sock,))
                timer.daemon = True
                timer.start()
                sock.setblocking(False)
                with self._short_store(), self._lock:
                    if not self._current(offer) or not self._approved or monotonic() >= deadline:
                        return result("not_authorized")
                    # The writer must check this same row inside each transaction.
                    with self._store._expect_existing_mobile_thread(offer.thread_id, stamp):
                        started = self._store.begin_native_model_turn(*args, offer.text, origin_binding=binding)
                        if started["created"] is not True:
                            return result("already_used")
                        admitted = True
                        claim = self._store.claim_native_model_turn(*args, origin_binding=binding)
                        attempt = claim["attempt_id"]
                    if not attempt or not self._current(offer) or monotonic() >= deadline:
                        raise ValueError("not admitted to write")
                    self._sock = sock
                    # One nonblocking syscall while retirement is serialized, no
                    # retry of a partial HTTP write, no UI lock over a response.
                    if sock.send(wire) != len(wire):
                        raise OSError("partial request")
                    self._delivery = delivery
                    # Input changes revoke only a not-yet-sent request. A
                    # complete write already belongs to this exact original
                    # thread and attempt; switching views does not redirect it.
                    self._retire()
                sock.settimeout(max(.001, deadline - monotonic()))
                with closing(http.client.HTTPResponse(sock, method="POST")) as response:
                    response.begin()
                    raw = _read_body(response)
                reply = _reply(raw)
                envelope = json.loads(raw)
                reported = envelope.get("model", offer.model)
                choice = envelope["choices"][0]
                message = choice["message"]
                if (type(reported) is not str or reported != offer.model or "delta" in choice
                        or any(message.get(k) not in (None, "") for k in ("reasoning", "reasoning_content"))):
                    raise ValueError("model label mismatch")
                with self._short_store(), self._lock:
                    if self._delivery is not delivery or not self._profile() or monotonic() >= deadline:
                        raise ValueError("native turn retired")
                    with self._store._expect_existing_mobile_thread(offer.thread_id, stamp):
                        ack = self._store.complete_native_model_turn(*args, attempt, reply, origin_binding=binding)
                    return result("complete" if ack["state"] == "complete" else "unknown")
        except (OSError, ValueError, sqlite3.Error, http.client.HTTPException, LocalMobileTextUnavailable,
                RecursionError, KeyError, TypeError):
            if attempt:
                try:
                    with self._short_store(), self._lock:
                        # Never reopen a database by path, or write to a changed profile.
                        if self._profile():
                            with self._store._expect_existing_mobile_thread(offer.thread_id, stamp):
                                self._store.fail_native_model_turn(*args, attempt, origin_binding=binding, unknown=True)
                except (ValueError, OSError, sqlite3.Error):
                    pass  # Original lease ages into read-only unknown.
            with self._lock:
                return result("unknown" if admitted else "unavailable" if self._current(offer) else "not_authorized")
        finally:
            if timer is not None:
                timer.cancel()
            with self._lock:
                if self._sock is sock:
                    self._sock = None
                if self._delivery is delivery:
                    self._delivery = None
                if self._offer is offer:
                    self._retire()
            self._transport.release()
