"""Model runners. botd only ever needs: one prompt in, the final assistant text out.

- OmpRpcRunner: `omp --mode rpc` as a child process, NDJSON over stdio.
  Every run is a fresh, unsaved session (`--no-session`), which is the context
  strategy for scheduled jobs: nothing carries over except the files we inject.
- OmpPrintRunner: `omp -p` one-shot fallback (argument order unverified, see README).
- FakeRunner: scripted answers for tests and dry runs.

Wire contract (from oh-my-pi docs/rpc.md, read 2026-12-12):
  stdout first emits {"type":"ready",...}; we send
  {"id":"p1","type":"prompt","message":...}; a {"type":"response","id":"p1",...}
  acknowledges, then exactly one {"type":"prompt_result","id":"p1","status":...}
  ends the prompt. We then send {"id":"t1","type":"get_last_assistant_text"}.
"""
from dataclasses import dataclass, field
import json
import os
import queue
import shutil
import subprocess
import threading
import time


@dataclass
class RunRequest:
    model: str
    prompt: str
    tools: list = field(default_factory=list)   # [] -> --no-tools
    timeout: float = 600
    cwd: str | None = None
    label: str = ""


@dataclass
class RunResult:
    ok: bool
    text: str = ""
    error: str = ""
    duration: float = 0.0
    meta: dict = field(default_factory=dict)


class Runner:
    name = "base"

    def run(self, request: RunRequest) -> RunResult:  # pragma: no cover - interface
        raise NotImplementedError


class FakeRunner(Runner):
    """Returns queued answers (str, RunResult, or callable(request)) in order."""
    name = "fake"

    def __init__(self, answers=None, default="VERDICT: ok"):
        self.answers = list(answers or [])
        self.default = default
        self.requests = []
        self._lock = threading.Lock()

    def run(self, request):
        with self._lock:
            self.requests.append(request)
            answer = self.answers.pop(0) if self.answers else self.default
        if callable(answer):
            answer = answer(request)
        if isinstance(answer, RunResult):
            return answer
        return RunResult(ok=True, text=str(answer))


def _split_model(model):
    if "/" not in model:
        return None, model
    provider, model_id = model.split("/", 1)
    return provider, model_id


def _base_args(omp, request):
    args = [omp]
    args += ["--model", request.model]
    if request.tools:
        args += ["--tools", ",".join(request.tools)]
    else:
        args += ["--no-tools"]
    return args


