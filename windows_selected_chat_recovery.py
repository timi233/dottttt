"""Opt-in native-source candidate: recover ONE selected chat to a NEW workspace.

Only the separately invoked Windows source wizard calls this from UI; neither the
installed launcher nor HTTP or scheduler routes call it. It is not a whole-profile
restore or an assertion of cold-start custody. Only the explicit
catalog selection's literal thread/message rows enter the freshly built schema.
"""
from contextlib import closing, contextmanager
from enum import Enum, auto
import os
import re
import sqlite3
from time import monotonic
from uuid import uuid4

from mobile_windows_private_workspace import (
    _NativeCreation, _held_creation_parent, _held_vendor, _local_vendor,
)
from windows_ordinary_backup import _COPY_SECONDS, _MAX_BYTES, _TABLES, _schema
from windows_ordinary_backup_chat_catalog import _confirmed_catalog_row, project_catalog_selection
from windows_ordinary_backup_chat_projection import _project_rows
from windows_ordinary_backup_schema import V3
from windows_ordinary_fresh_storage import _absent, _complete_primary, _held_pair, _ordinary_stores


_TARGET = re.compile(r"recovered-[a-z0-9][a-z0-9-]{0,39}")
_CHAT = {"assistant_threads", "assistant_messages"}


class ChatRecovery(Enum):
    NOT_CONFIRMED = auto()
    COPIED_ONE_CHAT = auto()


@contextmanager
def _matching_parents(api, vendor, binding):
    options = dict(checked_close=True, include_parent_handle=True, create_right=4)
    with _held_creation_parent(api, vendor.parent, **options) as anchor, \
            _held_vendor(api, vendor, **options) as parent:
        def review():
            anchor[2]()
            parent[2]()
            if (anchor[:2] != parent[:2] or parent[0] != binding.sid
                    or api.identity(anchor[3]) != binding.known_folder
                    or api.identity(parent[3]) != binding.vendor):
                raise ValueError("destination does not share selected profile")

        review()
        yield parent[0], parent[1], review
        review()


def _empty(db, tables):
    # Only fixed application names are ever supplied, never text from the backup.
    return all(db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone() is None
               for table in tables)


def _bound_sql(db, check):
    def progress():
        try:
            check()
        except TimeoutError:
            return 1
        return 0
    db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 64 * 1024)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BYTES)
    db.set_progress_handler(progress, 1000)
    check()


def _populate(path, rows, review, check):
    review(clean=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", timeout=0, uri=True,
                                 isolation_level=None)) as db:
        _bound_sql(db, check)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if (_schema(db) != V3 or not _empty(db, _TABLES)
                or db.execute("PRAGMA main.journal_mode").fetchone() != ("delete",)):
            raise ValueError("destination is not the new blank workspace")
        (t,) = rows.threads
        db.execute("INSERT INTO assistant_threads(rowid,id,title,created_at) VALUES(?,?,?,?)",
                   (t.rowid, t.id, t.title, t.created_at))
        db.executemany("INSERT INTO assistant_messages(rowid,id,thread_id,role,text,created_at) "
                       "VALUES(?,?,?,?,?,?)", ((m.rowid, m.id, m.thread_id, m.role, m.text, m.created_at)
                                               for m in rows.messages))
        check()
        review()
        db.commit()
    review(clean=True)


def _verify(path, rows, review, check):
    check()
    review(clean=True)
    if not 100 <= path.stat().st_size <= _MAX_BYTES:
        raise ValueError("unexpected destination size")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", timeout=0, uri=True,
                                 isolation_level=None)) as db:
        _bound_sql(db, check)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if (_schema(db) != V3 or not _empty(db, _TABLES - _CHAT)
                or db.execute("SELECT COUNT(*) FROM assistant_threads").fetchone() != (1,)
                or db.execute("SELECT COUNT(*) FROM assistant_messages").fetchone() != (len(rows.messages),)
                or db.execute("PRAGMA main.integrity_check(1)").fetchone() != ("ok",)
                or db.execute("PRAGMA main.foreign_key_check").fetchone() is not None
                or _project_rows(db, (rows.threads[0].id,), check) != rows):
            raise ValueError("selected chat not verified in new workspace")
    review(clean=True)
    check()


def recover_selected_chat(catalog, thread_id, new_leaf, *,
                          confirm_chat=False, confirm_new_workspace=False):
    """Trusted native caller only; user confirms exact chat AND named fresh destination.

    NOT_CONFIRMED can include an unpublished private stage, or a published
    target whose post-move checks failed. Never retry or remove either. A
    success is a checked local copy at that instant, not a permission to start,
    open, attach, replace, or authenticate the workspace in another process.
    """
    refused = ChatRecovery.NOT_CONFIRMED
    if (os.name != "nt" or confirm_new_workspace is not True or type(new_leaf) is not str
            or _TARGET.fullmatch(new_leaf) is None
            or _confirmed_catalog_row(catalog, thread_id, confirm_chat) is None):
        return refused
    try:
        vendor, api = _local_vendor(), _NativeCreation()
        target = vendor / new_leaf
        with _matching_parents(api, vendor, catalog._binding) as owner:
            if not _absent(target):
                return refused
            rows = project_catalog_selection(catalog, thread_id, confirmed=True)
            if rows is None:
                return refused  # Includes failures during final source validation/close.
            deadline = monotonic() + _COPY_SECONDS

            def check():
                if monotonic() >= deadline:
                    raise TimeoutError("fresh chat recovery budget ended")

            stage = vendor / (".chat-recovery-unpublished-" + uuid4().hex)
            with _held_pair(api, stage, owner) as (db_path, review, identities):
                with _ordinary_stores(db_path, review):
                    pass  # Fresh local schema only; Workbench worker remains deferred.
                _populate(db_path, rows, review, check)
                _verify(db_path, rows, review, check)
                _complete_primary(api, db_path, identities[2])
            owner[2]()
            check()
            api.publish(str(stage), str(target))  # Same parent; no replacement.
            with _held_pair(api, target, owner, expected=identities) as (db_path, review, _):
                _complete_primary(api, db_path, identities[2])
                _verify(db_path, rows, review, check)
        return ChatRecovery.COPIED_ONE_CHAT
    except (OSError, ValueError, RuntimeError, sqlite3.Error, AttributeError, OverflowError):
        return refused
