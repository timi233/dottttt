"""Same offline HTTP fixture on installed Windows and Unix, never a checkout server."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import time


# Upload order, date order and numeric version order are all different.
FILES = (
    ("a.txt", "日期：2026-02-01\n版本号：1.10\n"),
    ("b.log", "Date: 2026-12-01\nVersion: 1.9\n"),
    ("c.md", "日期：2025-12-31\n版本：1.2\n"),
)
INVALID = FILES[:2] + (("c.md", "日期：2025-12-31\n版本：1.2-beta\n"),)
DATE_ORDER = "2025-12-31：附件 3\n2026-02-01：附件 1\n2026-12-01：附件 2\n最晚日期 · 2026-12-01：附件 2"
VERSION_ORDER = "1.2：附件 3\n1.9：附件 2\n1.10：附件 1\n最高版本 · 1.10：附件 1"
CHANGES = (
    ("new.txt", "Version: v1.10\nOwner: New\n"),
    ("previous.log", "版本：1.9\nOwner: Old\n"),
    ("later.md", "版本号：2.0\nOwner: New\n"),
)
CHANGE_QUERY = 'Compare the changes to "Owner" by version across three attachments'
CHANGE_SUMMARY = ("字段版本对照 · 「Owner」", "1.9 → v1.10：变化", "v1.10 → 2.0：未变")
CHANGE_CONFLICT = CHANGES[:2] + (("conflict.md", "版本号：V1.10\nOwner: Other\n"),)


def request(port, path, data=None, *, status=200):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        body = None if data is None else json.dumps(data).encode()
        conn.request("GET" if body is None else "POST", path, body,
                     {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read()
        assert response.status == status, (path, response.status)
        if path.endswith("/result.md"):
            assert response.getheader("Content-Disposition") == "attachment; filename=workbench-result.md"
            return raw
        return json.loads(raw)


def run_batch(port, question, files, expected_summary, *, order=(), lines=(), disputed=(), forbidden=()):
    task = request(port, "/api/tasks", {"instruction": question, "expected": 3}, status=201)["batch_id"]
    path = "/api/tasks/" + task
    manifest = []
    for i, (name, body) in enumerate(files):
        data = body.encode()
        manifest.append({"filename": name, "sha256": sha256(data).hexdigest()})
        request(port, path + "/files", {"event_id": f"fixture-{task}-{i}", "filename": name,
                                        "data": b64encode(data).decode()})
    end = time.monotonic() + 8
    while (row := request(port, path))["state"] not in ("complete", "failed") and time.monotonic() < end:
        time.sleep(.02)
    assert row["state"] == "complete", row["state"]
    result = row["result"]
    assert result["mode"] == "literal-fields" and result["files"] == manifest
    text = result["text"]
    assert all(summary in text for summary in expected_summary), text
    assert not any(fragment in text for fragment in forbidden), text
    if order:
        positions = []
        for i in order:
            name, body = files[i]
            cited = []
            for line in lines:
                quote = body.splitlines()[line - 1]
                start = body.encode().index(quote.encode())
                reference = f"附件 {i + 1} · {name} · 第 {line} 行 · UTF-8 字节 [{start},{start + len(quote.encode())})"
                position = text.index(reference)
                tail = text[position + len(reference):].split("UTF-8 字节 [", 1)[0]
                assert quote in tail and manifest[i]["sha256"] in tail, text
                cited.append(position)
            positions.append(min(cited))
        assert positions == sorted(positions), text
    for i in disputed:
        assert files[i][0] in text and manifest[i]["sha256"] in text, text
    export = request(port, path + "/result.md")
    assert text.encode() in export and task.encode() not in export
    for item, (name, body) in zip(manifest, files):
        assert f"{name}\t{len(body.encode())}\t{item['sha256']}".encode() in export
    return task, result, export, files


def collect(port):
    if not __debug__:
        raise RuntimeError("installed chronology checks require assertions")
    assert request(port, "/api/assistant")["model_enabled"] is False
    batches = (
        run_batch(port, "按日期排列这些附件", FILES, (DATE_ORDER,), order=(2, 0, 1), lines=(1,),
                  forbidden=("未排序",)),
        run_batch(port, "Compare attachment versions", FILES, (VERSION_ORDER,), order=(2, 1, 0), lines=(2,),
                  forbidden=("未排序",)),
        run_batch(port, "按版本号排序", INVALID, ("未排序", "格式", "c.md"), forbidden=("最高版本", "版本顺序")),
        run_batch(port, CHANGE_QUERY, CHANGES, CHANGE_SUMMARY, order=(1, 0, 2), lines=(1, 2)),
        run_batch(port, CHANGE_QUERY, CHANGE_CONFLICT, ("未给出版本变化", "同一版本的原文字段值冲突"),
                  disputed=(0, 2), forbidden=("字段版本对照 ·", "→", "Owner: New", "Owner: Other")),
    )
    # Same titles, distinct identities. Only the field-comparison task is linked.
    selected, other = [request(port, "/api/assistant/threads", {"title": "Synthetic chronology"})["id"]
                       for _ in range(2)]
    assert selected != other
    link = {"task_id": batches[-2][0]}
    assert request(port, f"/api/assistant/threads/{selected}/task-links", link) == link
    request(port, f"/api/assistant/threads/{other}/task-links", link, status=409)
    return selected, other, batches


def verify_restart(port, receipt):
    selected, other, batches = receipt
    assert request(port, f"/api/assistant/threads/{selected}/task-links")["tasks"] == [
        {"task_id": batches[-2][0], "state": "complete"}]
    assert request(port, f"/api/assistant/threads/{other}/task-links")["tasks"] == []
    for task, result, export, files in batches:
        path = "/api/tasks/" + task
        assert request(port, path)["result"] == result
        assert request(port, path + "/result.md") == export
        for index, (_, body) in enumerate(files):
            assert request(port, path + f"/sources/{index}", {})["text"] == body
    print("Installed chronology: date, numeric version, malformed version withheld, field changes by version, "
          "same-version conflict withheld; one explicit thread link, 15 original previews; unchanged exports after restart: "
          + ", ".join(sha256(export).hexdigest() for _, _, export, _ in batches))
