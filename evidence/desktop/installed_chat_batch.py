"""Three separate uploads using one explicitly selected local conversation."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from time import monotonic, sleep
from typing import NamedTuple
from uuid import uuid4

from evidence.desktop.installed_chronology import request


BASE = "/api/assistant"
QUESTION = "这三份附件的负责人分别是谁？"
FILES = (
    ("dispatch.txt", "项目：海棠\n负责人：林晓\n"),
    ("registry.log", "项目：玉兰\n负责人：张芸\n"),
    ("handoff.md", "项目：松柏\n负责人：周宁\n"),
)


class Pending(NamedTuple):
    thread: str
    other: str
    task_id: str
    request_id: str
    manifest: tuple

    @property
    def task(self):
        return "/api/tasks/" + self.task_id


class Complete(NamedTuple):
    batch: Pending
    result: dict
    alert: dict
    export: bytes


def without_origin(port, path, payload, status):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request("POST", path, json.dumps(payload, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        assert response.status == status, (path, response.status)


def links(port, pending, state):
    assert request(port, f"{BASE}/threads/{pending.thread}/task-links")["tasks"] == [
        {"task_id": pending.task_id, "state": state, "inline": True}
    ]
    assert request(port, f"{BASE}/threads/{pending.other}/task-links")["tasks"] == []


def alerts(port, pending):
    return [alert for alert in request(port, BASE)["alerts"] if alert.get("task_id") == pending.task_id]


def upload(port, pending, index, *, status=200, **changes):
    name, body = FILES[index]
    payload = {"event_id": f"{pending.request_id}:{index}", "filename": name,
               "data": b64encode(body.encode()).decode()}
    return request(port, pending.task + "/files", payload | changes, status=status)


def collect(port):
    if not __debug__:
        raise RuntimeError("installed direct attachment checks require assertions")
    assert request(port, BASE)["model_enabled"] is False
    thread, other = [request(port, BASE + "/threads", {"title": "合成同名会话"})["id"] for _ in range(2)]
    assert thread != other
    create = f"{BASE}/threads/{thread}/attachment-batches"
    manifest = tuple({"filename": name, "sha256": sha256(body.encode()).hexdigest()} for name, body in FILES)
    payload = {"request_id": uuid4().hex, "instruction": QUESTION, "expected": len(FILES), "files": manifest}
    without_origin(port, create, payload, 403)
    assert request(port, f"{BASE}/threads/{thread}/task-links")["tasks"] == []
    first = request(port, create, payload, status=201)
    task_id = first["batch_id"]
    assert first == {"batch_id": task_id, "thread_id": thread, "request_id": payload["request_id"]}
    assert request(port, create, payload) == first
    request(port, create, payload | {"instruction": QUESTION + "合成修改"}, status=409)
    request(port, f"{BASE}/threads/{other}/attachment-batches", payload, status=409)
    pending = Pending(thread, other, task_id, payload["request_id"], manifest)
    for index in (0, 1):
        row = upload(port, pending, index)
        assert row["state"] == "collecting" and row["ready"] == index + 1 and row["result"] is None
        assert row["inline_collecting"] is True
        assert not alerts(port, pending)
    links(port, pending, "collecting")
    return pending


def complete(port, pending, *, reselect=None):
    saved = request(port, pending.task)
    assert saved["ready"] == 2 and saved["result"] is None and not alerts(port, pending)
    assert saved["inline_collecting"] is True
    links(port, pending, "collecting")
    assert upload(port, pending, 0) == saved
    upload(port, pending, 2, status=409, data=b64encode(b"Changed synthetic file").decode())
    assert request(port, pending.task) == saved and not alerts(port, pending)
    if reselect is None:
        upload(port, pending, 2)
    else:
        reselect(port, pending)
    end = monotonic() + 8
    while (row := request(port, pending.task))["state"] not in ("complete", "failed") and monotonic() < end:
        sleep(.02)
    assert row["state"] == "complete" and row["ready"] == 3, row["state"]
    assert "inline_collecting" not in row
    result = row["result"]
    assert result["mode"] == "literal-fields" and result["files"] == list(pending.manifest)
    for index, ((name, body), manifest) in enumerate(zip(FILES, pending.manifest)):
        assert name in result["text"] and body.splitlines()[1] in result["text"]
        assert manifest["sha256"] in result["text"]
        assert request(port, pending.task + f"/sources/{index}", {}) == {"text": body}
    exported = request(port, pending.task + "/result.md")
    assert result["text"].encode() in exported and pending.request_id.encode() not in exported
    links(port, pending, "complete")
    notices = alerts(port, pending)
    assert len(notices) == 1 and notices[0]["outcome"] == "complete"
    assert upload(port, pending, 2) == row and alerts(port, pending) == notices
    return Complete(pending, result, notices[0], exported)


def verify_restart(port, receipt):
    pending = receipt.batch
    links(port, pending, "complete")
    assert request(port, pending.task)["result"] == receipt.result
    assert alerts(port, pending) == [receipt.alert]
    assert request(port, pending.task + "/result.md") == receipt.export
    for index, (_, body) in enumerate(FILES):
        assert request(port, pending.task + f"/sources/{index}", {}) == {"text": body}
    print("Installed direct chat batch: start, 3 separate uploads, 2 replays in 3 lifetimes; "
          "same-title decoy stays empty, one receipt, identical export SHA-256 "
          + sha256(receipt.export).hexdigest())
