"""Replay one synthetic product scenario and emit a metadata-only JSON report."""
import argparse
from contextlib import closing, contextmanager, redirect_stdout
from hashlib import sha256
import http.client
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import platform
from queue import Queue
import re
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Timer
import time

from assistant_api import MODEL_ERROR, OFFLINE
from assistant_desktop import (AssistantAPI as DesktopAssistant, ChatAttachmentBatch, ClientError,
                               chat_attachment_resumes, read_chat_attachments, resume_chat_attachments,
                               submit_chat_attachments, thread_path)
from server import ThreadingHTTPServer, endpoint, serve


ROOT = "/api/assistant"
MODEL_PATH = "/v1/chat/completions"
LIMIT = 1024 * 1024
FIXTURE_REPLY = "Synthetic acceptance acknowledgement"
FILES = tuple(f"合成附件第 {n} 份。\n".encode() for n in (1, 2, 3))
ATTACHMENT_NAME = "fixture.txt"
REQUEST_ID = "a" * 32
OLD, NEW = "fixture-pref-compact-table", "fixture-pref-short-prose"
ALPHA, BETA = "fixture-alpha-context", "fixture-beta-context"


class NotVerified(RuntimeError):
    """A fixed check label only; never interpolates user data or model output."""


def require(flag, check):
    if not flag:
        raise NotVerified(check)


def wait_for(fn, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = fn()
        if found:
            return found
        time.sleep(.03)
    raise NotVerified("terminal_state_timeout")


def request(port, path, data=None, *, status=200, page=False):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=18)) as conn:
        conn.request("GET" if data is None else "POST", path,
                     None if data is None else json.dumps(data, ensure_ascii=False).encode(),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        body = response.read(LIMIT + 1)
        require(len(body) <= LIMIT and response.status == status, "localhost_api_response")
        return (body, response.headers) if page else json.loads(body)


@contextmanager
def app(db, provider_port, model):
    signal = Queue()

    def run():
        try:
            serve(db, 0, model, f"http://127.0.0.1:{provider_port}{MODEL_PATH}", on_ready=signal.put)
        except Exception as exc:
            signal.put(exc)

    t = Thread(target=run, name="acceptance-app", daemon=True)
    t.start()
    httpd = signal.get(timeout=10)
    require(not isinstance(httpd, Exception), "local_app_start")
    try:
        yield httpd.server_port, httpd.workbench
    finally:
        httpd.shutdown()
        t.join(14)
        require(not t.is_alive() and signal.empty(), "local_app_shutdown")


def prompt_context(messages):
    """Separate explicit memory notes from ordinary model-generated history."""
    users, notes = [], []
    for turn in messages:
        if turn["role"] != "user":
            continue
        content = turn["content"]
        try:
            envelope = json.loads(content)
        except ValueError:
            envelope = None
        if isinstance(envelope, dict) and set(envelope) == {"user_saved_reference_notes", "user_message"}:
            notes.extend(envelope["user_saved_reference_notes"])
            content = envelope["user_message"]
        users.append(content)
    return users, notes


def forward_loopback(port, raw):
    """Optional relay to an already approved isolated operator-managed model."""
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=12)) as conn:
        conn.connect()
        sock = conn.sock

        def interrupt():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        deadline = Timer(12, interrupt)
        deadline.daemon = True
        deadline.start()
        try:
            conn.request("POST", MODEL_PATH, raw, {"Content-Type": "application/json"})
            reply = conn.getresponse()
            output = reply.read(LIMIT + 1)
            if reply.status != 200 or len(output) > LIMIT:
                raise NotVerified("isolated_model_reply")
            return output
        finally:
            deadline.cancel()


@contextmanager
def model_probe(target_port=None):
    calls, sources = [], []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= LIMIT or self.path != MODEL_PATH:
                    raise ValueError()
                raw = self.rfile.read(length)
                messages = json.loads(raw)["messages"]
                users, notes = prompt_context(messages)
                # The attachment worker sends its own structured prompt. Keep
                # only manifest evidence, not full document text in the probe.
                try:
                    item = json.loads(users[0]) if len(users) == 1 else None
                except ValueError:
                    item = None
                if isinstance(item, dict) and set(item) == {"任务", "附件"}:
                    sources.append([{"filename": f["文件名"], "sha256": sha256(f["正文"].encode()).hexdigest()}
                                    for f in item["附件"]])
                else:
                    calls.append((users, notes))
                output = (forward_loopback(target_port, raw) if target_port else json.dumps({
                    "choices": [{"finish_reason": "stop", "message": {"content": FIXTURE_REPLY}}]
                }).encode())
                status = 200
            except Exception:
                status, output = 502, b"{}"
            self.send_response(status)
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            try:
                self.wfile.write(output)
            except OSError:
                pass

        def handle(self):
            try:
                super().handle()
            except (OSError, http.client.HTTPException):
                pass

    # Like the app, the numeric loopback probe needs no reverse DNS.
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as httpd:
        require(httpd.server_port != target_port, "model_internal_port_collision")
        t = Thread(target=httpd.serve_forever, name="acceptance-model-probe", daemon=True)
        t.start()
        try:
            yield httpd.server_port, calls, sources
        finally:
            httpd.shutdown()
            t.join(5)


