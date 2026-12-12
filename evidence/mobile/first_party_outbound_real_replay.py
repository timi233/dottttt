"""One opt-in genuine local-model outbound round trip; not production or CI.

Run only in the disposable lo-only namespace with the already verified local
Granite/b8250 bundle and Chromium. No downloads, user data, remote model,
certificate exceptions or deployment. The regular fast fixture is unchanged.
"""
from contextlib import closing
from hashlib import sha256
from http import client
import json
import os
from pathlib import Path
import re
import select
import socket
import ssl
import subprocess
import sys
from time import monotonic, sleep
from types import MappingProxyType

from playwright.sync_api import expect

from assistant_store import AssistantStore
from evidence.mobile.outbound_coordinator_fixture import Dispatch, FixtureScope
from evidence.mobile.outbound_desktop_handoff_fixture import FixtureApproval, open_adapter, open_fixture_owner
from evidence.mobile.outbound_tls_roundtrip_fixture import DESK_HEADER, LOCAL_WORKER, PHONE, WORK, require_isolation
from evidence.mobile.test_outbound_tls_roundtrip_browser import OutboundChromiumRoundTrip, listeners_for
from mobile_loopback_text_provider import LocalMobileTextUnavailable, LoopbackMobileTextProvider
from mobile_model_context import MobileModelContext


ROOT = Path(__file__).resolve().parents[2]
MODEL_SHA = "9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9"
ARCHIVE_SHA = "bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea"
ALIAS = "dot-outbound-granite-b8250"
HOST = "127.0.0.1"
ENDPOINT = "/v1/chat/completions"
EXEC_LIMIT = 18
VERSION = "build: 8250 (0beb8db3a)"
_DONE = re.compile(r"(?m)done request: POST /v1/chat/completions 127\.0\.0\.1 (\d{3})\s*$")
EXPECTED = "WREN631 | CARD619"
PROMPT = (
    "Use only this fictional fixture record.\n"
    "Source: CARD619\n"
    "Token: WREN631\n"
    "Return the token and then the source, separated by a space, a vertical bar, and a space. "
    "Return exactly one line, without Markdown, labels, or other words."
)
_OWNER = sha256(b"outbound-real-replay-synthetic-approval-v1").digest()


