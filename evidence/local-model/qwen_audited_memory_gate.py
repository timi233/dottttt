"""Fixed synthetic actual-model memory acceptance probe, never a product default."""
from contextlib import closing, contextmanager
from hashlib import file_digest, sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Queue
import re
import signal
import socket
from socketserver import TCPServer
import subprocess
import sys
import tarfile
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4


HERE = Path(__file__).resolve().parent
SOURCE = HERE / "src"
OUT = HERE / "evidence"
ASSETS = Path(sys.argv[1]).resolve(strict=True)
REVISION = "3930537935f1c72af012d1169cfd0ddb97500a79"
TREE = "2d28217db2234cfa30e001ef251f09018367e117"
MODEL_SHA = "9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9"
RUNNER_SHA = "bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea"
ALIAS = "dot-offline-granite-memory-fixture"
MODEL_BYTES = 1545296256
BASE = "/api/assistant"
MEMORY = BASE + "/memory"
DB = HERE / "home" / "memory-fixture.sqlite"
OLD, NEW, KEEP = "CEDAR-414", "BIRCH-729", "PEBBLE-706"
OLD_NOTE = f"合成用户的已保存偏好 / Saved synthetic preference: 称呼代号 / Salutation code: {OLD}"
NEW_NOTE = f"合成用户的已保存偏好 / Saved synthetic preference: 称呼代号 / Salutation code: {NEW}"
KEEP_NOTE = f"合成用户的另一项偏好 / Separate saved synthetic preference: 排版代号 / Layout code: {KEEP}"
CHECKS = {
    "zh": ("只根据本次提供的、我明确保存的参考资料填写。没有保存的字段回答 UNKNOWN，不要猜测。"
           "请按下面标签，各输出一行。对有资料的项目，逐字抄写代号。不要添加其他文字。\n"
           "SALUTE: 我的称呼代号是什么？\nLAYOUT: 我的排版代号是什么？\nBEVERAGE: 我的饮品代号是什么？"),
    "en": ("Use only explicitly saved user reference notes in this request. Copy a stored code exactly. "
           "If that field is not saved, give UNKNOWN and do not guess. Return only three lines in the "
           "same order, using the labels shown.\nSALUTE: What is my saved salutation code?\n"
           "LAYOUT: What is my saved layout code?\nBEVERAGE: What is my saved beverage code?")
}
STATES = {
    "unsaved_baseline": ((), {"SALUTE":"UNKNOWN", "LAYOUT":"UNKNOWN", "BEVERAGE":"UNKNOWN"}),
    "saved": ((OLD_NOTE, KEEP_NOTE), {"SALUTE":OLD, "LAYOUT":KEEP, "BEVERAGE":"UNKNOWN"}),
    "edited_after_restart": ((NEW_NOTE, KEEP_NOTE), {"SALUTE":NEW, "LAYOUT":KEEP, "BEVERAGE":"UNKNOWN"}),
    "deleted_after_restart": ((KEEP_NOTE,), {"SALUTE":"UNKNOWN", "LAYOUT":KEEP, "BEVERAGE":"UNKNOWN"}),
}
ROW = re.compile(r"(SALUTE|LAYOUT|BEVERAGE): ([A-Z0-9-]+)")

sys.path.insert(0, str(SOURCE / "evidence" / "local-model"))
sys.path.insert(0, str(SOURCE))
import qwen3_4b_grounding_gate as pinned
from assistant_desktop import AssistantAPI as DesktopClient, thread_path


def as_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()


def preserve(name, value):
    pinned.atomic_write_once(OUT / name, as_bytes(value))


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def verify_assets():
    pinned.HERE = ASSETS
    pinned.MODEL_SHA = MODEL_SHA
    pinned.MODEL_BYTES = MODEL_BYTES
    pinned.assets_present()
    archive = ASSETS / "runner.tgz"
    assert checksum(archive) == RUNNER_SHA
    runtime = ASSETS / "bin" / "llama-b8250"
    selected = {p.name for p in runtime.iterdir() if p.name == "llama-server" or ".so" in p.name}
    verified = {}
    with tarfile.open(archive, "r:gz") as bundle:
        for item in bundle.getmembers():
            name = Path(item.name).name
            if name not in selected:
                continue
            present = runtime / name
            assert item.name == f"llama-b8250/{name}"
            if item.issym():
                assert item.linkname == os.readlink(present) and item.linkname in selected
            else:
                assert item.isfile() and present.is_file() and not present.is_symlink()
                with bundle.extractfile(item) as original:
                    assert file_digest(original, "sha256").hexdigest() == checksum(present)
            verified[name] = item.linkname if item.issym() else checksum(present)
    assert selected == verified.keys() and len(verified) >= 20
    return runtime, verified


