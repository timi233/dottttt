"""Run the real Unix desktop and server, with disposable, synthetic data only.

Run on macOS with its native Tk; on Linux pass a private X display such as
xvfb-run -a. This is a source-runtime test, not an installer, phone, or model gate.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import tkinter as tk

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from assistant_desktop import AssistantAPI, AssistantWindow, BASE, thread_path  # noqa: E402
from desktop import ClientError  # noqa: E402

READY = re.compile(rb"^Local Assistant: http://127\.0\.0\.1:([1-9][0-9]{0,4})/[ \t]+\[offline\]\r?$", re.M)
STARTUP_SECONDS = 30
TEST_TEXT = "Unix 主机合成对话，重启后继续。"
REPLY_TEXT = "Unix synthetic continuation after restart."


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def await_value(predicate, *, detail, event_loop=None, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if event_loop is not None:
            event_loop.update()
        if result := predicate():
            return result
        time.sleep(0.025)
    raise RuntimeError(f"Timed out: {detail}")


def mac_startup_stack(proc):
    # Sample only this test's child before it is terminated, without modifying
    # the child startup path or the host's settings.
    if sys.platform != "darwin" or proc.poll() is not None:
        return ""
    try:
        report = subprocess.run(["/usr/bin/sample", str(proc.pid), "1", "1"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=6, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"macOS child sample unavailable: {type(exc).__name__}"
    decoded = report.stdout.decode("utf-8", errors="replace")
    _, sep, graph = decoded.partition("Call graph:")
    return ("macOS child call graph:" + graph[:5000]) if sep else decoded[:1200]


@contextmanager
def running_server(workspace, index):
    diagnostic = workspace / f"server-{index}.log"
    child_env = dict(os.environ, HOME=str(workspace), XDG_CONFIG_HOME=str(workspace / "config"),
                     XDG_DATA_HOME=str(workspace / "data"), PYTHONUTF8="1")
    # Port zero lets the OS allocate an unused loopback port atomically.
    with diagnostic.open("wb") as log:
        proc = subprocess.Popen([
            sys.executable, "-B", "-u", str(ROOT / "server.py"), "--port", "0",
            "--db", str(workspace / "state.sqlite3"),
        ], cwd=workspace, env=child_env, stdout=log, stderr=subprocess.STDOUT)
        try:
            def ready():
                raw = diagnostic.read_bytes()
                if proc.poll() is not None:
                    raise RuntimeError("Server exited before reporting readiness")
                match = READY.search(raw)
                if not match:
                    return None
                api = AssistantAPI(int(match.group(1)))
                try:
                    snapshot = api.request(BASE)
                except (ClientError, OSError):
                    return None
                return api if isinstance(snapshot.get("threads"), list) else None

            try:
                api = await_value(ready, detail="wait for offline loopback HTTP server",
                                  seconds=STARTUP_SECONDS)
            except RuntimeError as exc:
                output = diagnostic.read_bytes()[-2048:].decode("utf-8", errors="replace").strip()
                sample = mac_startup_stack(proc)
                raise RuntimeError(f"CLI start {index} on {sys.platform}: {exc}; "
                                   f"exit={proc.poll()!r}; log={output or '(empty)'}\n{sample}") from exc
            yield api
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


@contextmanager
def running_window(api):
    root = tk.Tk()
    try:
        windowing = str(root.tk.call("tk", "windowingsystem"))
        expected = {"darwin": "aqua", "linux": "x11"}[sys.platform]
        require(windowing == expected, f"Expected {expected} Tk, got {windowing}")
        window = AssistantWindow(root, api)
        await_value(lambda: window.snapshot and root.winfo_viewable(), detail="show and load assistant window",
                    event_loop=root)
        require("离线模式" in window.connection.get(), "Unexpected local connection mode")
        yield root, window
    finally:
        # Bring callbacks to a stop before opening a second Tcl interpreter.
        for job in root.tk.call("after", "info"):
            root.after_cancel(job)
        root.destroy()


def type_and_send(root, window, api, value, expected_count):
    def rendered():
        pane = window.history.get("1.0", "end-1c")
        return value in pane and "send" not in window.active

    window.compose.insert("1.0", value)
    window.send_button.invoke()
    await_value(rendered, detail="show sent message and complete the Tk round-trip", event_loop=root)
    identifier = window.chat_id
    records = api.request(thread_path(identifier))["messages"]
    human = [row["text"] for row in records if row["role"] == "user"]
    require(len(human) == expected_count and human[-1] == value, f"Unexpected stored user records: {human!r}")
    return identifier


def main():
    require(sys.platform in ("linux", "darwin"), "Run this test on Linux or macOS")
    with TemporaryDirectory(prefix="dottttt-unix-runtime-") as directory:
        workspace = Path(directory).resolve()
        with running_server(workspace, 1) as api, running_window(api) as (root, window):
            require(not api.request(BASE)["threads"], "Synthetic database started with data")
            identifier = type_and_send(root, window, api, TEST_TEXT, 1)
        with running_server(workspace, 2) as api, running_window(api) as (root, window):
            await_value(lambda: window.chat_id == identifier and TEST_TEXT in window.history.get("1.0", "end-1c"),
                        detail="restart both server and native client, restore first conversation", event_loop=root)
            require(type_and_send(root, window, api, REPLY_TEXT, 2) == identifier, "Restart created another thread")
            require(len(api.request(BASE)["threads"]) == 1, "Duplicate thread was created")
            require(TEST_TEXT in window.history.get("1.0", "end-1c"), "Earlier text disappeared")
    print(f"Unix runtime passed ({sys.platform}): local server and real Tk; same conversation after server and Tk restart.")


if __name__ == "__main__":
    main()
