"""Isolated Linux replay: paired TLS chat talks to the existing real local model."""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

from test_first_party_host_text_tls import FirstPartyHostTextTLS, listen, REPLY_ROUTE, SEND_ROUTE, _closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-model"))
import qwen3_4b_grounding_gate as gate

MARKER = "BIRCH679"
PROMPT = f"Respond with exactly {MARKER}. No explanations."


def main(assets):
    gate.HERE = Path(assets).resolve(strict=True)
    gate.MODEL_SHA = "9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9"
    gate.MODEL_BYTES = 1545296256
    gate.assets_present()
    gate.configure_loopback()
    (binary,) = gate.HERE.glob("bin/**/llama-server")
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = [str(binary), "--offline", "--no-webui", "--host", "127.0.0.1",
            "--port", str(port), "--model", str(gate.HERE / "model.gguf"),
            "--alias", "synthetic-host", "--n-gpu-layers", "0", "--ctx-size", "4096",
            "--threads", "4", "--parallel", "1", "--temp", "0", "--seed", "7",
            "--jinja", "--reasoning-budget", "0"]
    with subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env={**os.environ, "LD_LIBRARY_PATH": str(binary.parent)}) as process:
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("local model exited")
                try:
                    if gate.request(port, "/health").get("status") == "ok":
                        break
                except (OSError, AssertionError):
                    pass
                time.sleep(.2)
            else:
                raise RuntimeError("local model did not become ready")

            demo = FirstPartyHostTextTLS()
            try:
                demo.setUp()
                start = time.monotonic()
                with listen(demo.cert, demo.key, demo.app, demo.work, port) as (wire, workspace, control):
                    phone, owner = demo.pair_programmatic(workspace)
                    ref = demo.allow_with_test_handoff(control, owner)
                    data = {"thread_id": demo.shared, "operation_id": str(uuid4()),
                            "prompt": PROMPT, "consent_reference": ref}
                    expected = (200, {"state": "complete"})
                    assert demo.post(wire, SEND_ROUTE, phone, data) == expected
                    end = time.monotonic()
                    assert demo.post(wire, SEND_ROUTE, phone, data) == expected
                    assert demo.post(wire, REPLY_ROUTE, phone, data) == (200, {"text": MARKER})
                    assert control.revoke(owner, demo.shared, confirmed=True)
                    assert demo.post(wire, REPLY_ROUTE, phone, data) == (403, {"status": "denied"})
                with _closing(demo.db) as reopened:
                    shared = [(m["role"], m["text"]) for m in reopened.history(demo.shared)]
                    assert shared[-2:] == [("user", PROMPT), ("assistant", MARKER)] and len(shared) == 3
                    assert len(reopened.history(demo.other)) == 1
                print(json.dumps({"model": "Granite 3.2 2B Q4_K_M", "model_sha256": gate.MODEL_SHA,
                                  "synthetic_reply": MARKER, "send_end_to_end_s": round(end-start, 3),
                                  "replay_did_not_duplicate_chat": True, "revoked_read_denied": True,
                                  "restart_preserved_same_thread": True}), flush=True)
            finally:
                demo.doCleanups()
        finally:
            process.terminate()
            try:
                process.wait(4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main(sys.argv[1])