class HiddenUploadReceipt(ClientError):
    """Synthetic client-side interruption, *after* the real HTTP call returned."""


class AttachmentReplayClient(DesktopAssistant):
    """Only observe requests made by the same client functions as the native UI."""
    def __init__(self, port, *, hide_second=False):
        super().__init__(port)
        self.hide_second = hide_second
        self.uploads = []
        self.registrations = 0

    def request(self, path, data=None, *, source_preview=False):
        if data is not None and path.endswith("/attachment-batches"):
            self.registrations += 1
        if data is not None and path.endswith("/files"):
            self.uploads.append((path, data["event_id"]))
        doc = super().request(path, data, source_preview=source_preview)
        if (self.hide_second and data is not None and path.endswith("/files")
                and data["event_id"] == REQUEST_ID + ":1"):
            require(doc["ready"] == 2, "second_source_was_not_committed")
            raise HiddenUploadReceipt("synthetic committed upload receipt withheld")
        return doc


def fixture_sources(directory):
    # The native picker distinguishes identical basenames by selected original;
    # the server never receives directory names.
    paths = []
    for slot, raw in enumerate(FILES, 1):
        folder = directory / f"slot-{slot}"
        folder.mkdir()
        path = folder / ATTACHMENT_NAME
        path.write_bytes(raw)
        paths.append(path)
    return paths


def accepted_turn(body):
    last = body["messages"][-1]
    return last["role"] == "assistant" and bool(last.get("text")) and last["text"] not in (MODEL_ERROR, OFFLINE)


def conversation(port, client, calls):
    page, headers = request(port, "/assistant", page=True)
    require(b"/api/assistant" in page and "Content-Security-Policy" in headers, "web_assistant_entry")
    alpha = client.request(ROOT + "/threads", {"title": "Synthetic conversation"})["id"]
    beta = request(port, ROOT + "/threads", {"title": "Synthetic conversation"})["id"]
    a, b = ROOT + "/threads/" + alpha, ROOT + "/threads/" + beta
    require(accepted_turn(client.chat(alpha, ALPHA)), "native_first_answer")
    require(accepted_turn(request(port, b, {"text": BETA})), "web_second_answer")
    memory = client.request(ROOT + "/memory", {"text": OLD})
    require(accepted_turn(request(port, a, {"text": "fixture-continuation"})), "web_continues_native")
    users, notes = calls[-1]
    require(users == [ALPHA, "fixture-continuation"] and notes == [OLD], "thread_isolation_and_initial_memory")
    request(port, ROOT + "/memory", {"id": memory["id"], "text": NEW})
    require(accepted_turn(client.chat(alpha, "fixture-after-edit")), "native_continues_web")
    require(calls[-1][1] == [NEW], "memory_edit_in_next_request")
    client.request(ROOT + "/memory", {"id": memory["id"], "delete": True})
    require(accepted_turn(request(port, a, {"text": "fixture-after-revoke"})), "revocation_followup_answer")
    require(calls[-1][1] == [] and BETA not in calls[-1][0], "revoked_memory_excluded_from_next_request")
    require(len(calls) == 5 and client.request(a) == request(port, a), "same_shared_thread_view")
    return a, b


def task_notices(port, key):
    return [row for row in request(port, ROOT)["alerts"] if row.get("task_id") == key]


def receipt_path(db, public):
    key = public["id"]
    require(isinstance(key, str) and re.fullmatch(r"[a-f0-9]{32}", key), "local_receipt_id")
    target = db.parent / (db.name + ".artifacts") / (key + ".md")
    require(str(target) == public["destination"], "fixed_app_delivery_path")
    return target


def approve_delivery(port, db, manifest):
    # Part of this synthetic scenario, not a claim that the model composed the
    # deliverable. Its contents are derived only from verified source hashes.
    report = "# 合成附件交付\n\n" + "".join(f"- {f['filename']}: {f['sha256']}\n" for f in manifest)
    route = ROOT + "/actions"
    proposal = request(port, route, {"title": "Synthetic source receipt", "text": report})
    declined = request(port, route, {"title": "Synthetic rejected alternative", "text": "Never write"})
    good, bad = receipt_path(db, proposal), receipt_path(db, declined)
    require(not good.exists() and not bad.exists() and proposal["state"] == declined["state"] == "pending",
            "preview_has_no_file_effect")
    deny = {"id": declined["id"], "binding": declined["binding"], "approve": False}
    grant = {"id": proposal["id"], "binding": proposal["binding"], "approve": True}
    reject = request(port, route, deny)
    receipt = request(port, route, grant)
    digest = sha256(report.encode()).hexdigest()
    require(receipt["state"] == "written" and receipt["content_sha256"] == digest and
            sha256(good.read_bytes()).hexdigest() == digest, "approved_file_matches_preview")
    require(reject["state"] == "rejected" and not bad.exists(), "rejected_action_no_file")
    return grant, deny, receipt, reject, good, bad


