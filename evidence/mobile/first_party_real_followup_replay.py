"""Opt-in real-model multi-turn control; isolated Linux loopback, synthetic data."""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from test_mobile_first_party_history_host import NativeHistoryHostTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "local-model"))
import qwen3_4b_grounding_gate as gate

CODE = "MOSS482"
FIRST = f"My synthetic workshop access code is {CODE}. Reply only OK."
FOLLOW = "What is my synthetic workshop access code from my previous message? Reply with only the code. If no prior message provided a code, reply UNKNOWN."


def scenario(port, selected):
    demo = NativeHistoryHostTest()
    reviews = []
    try:
        demo.setUp()

        def review(context):
            reviews.append(context.current_text)
            return demo.select(context, FIRST)

        host = demo.open(port, review if selected else None)
        _, cookie = demo.pair(host)
        prior = demo.complete(host, cookie, FIRST)
        assert demo.reply(host, cookie, prior)[0] == 200
        following = demo.complete(host, cookie, FOLLOW)
        status, result = demo.reply(host, cookie, following)
        assert status == 200 and type(result.get("text")) is str
        assert demo.send(host, cookie, following) == (200, {"state": "complete"})
        assert len(demo.app.history(demo.thread)) == 4
        assert len(reviews) == int(selected) and (not selected or reviews == [FOLLOW])
        return result["text"]
    finally:
        demo.doCleanups()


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
    cmd = [str(binary), "--offline", "--no-webui", "--host", "127.0.0.1", "--port", str(port),
           "--model", str(gate.HERE / "model.gguf"), "--alias", "synthetic", "--n-gpu-layers", "0",
           "--ctx-size", "4096", "--threads", "4", "--parallel", "1", "--temp", "0", "--seed", "7",
           "--jinja", "--reasoning-budget", "0"]
    with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env={**os.environ, "LD_LIBRARY_PATH": str(binary.parent)}) as process:
        try:
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("model exited before readiness")
                try:
                    if gate.request(port, "/health").get("status") == "ok":
                        break
                except (OSError, AssertionError):
                    pass
                time.sleep(.2)
            else:
                raise RuntimeError("local model failed to become ready")
            baseline = scenario(port, False)
            selected = scenario(port, True)
            print(json.dumps({"model": "Granite 3.2 2B Q4_K_M", "model_sha256": gate.MODEL_SHA,
                              "control_without_approved_history": baseline,
                              "with_exact_approved_previous_user_message": selected,
                              "control_unknown": baseline == "UNKNOWN",
                              "history_exact_match": selected == CODE,
                              "replay_no_duplicate": True}), flush=True)
            return 0 if baseline == "UNKNOWN" and selected == CODE else 1
        finally:
            process.terminate()
            try:
                process.wait(4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
