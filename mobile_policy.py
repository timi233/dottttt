"""Pure allowlist for a future, separately authenticated mobile gateway.

Not an HTTP server, TLS/session implementation, or a forwarding client. Pass
the original request target before any decoding/normalization. An allow result
is a typed dispatch plan, not permission to proxy an arbitrary path or return
an unprojected backend response. Current loopback entry points do not use it.
"""
import base64
import binascii
from dataclasses import dataclass
import json
import re


MAX_FILE_BYTES = 256 * 1024
MAX_BODY_BYTES = (MAX_FILE_BYTES + 2) // 3 * 4 + 8192
MAX_TASK_FILES = 32
_ID = r"([a-f0-9]{32})"
_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
_EXACT_TARGET = re.compile(r"/[a-zA-Z0-9./-]*")
_THREAD = re.compile(rf"/api/assistant/threads/{_ID}(/turns|/proposals)?")
_TASK = re.compile(rf"/api/tasks/{_ID}(/files|/start|/result\.md|/sources/(0|[1-9][0-9]?))?")
_TYPES = {".txt", ".md", ".csv", ".json", ".tsv", ".log"}


@dataclass(frozen=True)
class MobilePlan:
    """Dispatch operation ID, not arbitrary backend method, URL, or headers."""
    operation: str
    object_id: str | None = None
    source_index: int | None = None
    json_body: bytes | None = None


def _no_object_access(_identifier):
    return False


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate member")
    return obj


def _bad_constant(_text):
    raise ValueError("invalid JSON constant")


def _json_object(raw, limit):
    if not 0 < len(raw) <= limit:
        return None
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_bad_constant)
    except (UnicodeError, ValueError, OverflowError, RecursionError):
        return None
    return value if type(value) is dict else None


def _text(value, max_chars):
    if type(value) is not str or not 1 <= len(value) <= max_chars or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return all(c in "\r\n\t" or ord(c) >= 32 for c in value)


def _uuid(value):
    return type(value) is str and _UUID.fullmatch(value) is not None


def _filename(value):
    if not _text(value, 120) or "." not in value:
        return False
    return (value == value.strip() and not value.startswith(".")
            and not any(c in "/\\:\r\n\t" for c in value)
            and "." + value.rsplit(".", 1)[1].lower() in _TYPES)


def _text_upload(value):
    if type(value) is not str or len(value) > ((MAX_FILE_BYTES + 2) // 3) * 4:
        return False
    try:
        data = base64.b64decode(value, validate=True)
        if len(data) > MAX_FILE_BYTES or base64.b64encode(data).decode("ascii") != value:
            return False
        decoded = data.decode("utf-8-sig")
    except (UnicodeError, ValueError, binascii.Error):
        return False
    return all(c in "\r\n\t" or ord(c) >= 32 for c in decoded)


def _payload(op, raw):
    limit = MAX_BODY_BYTES if op == "task_file" else 64 * 1024
    p = _json_object(raw, limit)
    if p is None:
        return None
    keys = p.keys()
    if op == "thread_new":
        valid = keys == {"title"} and _text(p["title"], 160)
    elif op == "thread_send":
        valid = keys == {"id", "text"} and _uuid(p["id"]) and _text(p["text"], 8000)
        if keys == {"id", "retry", "expected_attempts"}:
            valid = (_uuid(p["id"]) and p["retry"] is True
                     and type(p["expected_attempts"]) is int and 0 <= p["expected_attempts"] < 3)
    elif op == "proposal_preview":
        valid = (keys == {"text", "timezone"} and _text(p["text"], 8000)
                 and _text(p["timezone"], 64))
    elif op == "task_new":
        n = p.get("expected")
        valid = (keys in ({"instruction"}, {"instruction", "expected"})
                 and _text(p["instruction"], 8192)
                 and (n is None or (type(n) is int and 1 <= n <= MAX_TASK_FILES)))
    elif op == "task_file":
        valid = (keys == {"event_id", "filename", "data"} and _uuid(p["event_id"])
                 and _filename(p["filename"]) and _text_upload(p["data"]))
    elif op in {"task_start", "task_source"}:
        valid = not p
    else:
        valid = False
    if not valid:
        return None
    body = json.dumps(p, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return body if len(body) <= limit else None


def _route(method, target):
    if method == "GET":
        op = {"/": "page_tasks", "/assistant": "page_assistant",
              "/api/assistant": "dashboard_projected", "/api/config": "config_projected",
              "/api/tasks": "tasks_projected"}.get(target)
    else:
        op = {"/api/assistant/threads": "thread_new", "/api/tasks": "task_new"}.get(target)
    if op:
        return op, None, None, None
    thread = _THREAD.fullmatch(target)
    if thread:
        uid, suffix = thread.groups()
        op = {("GET", None): "thread_read", ("GET", "/turns"): "thread_turns",
              ("POST", "/turns"): "thread_send", ("POST", "/proposals"): "proposal_preview",
              ("GET", "/proposals"): "proposals_projected"}.get((method, suffix))
        return (op, "thread", uid, None) if op else None
    task = _TASK.fullmatch(target)
    if task:
        uid, suffix, index = task.groups()
        if index is not None:
            n = int(index)
            return ("task_source", "task", uid, n) if method == "POST" and n < MAX_TASK_FILES else None
        op = {("GET", None): "task_projected", ("GET", "/result.md"): "task_download",
              ("POST", "/files"): "task_file", ("POST", "/start"): "task_start"}.get((method, suffix))
        return (op, "task", uid, None) if op else None
    return None


def plan_request(method, raw_target, body=b"", *, session_verified=False,
                 origin_acceptable=False, csrf_verified=False, content_type=None,
                 thread_allowed=_no_object_access, task_allowed=_no_object_access):
    """Return a MobilePlan or None; default deny all without established auth.

    Auth flags originate only from trusted gateway checks, never request params.
    Origin checks differ for GET navigations without an Origin and POST; POST
    must verify exact browser origin + CSRF (including source preview). Adapter
    also rejects duplicate Content-Type / malformed request framing. Bind ACL
    callbacks to this session/workspace; they must decide mobile visibility, not
    just resource existence. Backend must still apply state/authorization checks,
    scope list/projection operations, and implement the fixed dispatch.
    """
    if session_verified is not True or origin_acceptable is not True:
        return None
    if type(method) is not str or method not in {"GET", "POST"}:
        return None
    if (type(raw_target) is not str or not 1 <= len(raw_target) <= 128
            or not _EXACT_TARGET.fullmatch(raw_target)
            or "//" in raw_target or any(part in (".", "..") for part in raw_target.split("/"))):
        return None
    if type(body) is not bytes or len(body) > MAX_BODY_BYTES:
        return None
    if method == "GET" and body:
        return None
    if method == "POST" and (csrf_verified is not True or content_type != "application/json"):
        return None
    match = _route(method, raw_target)
    if match is None:
        return None
    op, kind, uid, index = match
    if kind == "thread" and thread_allowed(uid) is not True:
        return None
    if kind == "task" and task_allowed(uid) is not True:
        return None
    canonical = None
    if method == "POST":
        canonical = _payload(op, body)
        if canonical is None:
            return None
    return MobilePlan(op, uid, index, canonical)