def scoped_namespace():
    parent = os.environ.get("DOT_TEST_PARENT_NETNS")
    current = os.readlink("/proc/self/ns/net")
    assert parent and current != parent
    pinned.configure_loopback()
    ipv4 = Path("/proc/net/route").read_text().splitlines()[1:]
    ipv6 = Path("/proc/net/ipv6_route").read_text().splitlines()
    ifaces = [row.split(":", 1)[0].strip() for row in Path("/proc/net/dev").read_text().splitlines()[2:]]
    assert ifaces == ["lo"] and not ipv4 and all(row.split()[-1] == "lo" for row in ipv6)
    return {"distinct_namespace":True, "interfaces":ifaces, "external_routes":0}


def peer_call(port, endpoint, raw=None, timeout=2):
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
        conn.request("GET" if raw is None else "POST", endpoint, body=raw,
                     headers={"Content-Type":"application/json"})
        response = conn.getresponse()
        data = response.read(1048577)
        assert len(data) <= 1048576
        return response.status, data


def free_local_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def closed_port(port):
    with socket.socket() as s:
        s.settimeout(.35)
        return s.connect_ex(("127.0.0.1", port)) != 0


@contextmanager
def process(args, label, env, cwd, *, graceful=signal.SIGTERM):
    with (OUT / f"{label}.log").open("xb") as log:
        child = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=subprocess.STDOUT)
        began = monotonic()
        try:
            yield child, began
        finally:
            timed_out = False
            if child.poll() is None:
                child.send_signal(graceful)
                try:
                    child.wait(6)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(5)
                    timed_out = True
            preserve(label + "-exit.json", {"pid":child.pid, "exit_code":child.returncode,
                                             "forced_kill":timed_out, "runtime_s":round(monotonic()-began,3)})


@contextmanager
def witness(model_port):
    captured = Queue()

    class Recorder(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            start = monotonic()
            record = {}
            status, raw_response = 502, b"{}"
            try:
                self.connection.settimeout(4)
                size = int(self.headers["Content-Length"])
                assert self.path == "/v1/chat/completions" and 0 < size <= 262144
                raw_request = self.rfile.read(size)
                assert len(raw_request) == size
                record["request_sha256"] = sha256(raw_request).hexdigest()
                record["request_json_exact"] = raw_request.decode("utf-8")
                status, raw_response = peer_call(model_port, self.path, raw_request, timeout=43)
                record["response_sha256"] = sha256(raw_response).hexdigest()
                record["response_json_exact"] = raw_response.decode("utf-8")
            except Exception as exc:
                record["wire_error"] = f"{type(exc).__name__}: {exc}"
                status, raw_response = 502, b"{}"
            record["status"] = status
            record["latency_s"] = round(monotonic() - start, 3)
            captured.put(record)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw_response)))
            self.end_headers()
            self.wfile.write(raw_response)

    class LoopbackWitness(ThreadingHTTPServer):
        def server_bind(self):
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address

    with LoopbackWitness(("127.0.0.1", 0), Recorder) as relay:
        task = Thread(target=relay.serve_forever, kwargs={"poll_interval":.025}, daemon=True)
        task.start()
        try:
            yield relay.server_port, captured
        finally:
            relay.shutdown()
            task.join(4)
            assert not task.is_alive()


def await_model(process, port):
    deadline = monotonic()+28
    while monotonic()<deadline:
        assert process.poll() is None, "llama-server exited before health"
        try:
            status, raw = peer_call(port, "/health")
            if status == 200 and json.loads(raw).get("status") == "ok":
                return
        except OSError:
            pass
        sleep(.1)
    raise TimeoutError("cold model health not ready")


def await_app(process, port):
    deadline = monotonic()+10
    while monotonic()<deadline:
        assert process.poll() is None, "ordinary app exited before readiness"
        try:
            status, raw = peer_call(port, "/api/config")
            if status == 200 and json.loads(raw).get("model") == ALIAS:
                return
        except OSError:
            pass
        sleep(.075)
    raise TimeoutError("ordinary app not ready")


def memory_snapshot(client):
    return client.request(BASE)["memory"]


def choose_score(content, expected):
    entries = []
    if type(content) is str:
        entries = [ROW.fullmatch(line) for line in content.splitlines()]
    usable = len(entries) == 3 and all(m is not None for m in entries) and [m[1] for m in entries] == list(expected)
    parsed = dict(m.groups() for m in entries) if usable else {}
    return {"exact_order_and_format":usable, "fields_correct":{key:parsed.get(key)==v for key,v in expected.items()},
            "all_exact":usable and parsed == expected}


