"""XLSX acceptance through a disposable installed Workbench's real HTTP API."""
from base64 import b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from time import monotonic, sleep

from evidence.desktop.installed_chronology import request
from evidence.office.xlsx_fixture import FLAT_SHA256, synthetic_workbook


QUESTION = "在工作表「项目」中筛选 B 列等于「通过」，列出 A 列"
WORKBOOK_NAME = "fixture.xlsx"


def download(port, path, *, status=200, with_origin=True):
    headers = {"Content-Type": "application/json"}
    if with_origin:
        headers["Origin"] = f"http://127.0.0.1:{port}"
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request("POST", path, "{}", headers)
        response = conn.getresponse()
        data = response.read()
        assert response.status == status, (path, response.status, status)
        if status != 200:
            return None
        assert response.getheader("Content-Type") == "application/octet-stream"
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("X-Content-Type-Options") == "nosniff"
        disposition = response.getheader("Content-Disposition")
        assert disposition.startswith("attachment;") and "filename=original.xlsx" in disposition
        assert "filename*=UTF-8''fixture.xlsx" in disposition
        return data


def collect(port):
    if not __debug__:
        raise RuntimeError("installed XLSX checks require assertions")
    assert request(port, "/api/assistant")["model_enabled"] is False
    raw = synthetic_workbook(flat=True)
    assert sha256(raw).hexdigest() == FLAT_SHA256
    task_id = request(port, "/api/tasks", {"instruction": QUESTION, "expected": 1}, status=201)["batch_id"]
    path = f"/api/tasks/{task_id}"
    encoded = b64encode(raw).decode()
    request(port, path + "/files", {"event_id": "workbook-fixture", "filename": WORKBOOK_NAME, "data": encoded})
    expires = monotonic() + 8
    while (row := request(port, path))["state"] not in ("complete", "failed") and monotonic() < expires:
        sleep(.02)
    result = row["result"]
    assert row["state"] == "complete" and result["files"] == [
        {"filename": WORKBOOK_NAME, "sha256": FLAT_SHA256}]
    text = result["text"]
    assert "Excel 筛选：找到 2 行" in text and "T01" in text and "T02" in text
    assert "T03" not in text and "项目!A5" not in text and "项目!B5" not in text
    assert all(f"项目!{cell}" in text for cell in ("A3", "B3", "A4", "B4")), text
    source = path + "/sources/0"
    assert request(port, source, {}) == {
        "kind": "xlsx", "filename": WORKBOOK_NAME, "sha256": FLAT_SHA256, "size": len(raw),
    }
    original = source + "/download"
    download(port, original, status=403, with_origin=False)
    assert download(port, original) == raw
    exported = request(port, path + "/result.md")
    assert text.encode() in exported and FLAT_SHA256.encode() in exported
    assert encoded.encode() not in exported and raw not in exported
    return path, result, exported


def verify_restart(port, receipt):
    path, result, exported = receipt
    assert request(port, path)["result"] == result
    assert request(port, path + "/result.md") == exported
    assert download(port, path + "/sources/0/download") == synthetic_workbook(flat=True)
    print("Installed XLSX: exact visible cells; original bytes and Markdown stable after restart; "
          "download without matching Origin denied; source SHA-256 " + FLAT_SHA256)
