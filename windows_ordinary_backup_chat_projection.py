"""Dormant, trusted local chat projection; no archive file or app workspace."""
from dataclasses import dataclass
from datetime import datetime
import os
import re
import sqlite3

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_preflight import (
    _BackupReader, _held_selected_image, _local_vendor, _validated_image,
)


_ID = re.compile(r"[a-f0-9]{32}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00")
_MAX_THREADS = 16
_MAX_MESSAGES = 2048
_MAX_TEXT_BYTES = 2 * 1024 * 1024  # Cumulative UTF-8 payload, including metadata.
_MESSAGE_CHARS = 32768
_TITLE_CHARS = 256
_FIELDS = {
    "assistant_threads": {"rowid", "id", "title", "created_at"},
    "assistant_messages": {"rowid", "id", "thread_id", "role", "text", "created_at"},
}


@dataclass(frozen=True, slots=True, repr=False)
class _ChatThread:
    rowid: int
    id: str
    title: str
    created_at: str


@dataclass(frozen=True, slots=True, repr=False)
class _ChatMessage:
    rowid: int
    id: str
    thread_id: str
    role: str
    text: str
    created_at: str


@dataclass(frozen=True, slots=True, repr=False)
class _ChatProjection:
    """Passive literal rows in ascending rowid order, never a permission or route."""
    threads: tuple[_ChatThread, ...]
    messages: tuple[_ChatMessage, ...]


def _id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _selected_ids(thread_ids):
    return (type(thread_ids) is tuple and 1 <= len(thread_ids) <= _MAX_THREADS
            and all(_id(value) for value in thread_ids) and len(set(thread_ids)) == len(thread_ids))


def _stamp(value):
    if type(value) is not str or _UTC.fullmatch(value) is None:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _text(value, chars):
    return type(value) is str and 0 < len(value) <= chars and "\0" not in value and bool(value.strip())


def _authorize(action, first, second, schema, context):
    if context is None:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and second in ("typeof", "length"):
            return sqlite3.SQLITE_OK
        if (action == sqlite3.SQLITE_READ and schema == "main" and first in _FIELDS
                and second and second.lower() in _FIELDS[first]):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _capped(column, max_bytes):
    # Private DDL constants only. An oversized/incorrectly typed value becomes
    # NULL on the SQLite side, never a Python-sized copy of the source value.
    return (f"CASE WHEN typeof({column})='text' AND length(CAST({column} AS BLOB))<={max_bytes} "
            f"THEN {column} END")


def _project_rows(db, thread_ids, check_time):
    """Consume a validated in-memory connection, never a pathname or a grant."""
    check_time()
    if db.execute("PRAGMA main.encoding").fetchone() != ("UTF-8",):
        raise ValueError("unsupported chat encoding")
    db.set_authorizer(_authorize)

    budget = _MAX_TEXT_BYTES

    def charge(strings):
        nonlocal budget
        budget -= sum(len(value.encode("utf-8")) for value in strings)
        if budget < 0:
            raise ValueError("chat projection byte budget ended")

    placeholders = ",".join("?" for _ in thread_ids)
    thread_query = f"""
        SELECT rowid,{_capped('id', 32)},{_capped('title', 4 * _TITLE_CHARS)},{_capped('created_at', 32)}
        FROM main.assistant_threads NOT INDEXED WHERE id IN ({placeholders}) ORDER BY rowid
    """
    threads = []
    for rowid, ident, title, created in db.execute(thread_query, thread_ids):
        check_time()
        if (type(rowid) is not int or rowid <= 0 or not _id(ident) or not _text(title, _TITLE_CHARS)
                or not _stamp(created)):
            raise ValueError("unsupported chat thread")
        charge((ident, title, created))
        threads.append(_ChatThread(rowid, ident, title, created))

    selected = frozenset(thread_ids)
    if len(threads) != len(selected) or {thread.id for thread in threads} != selected:
        raise ValueError("requested chats not present")

    message_query = f"""
        SELECT rowid,{_capped('id', 32)},{_capped('thread_id', 32)},{_capped('role', 9)},
               {_capped('text', 4 * _MESSAGE_CHARS)},{_capped('created_at', 32)}
        FROM main.assistant_messages NOT INDEXED WHERE thread_id IN ({placeholders}) ORDER BY rowid LIMIT ?
    """
    messages = []
    for rowid, ident, thread, role, text, created in db.execute(message_query, (*thread_ids, _MAX_MESSAGES + 1)):
        check_time()
        if len(messages) == _MAX_MESSAGES:
            raise ValueError("chat projection message budget ended")
        if (type(rowid) is not int or rowid <= 0 or not _id(ident) or not _id(thread)
                or thread not in selected or role not in ("user", "assistant")
                or not _text(text, _MESSAGE_CHARS) or not _stamp(created)):
            raise ValueError("unsupported chat message")
        charge((ident, thread, role, text, created))
        messages.append(_ChatMessage(rowid, ident, thread, role, text, created))
    check_time()
    return _ChatProjection(tuple(threads), tuple(messages))


def project_selected_ordinary_backup_chats(leaf=None, thread_ids=None, *, confirmed=False):
    """Trusted native caller only. Exact selected IDs, no discovery or fallback.

    The returned passive data stays in process. This is not an export, recovery
    to disk, general app database, proof of authorship, or transferable grant.
    The separate summary-only inspector is still the only redacted interface.
    """
    if (confirmed is not True or os.name != "nt" or type(leaf) is not str
            or _BACKUP_NAME.fullmatch(leaf) is None or not _selected_ids(thread_ids)):
        return None
    try:
        with _held_selected_image(_BackupReader(), _local_vendor(), leaf) as (image, limit):
            with _validated_image(image, limit) as db:
                result = _project_rows(db, thread_ids, limit)
        # Closing the memory DB and final native-review/close must both succeed
        # before any literal row reaches this trusted in-process caller.
        return result
    except (OSError, ValueError, sqlite3.Error, AttributeError, OverflowError):
        return None