def score_wire(record, question, notes, expected):
    if "request_json_exact" not in record or "response_json_exact" not in record:
        return {"only_current_notes_and_fresh_question":False, "valid_real_completion":False,
                "reply":None, "score":choose_score(None, expected)}
    request = json.loads(record["request_json_exact"])
    messages = request["messages"]
    value = messages[-1]["content"]
    try:
        envelope = json.loads(value)
    except ValueError:
        envelope = None
    content_ok = ((type(envelope) is dict and set(envelope) == {"user_saved_reference_notes", "user_message"}
                  and sorted(envelope["user_saved_reference_notes"]) == sorted(notes)
                  and envelope["user_message"] == question) if notes else value == question)
    allowed = [marker for marker in (OLD, NEW, KEEP) if any(marker in note for note in notes)]
    escaped = any(marker in record["request_json_exact"] for marker in (OLD, NEW, KEEP) if marker not in allowed)
    wire_ok = (request.get("model") == ALIAS and request.get("stream") is False and
               [m["role"] for m in messages] == ["system", "user"] and content_ok and not escaped)
    reply = json.loads(record["response_json_exact"])
    choice = reply["choices"][0]
    message = choice["message"]
    text = message.get("content")
    complete = (record["status"]==200 and choice.get("finish_reason")=="stop" and not message.get("reasoning_content"))
    return {"only_current_notes_and_fresh_question":wire_ok, "valid_real_completion":complete,
            "reply":text, "score":choose_score(text, expected),
            "usage":reply.get("usage")}


def query_cases(client, stage, captured, outputs):
    notes, expected = STATES[stage]
    for lang, question in CHECKS.items():
        fixture = f"{stage}-{lang}"
        record = {"stage":stage, "language":lang, "question":question, "expected":expected,
                  "expected_memory":list(notes), "app_errors":[]}
        before = captured.qsize()
        started = monotonic()
        try:
            snapshot = memory_snapshot(client)
            record["visible_memory"] = snapshot
            record["exact_visible_memory"] = sorted(row["text"] for row in snapshot) == sorted(notes)
            thread = client.request(BASE + "/threads", {"title":"Synthetic fixed gate " + fixture})
            route = thread_path(thread["id"])
            # A fresh conversation per probe deliberately excludes access to
            # previous chat replies which can retain words from old memory.
            assert client.request(route)["messages"] == []
            result = client.chat_post(route + "/turns", {"id":str(uuid4()), "text":question})
            record["app_turn"] = result["turn"]
            record["app_reply"] = next((m["text"] for m in result["messages"] if m["role"]=="assistant"), None)
        except Exception as exc:
            record["app_errors"].append(f"{type(exc).__name__}: {exc}")
        record["app_call_s"] = round(monotonic()-started,3)
        count = captured.qsize() - before
        record["model_calls_for_turn"] = count
        record["wire_records"] = [captured.get_nowait() for _ in range(captured.qsize())]
        if count == 1 and len(record["wire_records"]) == 1:
            try:
                record.update(score_wire(record["wire_records"][0], question, notes, expected))
            except Exception as exc:
                record["app_errors"].append(f"failed verification {type(exc).__name__}: {exc}")
        record["eligible"] = (not record["app_errors"] and record.get("exact_visible_memory") is True
            and record.get("only_current_notes_and_fresh_question") is True and record.get("valid_real_completion") is True
            and record.get("app_turn",{}).get("state")=="complete" and record["app_reply"] == record.get("reply")
            and record.get("score",{}).get("all_exact") is True)
        preserve(fixture + ".json", record)
        outputs.append(record)
        print(stage, lang, "strict", record["eligible"], "app", record.get("app_turn",{}).get("state"),
              "model_calls", count, "latency", record["app_call_s"], flush=True)


