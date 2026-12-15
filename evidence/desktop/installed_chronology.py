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


def run_batch(port, question, files, expected_summary, *, order=(), line=None):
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
    assert expected_summary in text, text
    if order:
        positions = []
        for i in order:
            name, body = files[i]
            quote = body.splitlines()[line - 1]
            start = body.encode().index(quote.encode())
            citation = (f"附件 {i + 1} · {name} · 第 {line} 行 · UTF-8 字节 [{start},{start + len(quote.encode())})"
                        f"\n原文：{quote}\nSHA-256：{manifest[i]['sha256']}")
            positions.append(text.index(citation))
        assert positions == sorted(positions) and "未排序" not in text, text
    else:
        assert "格式" in text and "c.md" in text and "最高版本" not in text and "版本顺序" not in text, text
    export = request(port, path + "/result.md")
    assert text.encode() in export and task.encode() not in export
    for item, (name, body) in zip(manifest, files):
        assert f"{name}\t{len(body.encode())}\t{item['sha256']}".encode() in export
    return task, result, export


def collect(port):
    if not __debug__:
        raise RuntimeError("installed chronology checks require assertions")
    assert request(port, "/api/assistant")["model_enabled"] is False
    batches = (
        run_batch(port, "按日期排列这些附件", FILES, DATE_ORDER, order=(2, 0, 1), line=1),
        run_batch(port, "Compare attachment versions", FILES, VERSION_ORDER, order=(2, 1, 0), line=2),
        run_batch(port, "按版本号排序", INVALID, "未排序"),
    )
    # Same titles, distinct identities. Only the valid version task is linked.
    selected, other = [request(port, "/api/assistant/threads", {"title": "Synthetic chronology"})["id"]
                       for _ in range(2)]
    assert selected != other
    link = {"task_id": batches[1][0]}
    assert request(port, f"/api/assistant/threads/{selected}/task-links", link) == link
    request(port, f"/api/assistant/threads/{other}/task-links", link, status=409)
    return selected, other, batches


def verify_restart(port, receipt):
    selected, other, batches = receipt
    assert request(port, f"/api/assistant/threads/{selected}/task-links")["tasks"] == [
        {"task_id": batches[1][0], "state": "complete"}]
    assert request(port, f"/api/assistant/threads/{other}/task-links")["tasks"] == []
    for (task, result, export), files in zip(batches, (FILES, FILES, INVALID)):
        path = "/api/tasks/" + task
        assert request(port, path)["result"] == result
        assert request(port, path + "/result.md") == export
        for index, (_, body) in enumerate(files):
            assert request(port, path + f"/sources/{index}", {})["text"] == body
    print("Installed chronology: date, numeric version, malformed version withheld; "
          "one explicit thread link, 9 original previews; unchanged exports after restart: "
          + ", ".join(sha256(export).hexdigest() for _, _, export in batches))
