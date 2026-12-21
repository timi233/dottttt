"""Dormant local-only inventory; no body reveal, installation, or restoration."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
import sqlite3

from windows_ordinary_backup import _BACKUP_NAME
from windows_ordinary_backup_chat_projection import _TITLE_CHARS, _capped, _id, _stamp, _text
from windows_ordinary_backup_preflight import (
    _BackupReader, _SelectedSnapshotBinding, _held_selected_snapshot, _local_vendor, _validated_image,
)


_PAGE = 16


@dataclass(frozen=True, slots=True, repr=False)
class _ChatCatalogRow:
    id: str
    title: str
    created_at: str
    message_count: int


@dataclass(frozen=True, slots=True, repr=False)
class _ChatCatalog:
    """One private page; its snapshot binding authenticates neither user nor backup."""
    rows: tuple[_ChatCatalogRow, ...]
    has_more: bool
    _binding: _SelectedSnapshotBinding


def _authorize_catalog(action, table, column, schema, context):
    if context is None:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and column in ("typeof", "length", "count"):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and schema == "main" and (
                (table == "assistant_threads" and column in ("ROWID", "rowid", "id", "title", "created_at"))
                or (table == "assistant_messages" and column == "thread_id")):
            return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _catalog_rows(db, in_budget):
    if db.execute("PRAGMA main.encoding").fetchone() != ("UTF-8",):
        raise ValueError("unsupported chat encoding")
    db.set_authorizer(_authorize_catalog)
    query = f"""
        SELECT rowid,{_capped('id', 32)},{_capped('title', 4 * _TITLE_CHARS)},{_capped('created_at', 32)}
        FROM main.assistant_threads ORDER BY rowid DESC LIMIT ?
    """
    previous, seen, rows = None, set(), []
    more = False
    for rowid, ident, title, created in db.execute(query, (_PAGE + 1,)):
        in_budget()
        if (type(rowid) is not int or rowid <= 0 or (previous is not None and rowid >= previous)
                or not _id(ident) or ident in seen or not _text(title, _TITLE_CHARS) or not _stamp(created)):
            raise ValueError("unsupported catalog row")
        if len(rows) == _PAGE:
            more = True
            break
        previous = rowid
        seen.add(ident)
        n, = db.execute("SELECT COUNT(*) FROM main.assistant_messages WHERE thread_id = ?", (ident,)).fetchone()
        if type(n) is not int or n < 0:
            raise ValueError("unsupported catalog count")
        rows.append(_ChatCatalogRow(ident, title, created, n))
    in_budget()
    return tuple(rows), more


def _catalog(api, vendor, leaf):
    with _held_selected_snapshot(api, vendor, leaf, bind=True) as (image, limit, binding):
        with _validated_image(image, limit) as db:
            rows, more = _catalog_rows(db, limit)
        result = _ChatCatalog(rows, more, binding)
    return result  # Helper validates and closes all held resources before release.


def catalog_selected_backup(leaf=None, *, confirmed=False):
    """Trusted in-process caller; explicitly select exactly one local backup."""
    if (confirmed is not True or os.name != "nt" or type(leaf) is not str
            or _BACKUP_NAME.fullmatch(leaf) is None):
        return None
    try:
        return _catalog(_BackupReader(), _local_vendor(), leaf)
    except (OSError, ValueError, sqlite3.Error, AttributeError, OverflowError):
        return None


@contextmanager
def _held_catalog_selection(api, vendor, catalog, thread_id, *, confirmed=False):
    """Future internal reveal seam only, neither a UI hook nor an authority."""
    if (confirmed is not True or type(catalog) is not _ChatCatalog
            or type(catalog._binding) is not _SelectedSnapshotBinding
            or not _id(thread_id) or not any(row.id == thread_id for row in catalog.rows)):
        raise ValueError("no exact catalog choice")
    expected = catalog._binding
    with _held_selected_snapshot(api, vendor, expected.leaf, bind=True) as (image, limit, actual):
        if actual != expected:
            raise ValueError("selected backup changed")
        yield image, limit  # Future caller must revalidate, then wait for this scope to close.
