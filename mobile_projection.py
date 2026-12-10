"""Status-only JSON projections for four mobile-policy dispatch operations.

Not a mobile UI or HTTP adapter. This intentionally excludes all free text:
even apparently harmless titles and filenames may contain a secret or path.
Explicitly opened chat bodies and task source/download responses, if ever
enabled, require their own controlled route and cannot reuse backend JSON.

Only a trusted gateway may construct the scope, after verifying the session
and resolving its current per-object grants. Never make a scope from browser
input, mere object existence, backend payloads, or another session's grants.
The backend should first query for the scoped object set, not fetch unrelated
records to use these projections as its primary access check.
"""
from dataclasses import dataclass
from datetime import datetime
import re
from itertools import islice


MAX_SCAN = 256
MAX_ROWS = 64
MAX_PROPOSALS = 16
MAX_FILES = 32
_LOCAL_ID = re.compile(r"[0-9a-f]{32}")
_PROPOSAL_ID = re.compile(r"[A-Za-z0-9_-]{43}")
_UTC = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:\+00:00|Z)"
)
_TASK_STATES = frozenset(("collecting", "queued", "running", "complete", "failed"))
_TASK_OUTCOMES = frozenset(("complete", "failed"))
_TASK_MODES = frozenset(("offline", "local-model"))
_FILE_STATES = frozenset(("ready", "failed"))
_PROPOSAL_KINDS = frozenset(("reminder", "followup"))
_PROPOSAL_STATES = frozenset(("pending", "expired"))


@dataclass(frozen=True)
class MobileProjectionScope:
    """An immutable trusted snapshot of grants for exactly one checked session."""

    session_verified: bool = False
    thread_ids: frozenset = frozenset()
    task_ids: frozenset = frozenset()
    proposal_ids: frozenset = frozenset()


def _identifier(value, constraint=_LOCAL_ID):
    length = 43 if constraint is _PROPOSAL_ID else 32
    return type(value) is str and len(value) == length and constraint.fullmatch(value) is not None


def _grant(granted, constraint):
    return (type(granted) is frozenset and len(granted) <= MAX_SCAN
            and all(_identifier(item, constraint) for item in granted))


def _authorized(scope):
    return (type(scope) is MobileProjectionScope and scope.session_verified is True
            and _grant(scope.thread_ids, _LOCAL_ID)
            and _grant(scope.task_ids, _LOCAL_ID)
            and _grant(scope.proposal_ids, _PROPOSAL_ID))


def _values(raw, field):
    items = raw.get(field)
    return islice(items, MAX_SCAN) if type(items) is list else None


def _enum(value, allowed):
    return value if type(value) is str and len(value) <= 16 and value in allowed else None


def _count(value):
    return value if type(value) is int and 0 <= value <= MAX_FILES else None


def _due_date(value):
    if type(value) is not str or not 20 <= len(value) <= 32 or not _UTC.fullmatch(value):
        return None
    try:
        instant = datetime.fromisoformat(value.removesuffix("Z") + (
            "+00:00" if value.endswith("Z") else ""))
    except ValueError:
        return None
    return instant.isoformat(timespec="seconds")


def _task(raw, allowed, exact=None):
    if type(raw) is not dict:
        return None
    uid = raw.get("batch_id")
    if not _identifier(uid) or uid not in allowed or (exact is not None and uid != exact):
        return None
    state = _enum(raw.get("state"), _TASK_STATES)
    if state is None:
        return None
    out = {"batch_id": uid, "state": state}
    ready, expected = _count(raw.get("ready")), _count(raw.get("expected"))
    if ready is not None and (expected is None or ready <= expected):
        out["ready"] = ready
    if expected is not None:
        out["expected"] = expected
    return out


