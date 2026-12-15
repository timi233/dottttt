"""Read-only local SQLite backend for the future mobile status gateway.

No listener, HTTP forwarding, path supplied by a request, or bootstrap wiring.
The app may bind its existing, matching AssistantStore and Workbench once in a
trusted owner context. Per-device grants must still be checked by the gateway.
"""
import os
from pathlib import Path
import re

from assistant_store import AssistantStore, utc
from mobile_gateway_core import MobileStatusBackend
from mobile_projection import MAX_FILES, MAX_PROPOSALS, MAX_ROWS, MAX_SCAN

_SCOPE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_ID = re.compile(r"[a-f0-9]{32}")
_PROPOSAL = re.compile(r"[A-Za-z0-9_-]{43}")
# These predicates select the exact, local Workbench/Inbox ownership binding.
# Imported/chat scopes are not inferred from similar-looking IDs or metadata.
# Spreadsheet tasks are desktop-only, including their status and alert rows.
_LOCAL_TASK = """
    JOIN batches b ON b.id=w.id
    WHERE length(w.thread)=32 AND w.thread NOT GLOB '*[^a-f0-9]*'
      AND b.scope=('["web","local","workspace","' || w.thread || '","owner"]')
      AND NOT EXISTS (SELECT 1 FROM workbench_feishu_jobs j WHERE j.id=w.id)
      AND NOT EXISTS (
          SELECT 1 FROM files f WHERE f.batch_id=w.id AND f.scope=b.scope
            AND lower(substr(f.filename,-5))='.xlsx'
      )
"""


def _id(value, pattern):
    return type(value) is str and len(value) <= 80 and pattern.fullmatch(value) is not None


def _grant(values, pattern=_ID):
    return (type(values) is frozenset and len(values) <= MAX_SCAN
            and all(_id(x, pattern) for x in values))


def _marks(values):
    return ",".join("?" for _ in values)


class _StatusReader:
    def __init__(self, workspace, owner, project_now):
        self.workspace = workspace
        self.owner = owner
        self.project_now = project_now

    def _same_workspace(self, workspace):
        return type(workspace) is str and workspace == self.workspace

    def dashboard(self, workspace, thread_ids, task_ids):
        if not self._same_workspace(workspace) or not _grant(thread_ids) or not _grant(task_ids):
            return None
        out = {"threads": [], "alerts": []}
        with self.owner._tx():
            db = self.owner._db
            if thread_ids:
                out["threads"] = [dict(r) for r in db.execute(
                    f"SELECT id FROM assistant_threads WHERE id IN ({_marks(thread_ids)}) ORDER BY id LIMIT ?",
                    (*sorted(thread_ids), MAX_ROWS))]
            if task_ids:
                out["alerts"] = [dict(r) for r in db.execute(
                    f"""SELECT a.id,a.task_id,a.outcome,a.state
                        FROM assistant_task_alerts a JOIN workbench_tasks w ON w.id=a.task_id
                        {_LOCAL_TASK} AND w.id IN ({_marks(task_ids)})
                        AND a.state='unread' AND a.id=('task:' || w.id) AND a.outcome=w.outcome
                        ORDER BY a.task_id LIMIT ?""", (*sorted(task_ids), MAX_ROWS))]
        return out

    @staticmethod
    def _item(db, row, include_files):
        files = [dict(r) for r in db.execute("""
            SELECT CASE WHEN digest IS NULL THEN 'failed' ELSE 'ready' END AS status
            FROM files WHERE batch_id=? AND scope=? ORDER BY seq LIMIT ?
        """, (row["batch_id"], row["scope"], MAX_FILES + 1))]
        if len(files) > MAX_FILES:
            return None
        out = {"batch_id": row["batch_id"], "state": row["state"], "expected": row["expected"],
               "ready": sum(f["status"] == "ready" for f in files)}
        if include_files:
            out["files"] = files
        return out

    def _task_rows(self, db, ids, limit):
        return db.execute(f"""SELECT w.id AS batch_id,b.scope,b.expected,
            COALESCE(w.outcome,b.state) AS state FROM workbench_tasks w
            {_LOCAL_TASK} AND w.id IN ({_marks(ids)}) ORDER BY w.id LIMIT ?""",
            (*sorted(ids), limit)).fetchall()

    def tasks(self, workspace, task_ids):
        if not self._same_workspace(workspace) or not _grant(task_ids):
            return None
        if not task_ids:
            return {"tasks": []}
        with self.owner._tx():
            db = self.owner._db
            items = [self._item(db, row, False) for row in self._task_rows(db, task_ids, MAX_ROWS)]
        return {"tasks": [item for item in items if item is not None]}

    def task(self, workspace, task_id):
        # The gateway checked membership before calling this exact-row reader.
        if not self._same_workspace(workspace) or not _id(task_id, _ID):
            return None
        with self.owner._tx():
            db = self.owner._db
            rows = self._task_rows(db, (task_id,), 1)
            return self._item(db, rows[0], True) if rows else None

    def proposals(self, workspace, thread_id, proposal_ids):
        if (not self._same_workspace(workspace) or not _id(thread_id, _ID)
                or not _grant(proposal_ids, _PROPOSAL)):
            return None
        if not proposal_ids:
            return {"proposals": []}
        moment = utc(self.project_now())
        with self.owner._tx():
            rows = self.owner._db.execute(f"""
                SELECT id,thread_id,kind,due_at,
                    CASE WHEN expires_at<=? THEN 'expired' ELSE 'pending' END AS state
                FROM assistant_local_proposals
                WHERE thread_id=? AND id IN ({_marks(proposal_ids)})
                      AND state='pending' AND receipt_id IS NULL
                ORDER BY id LIMIT ?
            """, (moment, thread_id, *sorted(proposal_ids), MAX_PROPOSALS))
            out = [{"id": row["id"], "thread_id": row["thread_id"], "kind": row["kind"],
                    "state": row["state"], "payload": {"due_at": row["due_at"]}} for row in rows]
        return {"proposals": out}