def replay(report, db, target_port, model):
    paths = fixture_sources(db.parent)
    expected = [{"filename": ATTACHMENT_NAME, "sha256": sha256(raw).hexdigest()} for raw in FILES]
    instruction = "核对三份合成材料"
    with model_probe(target_port) as (probe_port, calls, model_sources):
        report["stage"] = "conversation_and_memory"
        with app(db, probe_port, model) as (port, _):
            first_thread, second_thread = conversation(port, DesktopAssistant(port), calls)
            report["scenarios"]["conversation_and_memory"] = {
                "status": "passed", "entries": ["web_http", "native_desktop_http_client"], "threads": 2,
                "requests": len(calls), "memory_next_request": ["saved", "edited", "revoked"],
            }
            report["stage"] = "attachment_restart"
            owner = first_thread.rsplit("/", 1)[-1]
            decoy = second_thread.rsplit("/", 1)[-1]
            before = AttachmentReplayClient(port, hide_second=True)
            batch = ChatAttachmentBatch(owner, instruction, REQUEST_ID, read_chat_attachments(paths, ()))
            receipt = []
            try:
                submit_chat_attachments(before, batch, receipt)
            except HiddenUploadReceipt:
                pass
            else:
                raise NotVerified("interrupted_upload_not_observed")
            require(len(receipt) == 1, "first_party_task_not_registered")
            key = receipt[0]
            partial = before.task(key)
            files_route = before.path(key) + "/files"
            require(before.registrations == 1 and before.uploads == [
                        (files_route, REQUEST_ID + ":0"), (files_route, REQUEST_ID + ":1")]
                    and partial.get("inline_collecting") is True and partial["state"] == "collecting"
                    and partial["ready"] == 2 and not task_notices(port, key)
                    and len(calls) == 5 and not model_sources,
                    "partial_batch_silent_before_restart")
            # A new UI session must rediscover the incomplete task from the
            # original conversation, not reuse the first client's bytes/receipt.
            del batch, receipt

        with app(db, probe_port, model) as (port, _):
            client = AttachmentReplayClient(port)
            rows = chat_attachment_resumes(client, owner)
            require(len(rows) == 1 and not chat_attachment_resumes(client, decoy),
                    "resume_is_scoped_to_original_thread")
            candidate = rows[0]
            require(candidate.task_id == key and candidate.request_id == REQUEST_ID
                    and candidate.instruction == instruction and candidate.manifest == expected
                    and candidate.received == 2, "original_manifest_not_recovered")
            resumed, _ = resume_chat_attachments(client, candidate, read_chat_attachments(paths[2:], ()))
            require(resumed == key and not client.registrations
                    and client.uploads == [(files_route, REQUEST_ID + ":2")],
                    "third_file_resumes_same_batch_once")

            def terminal():
                row = client.task(key)
                return row if row["state"] in ("complete", "failed") else None

            task = wait_for(terminal)
            alerts = task_notices(port, key)
            require(task["state"] == "complete" and "source" not in task and
                    task["result"]["files"] == expected and task["result"]["mode"] == "offline" and
                    len(calls) == 5 and not model_sources and bool(task["result"]["text"]),
                    "restored_attachment_stays_offline_with_all_sources")
            require(len(alerts) == 1 and alerts[0]["outcome"] == "complete", "one_attachment_notice")
            require(client.request(thread_path(owner) + "/task-links")["tasks"] ==
                    [{"task_id": key, "state": "complete", "inline": True}]
                    and not client.request(thread_path(decoy) + "/task-links")["tasks"]
                    and len(client.tasks()) == 1, "one_inline_task_in_original_conversation")
            previews = [client.preview_source(key, index).encode("utf-8") for index in range(len(expected))]
            require(tuple(previews) == FILES, "first_party_source_order_and_originals")
            report["scenarios"]["attachment_restart"] = {
                "status": "passed", "source": "first_party_desktop_http", "files_before_restart": 2,
                "files_in_result": expected, "resource_fetches": 0,
                "uploads_after_restart": len(client.uploads), "original_previews_checked": len(previews),
                "second_upload_receipt_hidden": True, "scoped_to_original_thread": True,
                "attachment_model_requests": len(model_sources), "result_mode": "offline", "notices": 1,
            }
            report["stage"] = "approval_and_delivery"
            grant, deny, receipt, reject, good, bad = approve_delivery(port, db, expected)

        report["stage"] = "post_restart_evidence"
        with app(db, probe_port, model) as (port, _):
            require(task_notices(port, key) == alerts and len(calls) == 5 and not model_sources,
                    "result_notice_durable_not_duplicated")
            require(request(port, "/api/tasks/" + key) == task, "task_result_durable")
            client = DesktopAssistant(port)
            alpha_rows = client.request(first_thread)["messages"]
            beta_rows = request(port, second_thread)["messages"]
            require(len(alpha_rows) == 8 and len(beta_rows) == 2 and
                    [m["text"] for m in alpha_rows if m["role"] == "user"] ==
                    [ALPHA, "fixture-continuation", "fixture-after-edit", "fixture-after-revoke"] and
                    [m["text"] for m in beta_rows if m["role"] == "user"] == [BETA] and
                    not request(port, ROOT)["memory"], "two_threads_and_revocation_survive_restart")
            route = ROOT + "/actions"
            require(request(port, route, grant) == receipt and request(port, route, deny) == reject,
                    "approval_and_rejection_receipts_durable")
            request(port, route, {**deny, "approve": True}, status=400)
            require(list(good.parent.glob("*.md")) == [good] and not bad.exists() and
                    sha256(good.read_bytes()).hexdigest() == receipt["content_sha256"],
                    "approval_retry_does_not_write_twice")
            report["scenarios"]["approval_and_delivery"] = {
                "status": "passed", "approved_state": receipt["state"], "rejected_state": reject["state"],
                "file_sha256": receipt["content_sha256"], "files_written": 1, "receipt_replayed": True,
            }
            request(port, ROOT + "/alerts", {"id": alerts[0]["id"], "dismiss": True})
        with app(db, probe_port, model) as (port, _):
            require(not task_notices(port, key), "dismissed_notice_does_not_reappear")
        report["scenarios"]["attachment_restart"]["dismissal_survived_restart"] = True
        report["scenarios"]["post_restart_evidence"] = {
            "status": "passed", "thread_separation": True, "revoked_memory_absent": True,
            "task_result_reopened": True, "once_only_notice_before_dismissal": True,
        }