def dashboard_projected(raw, *, scope=None):
    """Show authorized local thread references and their task notices only."""
    if not _authorized(scope) or type(raw) is not dict:
        return None
    out = {}
    threads = _values(raw, "threads")
    if threads is not None:
        kept, seen = [], set()
        for row in threads:
            if type(row) is dict:
                uid = row.get("id")
                if _identifier(uid) and uid in scope.thread_ids and uid not in seen:
                    kept.append({"id": uid})
                    seen.add(uid)
                    if len(kept) >= MAX_ROWS:
                        break
        out["threads"] = kept
    alerts = _values(raw, "alerts")
    if alerts is not None:
        kept, seen = [], set()
        for row in alerts:
            if type(row) is not dict:
                continue
            uid = row.get("task_id")
            # Other backend alert kinds are private; the local task shape is
            # deliberately checked without forwarding the raw alert ID/text.
            if not _identifier(uid) or uid not in scope.task_ids or uid in seen:
                continue
            tag = row.get("id")
            state = row.get("state")
            if (type(tag) is not str or len(tag) != 37 or tag != "task:" + uid
                    or type(state) is not str or state != "unread" or "kind" in row):
                continue
            outcome = _enum(row.get("outcome"), _TASK_OUTCOMES)
            if outcome is not None:
                kept.append({"task_id": uid, "outcome": outcome, "state": "unread"})
                seen.add(uid)
                if len(kept) >= MAX_ROWS:
                    break
        out["alerts"] = kept
    return out


def tasks_projected(raw, *, scope=None):
    """Return bounded references, states and counts for authorized tasks."""
    if not _authorized(scope) or type(raw) is not dict:
        return None
    rows = _values(raw, "tasks")
    if rows is None:
        return {}
    kept, seen = [], set()
    for row in rows:
        value = _task(row, scope.task_ids)
        if value is not None and value["batch_id"] not in seen:
            kept.append(value)
            seen.add(value["batch_id"])
            if len(kept) >= MAX_ROWS:
                break
    return {"tasks": kept}


def task_projected(raw, *, task_id=None, scope=None):
    """Project only the exact authorized local task targeted by dispatch."""
    if not _authorized(scope) or not _identifier(task_id) or task_id not in scope.task_ids:
        return None
    out = _task(raw, scope.task_ids, exact=task_id)
    if out is None:
        return None
    result = raw.get("result")
    if out["state"] == "complete" and type(result) is dict:
        mode = _enum(result.get("mode"), _TASK_MODES)
        if mode is not None:
            out["result"] = {"mode": mode}
    files = raw.get("files")
    if type(files) is list and len(files) <= MAX_FILES:
        # List position is the only file identifier. It is not authorization
        # to read the slot; that must be a separate scoped, bounded route.
        kept = []
        for index, row in enumerate(files):
            if type(row) is not dict:
                continue
            status = _enum(row.get("status"), _FILE_STATES)
            if status is not None:
                kept.append({"index": index, "status": status})
        out["files"] = kept
    return out


def proposals_projected(raw, *, thread_id=None, scope=None):
    """Read-only schedule metadata; omit proposal IDs, tokens, and decisions."""
    if (not _authorized(scope) or not _identifier(thread_id)
            or thread_id not in scope.thread_ids or type(raw) is not dict):
        return None
    rows = _values(raw, "proposals")
    if rows is None:
        return {}
    kept, seen = [], set()
    for row in rows:
        if type(row) is not dict:
            continue
        owner = row.get("thread_id")
        uid = row.get("id")
        if (not _identifier(owner) or owner != thread_id or not _identifier(uid, _PROPOSAL_ID)
                or uid not in scope.proposal_ids or uid in seen):
            continue
        kind = _enum(row.get("kind"), _PROPOSAL_KINDS)
        state = _enum(row.get("state"), _PROPOSAL_STATES)
        # A row carrying a receipt already represents a sensitive action,
        # even if malformed backend output calls its state pending.
        if kind is None or state is None or row.get("receipt") is not None:
            continue
        item = {"kind": kind, "state": state}
        payload = row.get("payload")
        due = _due_date(payload.get("due_at")) if type(payload) is dict else None
        if due is not None:
            item["due_at"] = due
        kept.append(item)
        seen.add(uid)
        if len(kept) >= MAX_PROPOSALS:
            break
    return {"proposals": kept}
