"""Offline composition of verified sessions, route policy and status projections.

No listener, forwarding, pairing endpoint, or UI. Only four projected status
GET operations are dispatched. Even a valid session/CSRF cannot invoke writes,
HTML, messages, obtain attachment bytes, or execute local approvals here.
"""

from collections.abc import Callable
from dataclasses import dataclass
import json
import re

from mobile_policy import plan_request
from mobile_projection import (MAX_SCAN, MobileProjectionScope, dashboard_projected,
                               proposals_projected, task_projected, tasks_projected)
from mobile_sessions import MobileSessionStore, SessionContext


_MAX_STATUS_BYTES = 64 * 1024
_ALLOWED = frozenset({"dashboard_projected", "tasks_projected", "task_projected", "proposals_projected"})
_LOCAL_ID = re.compile(r"[0-9a-f]{32}")
_PROPOSAL_ID = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class MobileGrants:
    """Only the trusted resolver constructs this current-session snapshot."""
    workspace_scope: str
    device_id: str
    thread_ids: frozenset = frozenset()
    task_ids: frozenset = frozenset()
    proposal_ids: frozenset = frozenset()


@dataclass(frozen=True)
class MobileStatusBackend:
    """Trusted local readers; query only the supplied scope/object grants.

    The result must never be passed to HTTP directly. The second and third
    dashboard args are granted thread and task IDs, respectively. The scoped
    proposal args are workspace, thread ID, and allowed proposal IDs.
    """
    dashboard: Callable[[str, frozenset, frozenset], object]
    tasks: Callable[[str, frozenset], object]
    task: Callable[[str, str], object]
    proposals: Callable[[str, str, frozenset], object]


@dataclass(frozen=True)
class MobileStatus:
    """A typed egress result; JSON is produced only by a fixed projection."""
    operation: str
    body: bytes


def _ids(values, pattern):
    return (type(values) is frozenset and len(values) <= MAX_SCAN
            and all(type(uid) is str and len(uid) in (32, 43) and pattern.fullmatch(uid)
                    for uid in values))


def _scope(grants, session):
    if (type(grants) is not MobileGrants or type(grants.workspace_scope) is not str
            or grants.workspace_scope != session.workspace_scope or type(grants.device_id) is not str
            or grants.device_id != session.device_id or not _ids(grants.thread_ids, _LOCAL_ID)
            or not _ids(grants.task_ids, _LOCAL_ID) or not _ids(grants.proposal_ids, _PROPOSAL_ID)):
        return None
    return MobileProjectionScope(True, grants.thread_ids, grants.task_ids, grants.proposal_ids)


def dispatch_mobile_status(sessions, resolve_grants, backend, method, raw_target,
                           body=b"", *, session_secret=None, csrf_secret=None,
                           origin_acceptable=False, content_type=None):
    """Return MobileStatus or None. Auth uses the exact store; input can't pick
    another workspace/device. Origin is validated by a future trusted adapter,
    never derived from a browser-provided boolean. Resolve grants by the exact
    verified workspace+device after authentication, then recheck membership.
    """
    if (type(sessions) is not MobileSessionStore or type(backend) is not MobileStatusBackend
            or type(method) is not str or method not in {"GET", "POST"} or origin_acceptable is not True):
        return None
    try:
        session = (sessions.authorize_read(session_secret) if method == "GET"
                   else sessions.authorize_write(session_secret, csrf_secret))
        if type(session) is not SessionContext:
            return None
        # Shape filtering before touching grants/backend. This permissive ACL
        # never authorizes dispatch; exact scope callbacks are used below.
        flags = {"session_verified": True, "csrf_verified": method == "POST",
                 "origin_acceptable": True, "content_type": content_type}
        candidate = plan_request(method, raw_target, body, **flags,
                                 thread_allowed=lambda _: True, task_allowed=lambda _: True)
        if candidate is None or candidate.operation not in _ALLOWED:
            return None
        scope = _scope(resolve_grants(session.workspace_scope, session.device_id), session)
        if scope is None:
            return None
        plan = plan_request(method, raw_target, body, **flags,
                            thread_allowed=scope.thread_ids.__contains__,
                            task_allowed=scope.task_ids.__contains__)
        if plan is None:
            return None
        workspace = session.workspace_scope
        if plan.operation == "dashboard_projected":
            raw = backend.dashboard(workspace, scope.thread_ids, scope.task_ids)
            out = dashboard_projected(raw, scope=scope)
        elif plan.operation == "tasks_projected":
            raw = backend.tasks(workspace, scope.task_ids)
            out = tasks_projected(raw, scope=scope)
        elif plan.operation == "task_projected":
            raw = backend.task(workspace, plan.object_id)
            out = task_projected(raw, task_id=plan.object_id, scope=scope)
        elif plan.operation == "proposals_projected":
            raw = backend.proposals(workspace, plan.object_id, scope.proposal_ids)
            out = proposals_projected(raw, thread_id=plan.object_id, scope=scope)
        else:
            return None
        if type(out) is not dict:
            return None
        payload = json.dumps(out, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
        return MobileStatus(plan.operation, payload) if len(payload) <= _MAX_STATUS_BYTES else None
    except Exception:  # Never emit backend/DB exception strings or raw records.
        return None
