"""Dormant snapshot of a drained fresh ordinary Windows main database only."""
from contextlib import ExitStack, closing, contextmanager
import re
import sqlite3
from time import monotonic
from uuid import uuid4

from mobile_windows_app_preflight import _absent_app_sidecars, _clean_header, _reviewed_path
from mobile_windows_private_acl import _local_shape, _private_sddl
from mobile_windows_private_workspace import _APP, _LEASE, _checked_close

_MAX_BYTES = 64 * 1024 * 1024
_COPY_SECONDS = 3
_BACKUP_NAME = re.compile(r"backup-[a-z0-9][a-z0-9-]{0,39}\Z")
# Only the ordinary fresh store's audited tables. These schemas may contain
# local history/receipts, not reusable service, connector or phone authority.
_TABLES = frozenset("""
assistant_alerts assistant_drafts assistant_followups assistant_local_proposals
assistant_memory assistant_messages assistant_mobile_turn_origins assistant_native_turn_origins assistant_reminder_cancellations
assistant_reminders assistant_task_alerts assistant_threads assistant_turn_operations
batches files local_markdown_actions native_attachment_reservations outbox
workbench_chat_batch_requests workbench_chat_task_links workbench_chronology_format
workbench_feishu_jobs workbench_mobile_literal_results workbench_tasks
workbench_word_check_receipts workbench_word_checks workbench_word_pairs
""".split())
_LEGACY_MUST_BE_EMPTY = ("assistant_mobile_turn_origins", "native_attachment_reservations",
                  "local_markdown_actions", "workbench_feishu_jobs")
_MUST_BE_EMPTY = (*_LEGACY_MUST_BE_EMPTY, "assistant_native_turn_origins")


def _backup_leaf(name):
    if type(name) is not str or _BACKUP_NAME.fullmatch(name) is None:
        raise ValueError("expected an explicit local backup folder name")
    return name


def _schema(db):
    rows = db.execute("SELECT type,name,tbl_name,sql FROM main.sqlite_schema "
                      "ORDER BY type,name LIMIT 129").fetchall()
    return tuple(tuple(row) for row in rows)


@contextmanager
def _one_private_file(api, folder, owner, *, expected=None):
    sid, volume, review_parent = owner
    path = folder / _APP
    review_parent()
    if expected is None:
        api.create_directory(str(folder), sid)  # No adopt-on-exists.
    with ExitStack() as handles:
        directory = api.open_directory(str(folder), read_acl=True)
        handles.callback(_checked_close, api, directory)

        def verify(handle, name, *, is_dir):
            _reviewed_path(api, handle, str(name), directory=is_dir)
            identity = api.identity(handle)
            if (identity[0] != volume
                    or not _private_sddl(api.sddl(handle), sid, directory=is_dir)):
                raise ValueError("backup folder or file is not private")
            return identity

        folder_id = verify(directory, folder, is_dir=True)
        if expected is None and any(folder.iterdir()):
            raise ValueError("new backup folder is not empty")
        child = api.create_file(str(path), sid) if expected is None else api.open_app(str(path))
        handles.callback(_checked_close, api, child)
        ids = folder_id, verify(child, path, is_dir=False)
        if ids[0] == ids[1] or expected is not None and ids != expected:
            raise ValueError("backup identity changed")

        def review(*, complete=False):
            review_parent()
            if (verify(directory, folder, is_dir=True), verify(child, path, is_dir=False)) != ids:
                raise ValueError("backup identity changed")
            if {entry.name for entry in folder.iterdir()} != {path.name}:
                raise ValueError("unexpected backup file")
            _absent_app_sidecars(api, str(path))
            if complete and not _clean_header(api.header(child)):
                raise ValueError("backup file is incomplete")

        review()
        yield path, ids, review


def _snapshot_main(api, vendor, owner, main, source_review, initial, leaf):
    """No lease, original-workspace marker, authority or external artifacts copied."""
    final = vendor / _backup_leaf(leaf)
    stage = vendor / (".ordinary-backup-unpublished-" + uuid4().hex)
    _local_shape(str(final / _APP))
    _local_shape(str(stage / _APP))
    try:
        final.lstat()
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError("backup destination unavailable")
    deadline = monotonic() + _COPY_SECONDS

    def in_budget():
        if monotonic() >= deadline:
            raise TimeoutError("backup verification budget ended")

    def progress(status, _remaining, _total):
        in_budget()
        if status not in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE):
            raise RuntimeError("backup copy did not acquire its SQLite locks")

    def review_source():
        source_review()
        entries = {entry.name for entry in main.parent.iterdir()}
        pair = {_APP, _LEASE}
        # A normal active zero-byte service lease has a rollback journal.
        # Never open either lease file in the copier; its transaction remains
        # held. No main journal/WAL/SHM, artifacts or other entries accepted.
        if not pair <= entries <= pair | {_LEASE + "-journal"}:
            raise ValueError("backup source layout is not quiescent")
        _absent_app_sidecars(api, str(main))

    review_source()
    in_budget()
    if not 0 < main.stat().st_size <= _MAX_BYTES:
        raise ValueError("unsupported backup size")
    with closing(sqlite3.connect(main.as_uri() + "?mode=ro", uri=True, timeout=0,
                                 isolation_level=None)) as read:
        read.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
        read.execute("PRAGMA trusted_schema=OFF")
        read.execute("PRAGMA query_only=ON")
        read.execute("BEGIN")  # Pin the exact snapshot verified below.
        from windows_ordinary_backup_schema import V3, V4
        current = _schema(read)
        # The only admitted live catalog transition is the exact V3 -> V4
        # on explicit creation of an inert template. No other DDL admitted.
        tables = _TABLES | {"assistant_recurring_rules"} if current == V4 else _TABLES
        if (read.execute("PRAGMA main.journal_mode").fetchone() != ("delete",)
                or (current != initial and (initial != V3 or current != V4)) or len(current) >= 129
                or {name for kind, name, _table, _sql in current if kind == "table"} != tables
                or any(read.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None
                       for table in _MUST_BE_EMPTY)):
            raise ValueError("backup source is not the approved ordinary fresh schema")
        page_size, = read.execute("PRAGMA main.page_size").fetchone()
        page_count, = read.execute("PRAGMA main.page_count").fetchone()
        if not 0 < page_size * page_count <= _MAX_BYTES:
            raise ValueError("unsupported backup size")
        in_budget()
        with _one_private_file(api, stage, owner) as (destination, ids, verify):
            with closing(sqlite3.connect(destination.as_uri() + "?mode=rw", uri=True, timeout=0,
                                         isolation_level=None)) as written:
                written.execute("PRAGMA trusted_schema=OFF")
                written.execute("PRAGMA synchronous=FULL")
                read.backup(written, pages=32, progress=progress, sleep=0)
                written.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                if (written.execute("PRAGMA main.quick_check(1)").fetchall() != [("ok",)]
                        or _schema(written) != current):
                    raise ValueError("backup contents did not verify")
                in_budget()
            verify(complete=True)
        # The read-only transaction ends before final publication. No new app
        # writes can start; runtime still owns its original file pair and lease.
    review_source()
    in_budget()
    # Existing no-replace, same-directory NTFS directory publication. An
    # interrupted staging directory is private and never a published backup.
    api.publish(str(stage), str(final))
    with _one_private_file(api, final, owner, expected=ids) as (_, _, verify):
        verify(complete=True)
        review_source()
        in_budget()