def _j(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def _verify_network():
    if not __debug__:
        raise RuntimeError("verification cannot run with assertions optimized out")
    require_isolation()
    original = os.environ.get("DOT_TEST_PARENT_NETNS")
    assert original and original != os.readlink("/proc/self/ns/net")
    assert not Path("/proc/self/net/route").read_text().splitlines()[1:]
    assert all(line.split()[-1] == "lo" for line in Path("/proc/self/net/ipv6_route").read_text().splitlines())


def _verified_bundle(assets):
    # Reuse the earlier archive/hash/ELF-member pin verifier, without downloads.
    sys.path.insert(0, str(ROOT / "evidence" / "local-model"))
    from three_file_bilingual_gate import verify_runtime, MODEL_SHA as known_model
    from qwen3_4b_grounding_gate import RUNNER_SHA
    assert (known_model, RUNNER_SHA) == (MODEL_SHA, ARCHIVE_SHA)
    verify_runtime(assets)
    return assets / "bin" / "llama-b8250" / "llama-server"


def worker(db, ca, broker_port, model_port, thread, turn):
    """Explicit separate worker, exact broker plus one model POST, no socket binds."""
    _verify_network()
    approved_broker = (HOST, int(broker_port))
    approved_model = (HOST, int(model_port))
    assert approved_broker != approved_model
    counters = {"model_connections": 0, "model_posts": 0, "provider_calls": 0}

    def audit(event, args):
        if event == "socket.bind":
            raise PermissionError("the evidence desktop never binds")
        if event == "socket.connect":
            target = args[1]
            if target not in (approved_broker, approved_model):
                raise PermissionError("only the two pinned literal-loopback endpoints")
            if target == approved_model:
                counters["model_connections"] += 1
                if counters["model_connections"] != 1:
                    raise PermissionError("fixture allows only one model connection")

    def never_listen(*_args, **_kwargs):
        raise PermissionError("the evidence desktop never listens")

    sys.addaudithook(audit)
    socket.socket.listen = never_listen
    original_request = client.HTTPConnection.request

    def scoped_request(connection, method, url, body=None, headers=None, *, encode_chunked=False):
        if (connection.host, connection.port) == approved_model:
            packet = json.loads(body)
            if (type(connection) is not client.HTTPConnection or method != "POST" or url != ENDPOINT
                    or encode_chunked or type(packet) is not dict
                    or set(packet) != {"model", "stream", "max_tokens", "messages"}
                    or packet["model"] != ALIAS or packet["stream"] is not False
                    or type(packet["max_tokens"]) is not int or not 1 <= packet["max_tokens"] <= 1536
                    or type(packet["messages"]) is not list or len(packet["messages"]) != 2
                    or packet["messages"][0].get("role") != "system"
                    or packet["messages"][1] != {"role": "user", "content": PROMPT}):
                raise PermissionError("unapproved inference envelope")
            counters["model_posts"] += 1
            if counters["model_posts"] != 1:
                raise PermissionError("fixture allows only one model POST")
        return original_request(connection, method, url, body, headers or {}, encode_chunked=encode_chunked)

    # Checks actual request bytes just before the normal HTTP code writes
    # them; does not replace the connection, response or inference.
    client.HTTPConnection.request = scoped_request
    trust = ssl.create_default_context(cafile=ca)

    def ask_broker(op, body=None):
        with closing(client.HTTPSConnection(*approved_broker, timeout=3, context=trust)) as conn:
            conn.request("POST", WORK + op, body=_j({} if body is None else body),
                         headers={"Content-Type": "application/json", DESK_HEADER: LOCAL_WORKER})
            with closing(conn.getresponse()) as response:
                raw = response.read(32768 + 513)
                if (len(raw) > 32768 + 512 or response.getheader("Content-Type") != "application/json"
                        or response.getheader("Cache-Control") != "no-store"):
                    raise ValueError("bad bounded fixture reply")
                return response.status, json.loads(raw)

    with closing(AssistantStore(db)) as store:
        scope = FixtureScope("fixture-workspace", "fixture-phone", thread, turn)
        owner = object()
        digest = sha256(PROMPT.encode()).digest()
        control = open_fixture_owner(enabled=True, store=store, scope=scope, owner_identity=owner,
                                     verified_fixture_owner=_OWNER, prompt_sha256=digest)
        approval = control.approve(owner, FixtureApproval(scope, digest, _OWNER, 1), confirmed=True)
        model = LoopbackMobileTextProvider(ALIAS, int(model_port), enabled=True, timeout_seconds=EXEC_LIMIT)
        timing, failure = [], []

        def invoke(text):
            if text != PROMPT or timing or counters["provider_calls"]:
                raise ValueError("unapproved or duplicate invocation")
            print("model-ready-to-dispatch", flush=True)
            if sys.stdin.readline().strip() != "continue":
                return None
            started = monotonic()
            counters["provider_calls"] += 1
            try:
                context = MobileModelContext((MappingProxyType({"role": "user", "text": text}),))
                return model(context)
            except LocalMobileTextUnavailable as exc:
                failure.append(exc.reason)
                return None
            finally:
                timing.append(round(monotonic() - started, 3))

        adapter = open_adapter(enabled=True, store=store, owner=control, synthetic_provider=invoke)
        assert ask_broker("connect") == (200, {"state": "online"})
        print("desktop-connected", flush=True)
        until = monotonic() + 12
        while monotonic() < until:
            code, selected = ask_broker("poll")
            assert code == 200
            if selected == {"state": "empty"}:
                sleep(.05)
                continue
            assert set(selected) == {"state", "text"} and selected["state"] == "ready"
            text = selected["text"]
            admitted = adapter.accept(approval, scope, Dispatch(object(), text))
            assert admitted is not None and not admitted.ack.duplicate and admitted.ack.state == "saved_not_started"
            assert ask_broker("saved") == (200, {"state": "saved"})
            assert ask_broker("begin") == (200, {"state": "processing"})
            completed = adapter.run_fresh(approval, scope, text, admitted._fresh)
            reply = adapter.read(approval, scope, text) if completed == "complete" else None
            code, _ = ask_broker("finish", {"text": reply})
            print(json.dumps({"worker": "settled", "broker_status": code, **counters,
                              "provider_seconds": timing[0] if timing else None,
                              "provider_failure": failure[0] if failure else None}), flush=True)
            sys.stdin.readline()
            ask_broker("disconnect")
            return
        raise TimeoutError("approved fixture turn did not arrive")


def provider_log(file):
    raw = file.read_text(encoding="utf-8", errors="replace")
    return VERSION in raw, [int(value) for value in _DONE.findall(raw)]


def launch(assets, demo):
    binary = _verified_bundle(assets)
    with closing(socket.socket()) as reserve:
        reserve.bind((HOST, 0))
        port = reserve.getsockname()[1]
    log = demo.temp / "real-provider-synthetic.log"
    args = [str(binary), "--offline", "--no-webui", "--host", HOST, "--port", str(port),
            "--model", str(assets / "model.gguf"), "--alias", ALIAS, "--n-gpu-layers", "0",
            "--ctx-size", "4096", "--threads", "4", "--parallel", "1", "--temp", "0",
            "--seed", "7", "--jinja", "--reasoning-budget", "0"]
    home = demo.temp / "real-provider-empty-home"
    home.mkdir()
    started = monotonic()
    with log.open("wb") as output:
        process = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT,
            env={"PATH": os.defpath, "HOME": str(home), "LC_ALL": "C.UTF-8",
                 "LD_LIBRARY_PATH": str(binary.parent)})
    demo.addCleanup(_stop_server, process)
    while monotonic() - started < 24:
        if process.poll() is not None:
            raise RuntimeError("pinned provider exited before health readiness")
        try:
            with closing(client.HTTPConnection(HOST, port, timeout=.5)) as http:
                http.request("GET", "/health")
                with closing(http.getresponse()) as result:
                    if result.status == 200 and json.loads(result.read(1024)) == {"status": "ok"}:
                        assert provider_log(log) == (True, [])
                        assert listeners_for(process.pid) == [f"0100007F:{port:04X}"]
                        return port, log, round(monotonic() - started, 3)
        except (OSError, client.HTTPException, ValueError):
            pass
        sleep(.1)
    raise TimeoutError("pinned provider did not become ready")