class OmpRpcRunner(Runner):
    name = "omp-rpc"

    def __init__(self, omp="omp", extra_args=(), env=None):
        self.omp = omp
        self.extra_args = list(extra_args)
        self.env = env

    def command(self, request):
        base = _base_args(self.omp, request)
        return base[:1] + ["--mode", "rpc", "--no-session", "--no-ui"] + base[1:] + self.extra_args

    def run(self, request):
        started = time.monotonic()
        deadline = started + request.timeout
        exe = shutil.which(self.omp) if os.sep not in self.omp else self.omp
        if not exe:
            return RunResult(False, error=f"找不到 omp 可执行文件：{self.omp}")
        cmd = self.command(request)
        cmd[0] = exe
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                    bufsize=1, cwd=request.cwd, env=self.env)
        except OSError as exc:
            return RunResult(False, error=f"启动 omp 失败：{exc}")
        frames = queue.Queue()
        stderr_tail = []

        def pump_stdout():
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    frames.put(json.loads(line))
                except json.JSONDecodeError:
                    frames.put({"type": "_garbage", "line": line[:500]})
            frames.put(None)

        def pump_stderr():
            for line in proc.stderr:
                stderr_tail.append(line.rstrip())
                del stderr_tail[:-40]

        threading.Thread(target=pump_stdout, daemon=True).start()
        threading.Thread(target=pump_stderr, daemon=True).start()

        def send(obj):
            proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def wait_for(predicate, what):
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"等待 {what} 超时")
                try:
                    frame = frames.get(timeout=min(remaining, 1.0))
                except queue.Empty:
                    continue
                if frame is None:
                    raise EOFError(f"omp 在 {what} 之前退出")
                if frame.get("type") == "response" and frame.get("success") is False:
                    raise RuntimeError(f"omp 拒绝命令 {frame.get('command')}: {frame.get('error')}")
                if predicate(frame):
                    return frame

        meta = {}
        timed_out = False
        try:
            ready = wait_for(lambda f: f.get("type") == "ready" or (
                f.get("type") == "notice" and f.get("level") == "error"), "ready")
            if ready.get("type") == "notice":
                raise RuntimeError(ready.get("message", "omp 启动报错"))
            send({"id": "p1", "type": "prompt", "message": request.prompt})
            result = wait_for(lambda f: f.get("type") == "prompt_result" and f.get("id") == "p1",
                              "prompt_result")
            meta["status"] = result.get("status")
            if result.get("status") != "completed":
                err = result.get("error") or {}
                raise RuntimeError(f"模型回合状态 {result.get('status')}: {err.get('message', '')}")
            send({"id": "t1", "type": "get_last_assistant_text"})
            resp = wait_for(lambda f: f.get("type") == "response" and f.get("id") == "t1",
                            "get_last_assistant_text")
            text = _assistant_text(resp.get("data"))
            return RunResult(True, text=text, duration=time.monotonic() - started, meta=meta)
        except (TimeoutError, EOFError, RuntimeError, OSError, ValueError) as exc:
            if isinstance(exc, TimeoutError):
                timed_out = True
                try:
                    send({"id": "a1", "type": "abort"})
                except OSError:
                    pass
            tail = "\n".join(stderr_tail[-10:])
            return RunResult(False, error=f"{exc}" + (f"\nstderr: {tail}" if tail else ""),
                             duration=time.monotonic() - started, meta=meta)
        finally:
            _shutdown(proc, grace=2 if timed_out else 10)


def _assistant_text(data):
    # Shape of get_last_assistant_text's data is not spelled out in docs/rpc.md:
    # accept a bare string or an object with a text field.
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in ("text", "assistantText", "content"):
            if isinstance(data.get(key), str):
                return data[key]
    if data is None:
        return ""
    raise ValueError(f"无法识别 get_last_assistant_text 的返回：{str(data)[:200]}")


def _shutdown(proc, grace=10):
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()   # documented: closing stdin is an orderly shutdown
    except OSError:
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class OmpPrintRunner(Runner):
    """`omp -p` fallback. UNVERIFIED: whether the prompt is -p's value or a positional."""
    name = "omp-print"

    def __init__(self, omp="omp", extra_args=(), env=None):
        self.omp = omp
        self.extra_args = list(extra_args)
        self.env = env

    def run(self, request):
        started = time.monotonic()
        cmd = _base_args(self.omp, request) + ["--no-session"] + self.extra_args + ["-p", request.prompt]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                 timeout=request.timeout, cwd=request.cwd, env=self.env)
        except FileNotFoundError:
            return RunResult(False, error=f"找不到 omp 可执行文件：{self.omp}")
        except subprocess.TimeoutExpired:
            return RunResult(False, error="omp -p 超时", duration=time.monotonic() - started)
        if out.returncode != 0:
            return RunResult(False, error=f"omp -p 退出码 {out.returncode}: {out.stderr[-1000:]}",
                             duration=time.monotonic() - started)
        return RunResult(True, text=out.stdout.strip(), duration=time.monotonic() - started)


def make_runner(spec):
    kind = (spec or {}).get("kind", "omp-rpc")
    omp = spec.get("omp", "omp")
    extra = spec.get("extra_args", [])
    if kind == "omp-rpc":
        return OmpRpcRunner(omp, extra)
    if kind == "omp-print":
        return OmpPrintRunner(omp, extra)
    if kind == "fake":
        return FakeRunner(default=spec.get("answer", "（假运行器）一切正常。\nVERDICT: ok"))
    raise ValueError(f"未知 runner.kind: {kind}")