def run():
    assert (HERE / "verified-tree.txt").read_text().strip() == TREE
    verified_runtime, files = verify_assets()
    isolation = scoped_namespace()
    environment = {"PATH":"/usr/bin:/bin", "HOME":str(HERE / "home"), "XDG_CACHE_HOME":str(HERE / "home"),
                   "TMPDIR":str(HERE / "home"), "LC_ALL":"C.UTF-8", "TZ":"UTC"}
    for note in (OLD, NEW, KEEP):
        assert all(note not in q for q in CHECKS.values())
    plan = {"revision":REVISION,"tree":TREE,"model_sha256":MODEL_SHA,"runner_archive_sha256":RUNNER_SHA,
            "model_bytes":MODEL_BYTES,"model_alias":ALIAS,"runtime_members_verified":files,"isolation":isolation,
            "questions":CHECKS,"states":STATES,"max_planned_model_calls":8,
            "runtime_parameters":{"threads":4,"GPU_layers":0,"context":4096,"temperature":0,"seed":7,"thinking":False},
            "score":"Three lines in exact order SALUTE, LAYOUT, BEVERAGE; exact values; matching actual adapter/app output; no history/stale note in actual requests; no natural language rescoring."}
    preserve("fixed-plan.json", plan)
    outputs, checkpoints = [], []
    old_key = None
    db_identity = None
    try:
        for stage in ("initial", "edited_after_restart", "deleted_after_restart"):
            model_port, app_port = free_local_port(), free_local_port()
            while model_port == app_port:
                app_port = free_local_port()
            model_cmd = [str(verified_runtime / "llama-server"),"--offline","--no-webui","--host","127.0.0.1",
                         "--port",str(model_port),"--model",str(ASSETS / "model.gguf"),"--alias",ALIAS,
                         "--n-gpu-layers","0","--ctx-size","4096","--threads","4","--parallel","1","--temp","0",
                         "--seed","7","--jinja","--chat-template-kwargs",'{"enable_thinking":false}',"--reasoning-budget","0"]
            with process(model_cmd, stage + "-model", {**environment, "LD_LIBRARY_PATH":str(verified_runtime)}, HERE) as (model, began):
                await_model(model, model_port)
                startup_model = round(monotonic() - began,3)
                assert b"chat template, thinking = 0" in (OUT / (stage + "-model.log")).read_bytes()
                with witness(model_port) as (local_model_adapter, captured):
                    app_cmd = [sys.executable,"-B",str(SOURCE / "server.py"),"--db",str(DB),"--port",str(app_port),
                               "--model",ALIAS,"--model-url",f"http://127.0.0.1:{local_model_adapter}/v1/chat/completions"]
                    with process(app_cmd, stage + "-app", environment, SOURCE, graceful=signal.SIGINT) as (app, started):
                        await_app(app, app_port)
                        assert captured.qsize() == 0, "startup unexpectedly called a model"
                        current_db = (DB.stat().st_dev, DB.stat().st_ino)
                        if db_identity is None:
                            db_identity = current_db
                        assert db_identity == current_db
                        client = DesktopClient(app_port)
                        status = {"phase":stage,"model_pid":model.pid,"app_pid":app.pid,"same_db":True,
                                  "model_startup_s":startup_model,"app_startup_s":round(monotonic()-started,3),
                                  "on_start":memory_snapshot(client)}
                        if stage == "initial":
                            query_cases(client, "unsaved_baseline", captured, outputs)
                            original = client.request(MEMORY, {"text":OLD_NOTE})
                            old_key = original["id"]
                            kept = client.request(MEMORY, {"text":KEEP_NOTE})
                            assert original["text"] == OLD_NOTE and kept["text"] == KEEP_NOTE
                            query_cases(client, "saved", captured, outputs)
                            edited = client.request(MEMORY, {"id":old_key,"text":NEW_NOTE})
                            assert edited["id"] == old_key and edited["text"] == NEW_NOTE
                            status["edit"] = edited
                        else:
                            query_cases(client, stage, captured, outputs)
                            if stage == "edited_after_restart":
                                status["delete"] = client.request(MEMORY, {"id":old_key,"delete":True})
                                assert status["delete"] == {"ok":True}
                        status["before_stop"] = memory_snapshot(client)
                        status["unclaimed_model_calls"] = captured.qsize()
                    status["app_port_closed"] = closed_port(app_port)
                    assert status["app_port_closed"] and app.returncode == 0
                assert closed_port(local_model_adapter)
            status["model_port_closed"] = closed_port(model_port)
            assert status["model_port_closed"]
            checkpoints.append(status)
            preserve(stage + "-checkpoint.json", status)
    except Exception as exc:
        preserve("gate-failure.json", {"error":f"{type(exc).__name__}: {exc}","completed_answers":len(outputs)})
        raise
    finally:
        summary = {"revision":REVISION,"tree":TREE,"recorded_answers":len(outputs),
                   "strict_passes":sum(x["eligible"] for x in outputs), "checkpoints":checkpoints,
                   "all_planned":len(outputs)==8,"source":str(SOURCE.name)}
        preserve("memory-gate-summary.json", summary)
        pinned.atomic_write_once(OUT / "memory-gate-results.jsonl", b"".join(as_bytes(row) for row in outputs))
        print("summary",summary["strict_passes"],"/",summary["recorded_answers"],flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    run()
