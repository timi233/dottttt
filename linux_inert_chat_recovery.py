"""Internal Linux candidate: selected cold-backup text into one new INERT workspace.

Not an app route, launcher, JSON-file import or continuation of the original chat.
This opt-in source may contain native turn origins; the ordinary cold-backup
guard still refuses them. No origin row is projected. Only
title + ordered literal user/assistant text crosses to the private staging DB;
no original IDs, timestamps, rows in assistant_messages, or authority are copied.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import sqlite3
import sys

from inert_history_store import new_inert_history_staging, read_inert_history, save_inert_history
import linux_recover_chat as cold
from ordinary_history_archive import _destination, _file, _fs, _not_in_use, encode_history
from mobile_windows_app_preflight import _clean_header
from windows_ordinary_backup import _LEGACY_MUST_BE_EMPTY, _MAX_BYTES
from windows_ordinary_backup_schema import V1, V2, V4
from windows_ordinary_backup_chat_catalog import _ChatCatalogRow, _catalog_rows
from windows_ordinary_backup_chat_projection import _id, _project_rows


@dataclass(frozen=True, slots=True, repr=False)
class _InertSelection:
    source: Path
    target: Path
    binding: tuple
    rows: tuple
    more: bool


@contextmanager
def _source_image(source, target):
    # Never accept remote mounts, a different destination parent or an active
    # application DB held by this process. Linux's close of a second regular fd
    # to a live SQLite file can release POSIX locks (even for a read-only open).
    with _destination(source) as (src, name, src_ok, mount), _destination(target) as (dst, _, dst_ok, _):
        info = os.stat(name, dir_fd=src, follow_symlinks=False)
        cold._require(_file(info, links=1))
        _not_in_use(info)
        # The directory's mount alone cannot rule out a file bind-mount. Pin
        # the exact regular leaf and match the actual image reader's receipt.
        pin = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=src)
        try:
            cold._require(cold._stamp(os.fstat(pin)) == cold._stamp(info) and _fs(pin) == mount)
            _not_in_use(info, except_fd=pin)
            with cold._image(source, target) as (image, binding, check, review):
                cold._require(binding[:3] == (cold._identity(os.fstat(src)), cold._identity(os.fstat(dst)),
                                              cold._stamp(info)))
                def current():
                    src_ok()
                    dst_ok()
                    cold._require(cold._stamp(os.fstat(pin)) == binding[2])
                    review()
                current()
                # Preserve the first four legacy fields for _save's parent
                # witness; also bind the *chosen destination name* for replay.
                yield image, (*binding, os.fspath(source), os.fspath(target)), check, current
                current()
        finally:
            os.close(pin)


@contextmanager
def _source_db(image, check):
    # Private, read-only candidate parser. The shared backup validator and
    # both installed restore paths remain unmodified; there is no permissive
    # fallback and no source pathname is passed to SQLite. The one difference
    # for V3 is that native origins may EXIST; none of their values are read.
    cold._require(100 <= len(image) <= _MAX_BYTES and _clean_header(image[:100]))
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.deserialize(image)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 64 * 1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_BYTES)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        def progress():
            try:
                check()
            except TimeoutError:
                return 1
            return 0
        db.set_progress_handler(progress, 1000)
        check()
        cold._require(db.execute("PRAGMA database_list").fetchall() == [(0, "main", "")]
                      and db.execute("PRAGMA temp_store").fetchone() == (2,)
                      and db.execute("PRAGMA trusted_schema").fetchone() == (0,)
                      and db.execute("PRAGMA query_only").fetchone() == (1,)
                      and db.execute("PRAGMA main.encoding").fetchone() == ("UTF-8",)
                      and db.execute("PRAGMA page_size").fetchone()[0] *
                      db.execute("PRAGMA page_count").fetchone()[0] == len(image)
                      and db.execute("PRAGMA main.user_version").fetchone() == (0,)
                      and db.execute("PRAGMA main.application_id").fetchone() == (0,)
                      and cold._schema(db) in (V1, V2, cold.V3, V4))
        cold._require(all(db.execute(f'SELECT 1 FROM main."{name}" LIMIT 1').fetchone() is None
                          for name in _LEGACY_MUST_BE_EMPTY)
                      and db.execute("PRAGMA main.integrity_check(1)").fetchone() == ("ok",)
                      and db.execute("PRAGMA main.foreign_key_check").fetchone() is None)
        yield db
        check()


def inspect_inert(source, target):
    """Trusted caller's explicitly selected cold copy/new target; catalog only."""
    source, target = cold._paths(source, target)
    with _source_image(source, target) as (image, binding, check, _):
        with _source_db(image, check) as db:
            rows, more = _catalog_rows(db, check)
    return _InertSelection(source, target, binding, rows, more)


def _new_image(title, messages, check):
    # Use exclusively our reviewed schema, never take executable DDL from the
    # source. Serialize only after the store atomically commits its own slot.
    payload = encode_history(title, messages)
    with closing(new_inert_history_staging()) as db:
        check()
        save_inert_history(db, payload, confirmed=True)
        check()
        result = db.serialize()
    # Do not relax _validated_image() to accept this deliberately distinct
    # schema. Independently reopen *the serialized output* in RAM for audit.
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as verify:
        verify.execute("PRAGMA temp_store=MEMORY")
        verify.execute("PRAGMA trusted_schema=OFF")
        verify.execute("PRAGMA foreign_keys=ON")
        verify.execute("PRAGMA query_only=ON")
        verify.deserialize(result)
        cold._require(read_inert_history(verify) == (title, messages)
                      and verify.execute("PRAGMA integrity_check(1)").fetchall() == [("ok",)]
                      and verify.execute("PRAGMA foreign_key_check").fetchone() is None)
        for typ, table, _, _ in cold.V3:
            if typ == "table":
                cold._require(verify.execute(f'SELECT 1 FROM main."{table}" LIMIT 1').fetchone() is None)
    check()
    return result


def recover_inert(plan, ident, *, confirmed=False):
    """Explicit internal opt-in. False means not verified; never retry or auto-open.

    Uses the same owner's single-file source/new-directory selection as the Linux
    wizard, but *not* that wizard's live-message continuation. A second invocation
    cannot modify or replace a published destination. On ambiguous publication a
    private stage or target can remain; no uncertain path is deleted.
    """
    if (sys.platform != "linux" or confirmed is not True or type(plan) is not _InertSelection
            or not _id(ident) or type(plan.rows) is not tuple or len(plan.rows) > 16
            or any(type(r) is not _ChatCatalogRow for r in plan.rows)
            or sum(r.id == ident for r in plan.rows) != 1):
        return False
    try:
        source, target = cold._paths(plan.source, plan.target)
        with _source_image(source, target) as (image, binding, check, current):
            cold._require(binding == plan.binding)
            with _source_db(image, check) as db:
                catalog, more = _catalog_rows(db, check)
                cold._require((catalog, more) == (plan.rows, plan.more))
                db.set_authorizer(None)  # Change scope to exact selected-row authorizer.
                rows = _project_rows(db, (ident,), check)
                (t,) = rows.threads
                (row,) = (r for r in catalog if r.id == ident)
                cold._require((t.id, t.title, t.created_at, len(rows.messages)) ==
                              (row.id, row.title, row.created_at, row.message_count))
                messages = tuple((m.role, m.text) for m in rows.messages)
            current()
            output = _new_image(t.title, messages, check)
            current()
            cold._save(plan, output, current)
            current()
    except cold._ERRORS:
        return False
    return True