def _main_database(connection):
    return next((row["file"] for row in connection.execute("PRAGMA database_list")
                 if row["name"] == "main"), "")


def _same_local_database(left, right):
    if not left or not right:
        return False  # Anonymous SQLite databases have no shared file.
    try:
        # SQLite and Path.resolve() may retain different Windows spellings for
        # one DB. Same-file alone isn't enough: a second hard-link name may use
        # different SQLite sidecars. Canonical names plus identity check both.
        canonical_left = os.path.normcase(str(Path(left).resolve(strict=True)))
        canonical_right = os.path.normcase(str(Path(right).resolve(strict=True)))
        return canonical_left == canonical_right and os.path.samefile(left, right)
    except (OSError, RuntimeError, ValueError):
        return False


def bind_local_status_backend(*, workspace_scope, assistant, workbench, project_now=lambda: None):
    """Bind to the current owners, not to a path supplied by the gateway.

    In the present app there is one workspace per configured database; the
    future app binding sets a fixed opaque key and resolves device grants. The
    SQL shares the AssistantStore lock and one consistent read transaction.
    There is no fallback to the public dashboard, history, or HTTP.
    """
    # Deferred import permits a future owner-side factory in server.py without
    # a circular import; no Workbench is opened/started by this module.
    from server import Workbench
    if not _id(workspace_scope, _SCOPE) or type(assistant) is not AssistantStore or type(workbench) is not Workbench:
        raise ValueError("fixed workspace and existing local owners required")
    with assistant._tx():
        assistant_main = _main_database(assistant._db)
    with workbench.lock:
        workbench_main = _main_database(workbench.db)
    if not _same_local_database(assistant_main, workbench_main):
        raise ValueError("local owners do not use the same workspace database")
    reader = _StatusReader(workspace_scope, assistant, project_now)
    return MobileStatusBackend(reader.dashboard, reader.tasks, reader.task, reader.proposals)