def collect(*, target_port=None, model="synthetic-replay"):
    if target_port is not None and (type(target_port) is not int or not 1 <= target_port <= 65535):
        raise ValueError("Expected an explicit isolated loopback port")
    report = {
        "schema": 1, "replay_status": "failed", "fixture_only_inputs": True, "runner_system": platform.system(),
        "inference": "operator_declared_offline_loopback" if target_port else "synthetic_loopback_model",
        "dot_parity": "unverified", "scenarios": {},
        "unverified": {
            "real_messaging_account_and_channel": "unverified",
            "physical_phone_pairing_and_continuation": "unverified",
            "owners_target_windows_machine_and_install": "unverified",
            "actual_browser_and_tk_rendering_in_this_replay": "unverified",
            "production_model_quality_and_model_backend_egress": "unverified",
            "other_proactive_and_external_action_scenarios": "unverified",
        },
        "stage": "workspace_setup",
    }
    try:
        with TemporaryDirectory(prefix="dot-acceptance-synthetic-") as directory:
            replay(report, Path(directory).resolve() / "fixture.sqlite3", target_port, model)
        report["replay_status"] = "passed"
        report.pop("stage")
    except NotVerified as exc:
        report["failed_check"] = exc.args[0]
    except Exception:
        # A provider/local tool exception could contain response or workspace
        # information. The failed stage is observable; raw diagnostics are not.
        report["failed_check"] = "local_runtime_error"
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-model", help="explicit model name on an already isolated offline backend")
    parser.add_argument("--local-model-url", help="literal loopback HTTP URL ending in " + MODEL_PATH)
    parser.add_argument("--confirm-isolated-model", action="store_true",
                        help="attest the backend has no paid/remote upstream and accepts synthetic data")
    args = parser.parse_args(argv)
    target = None
    if args.local_model is not None or args.local_model_url is not None or args.confirm_isolated_model:
        if (not args.confirm_isolated_model or not args.local_model_url or not args.local_model or
                not args.local_model.strip() or len(args.local_model) > 256 or
                any(ord(c) < 32 or ord(c) == 127 for c in args.local_model)):
            parser.error("real model requires both options and --confirm-isolated-model")
        try:
            target = endpoint(args.local_model_url)
        except (ValueError, TypeError):
            parser.error("use a literal numeric 127.0.0.1 HTTP endpoint, with a port and the specified path")
    # The app prints normal startup lines. The CLI leaves stdout for JSON only.
    with redirect_stdout(sys.stderr):
        report = collect(target_port=target, model=args.local_model or "synthetic-replay")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["replay_status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