def _stop_server(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(4)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(3)


def _receive_stats(worker):
    ready, _, _ = select.select([worker.stdout], [], [], EXEC_LIMIT + 5)
    if not ready:
        raise TimeoutError("worker did not complete the one bounded call")
    return json.loads(worker.stdout.readline())


def main(assets):
    _verify_network()
    demo = OutboundChromiumRoundTrip()
    facts = {"expected": EXPECTED, "model_sha256": MODEL_SHA, "runner_sha256": ARCHIVE_SHA, "pass": False}
    stage = "setup"
    try:
        demo.setUp()
        stage = "verified local asset and provider startup"
        model_port, log, facts["provider_ready_seconds"] = launch(Path(assets).resolve(strict=True), demo)
        stage = "browser and outbound desktop"
        page = demo.page(demo.browser(), width=390)
        worker_child = subprocess.Popen([sys.executable, "-B", "-m",
            "evidence.mobile.first_party_outbound_real_replay", "--worker", str(demo.db), str(demo.ca),
            str(demo.server.server_port), str(model_port), demo.scope.thread, demo.scope.turn], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        demo.addCleanup(demo._cleanup_worker, worker_child)
        demo.line(worker_child, "desktop-connected")
        demo.status(page, "电脑已连接")
        began = monotonic()
        assert demo.send(page, PROMPT) == 200
        demo.line(worker_child, "model-ready-to-dispatch")
        demo.status(page, "电脑已保存，处理中")
        assert demo.retained() == ([("user", PROMPT)], ("running", 1))
        assert listeners_for(worker_child.pid) == []
        assert demo.send(page, PROMPT) == 200  # Stable replay while dispatch is held.
        assert demo.retained() == ([("user", PROMPT)], ("running", 1))
        stage = "one genuine inference"
        demo.signal(worker_child, "continue")
        got = _receive_stats(worker_child)
        facts["worker"] = got
        facts["backend_http"] = provider_log(log)[1]
        facts["actual"] = demo.retained()[0][-1][1] if len(demo.retained()[0]) == 2 else None
        assert got["worker"] == "settled" and got["broker_status"] == 200
        assert facts["actual"] == EXPECTED
        assert demo.retained() == ([("user", PROMPT), ("assistant", EXPECTED)], ("complete", 1))
        stage = "browser result and replay"
        expect(page.locator("#reply")).to_have_text(EXPECTED, timeout=7000)
        demo.status(page, "已回复")
        facts["send_to_browser_reply_seconds"] = round(monotonic() - began, 3)
        page.get_by_role("button", name="确认收到").tap()
        demo.status(page, "已确认收到")
        assert demo.send(page, PROMPT) == 200
        demo.status(page, "已确认收到")
        demo.signal(worker_child, "stop")
        assert worker_child.wait(3) == 0
        assert demo.retained() == ([("user", PROMPT), ("assistant", EXPECTED)], ("complete", 1))
        with closing(AssistantStore(demo.db)) as reopened:
            assert [(row["role"], row["text"]) for row in reopened.history(demo.thread)] == [
                ("user", PROMPT), ("assistant", EXPECTED)]
        assert provider_log(log) == (True, [200])
        assert (got["provider_calls"], got["model_connections"], got["model_posts"]) == (1, 1, 1)
        assert demo.bridge.events[PHONE + "send"] == 3 and demo.bridge.events[WORK + "finish"] == 1
        assert demo.bridge.core._text is None and demo.bridge.core._reply is None and not demo.outside
        facts["backend_http"] = provider_log(log)[1]
        facts["pass"] = True
        facts["replay"] = "no extra model request or database turn before read or after acknowledgement"
        return 0
    except Exception as exc:
        facts["failed_stage"] = stage
        facts["failure_type"] = type(exc).__name__
        return 1
    finally:
        demo.doCleanups()
        print(json.dumps(facts, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 8 and sys.argv[1] == "--worker":
        worker(*sys.argv[2:])
    elif len(sys.argv) == 2:
        raise SystemExit(main(sys.argv[1]))
    else:
        raise SystemExit("supply the verified local asset folder, or use the internal evidence worker")
