"""Read-only rollout decision: characterize current shared-model wiring.

All writes go to synthetic private TemporaryDirectory profiles. This
standalone evidence is not a production or release gate; its observations
describe this baseline, not desired future behavior.
"""
from base64 import b64encode
from contextlib import closing
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE
from assistant_store import AssistantStore
from desktop_local_model_settings import LocalModelPreferences, ModelSetting
import server
import unix_launcher
import windows_launcher


DOC = b"probe-fixture: 731\n"
MODEL = ModelSetting("only-synthetic-local-fixture", 21934)


def _initialize(db):
    store = AssistantStore(str(db))
    store.close()


def _same_directory_control(root):
    shared = root / "two-named-profiles"
    separate = root / "separate-profile"
    shared.mkdir(mode=0o700)
    separate.mkdir(mode=0o700)
    db_a, db_b = [unix_launcher._database(shared / name) for name in ("alpha.sqlite", "bravo.sqlite")]
    db_c = unix_launcher._database(separate / "charlie.sqlite")
    assert db_a != db_b
    for db in (db_a, db_b, db_c):
        _initialize(db)
    prefs_a = LocalModelPreferences(db_a.parent)
    prefs_b = LocalModelPreferences(db_b.parent)
    prefs_c = LocalModelPreferences(db_c.parent)
    assert all(prefs.load().status == "missing" for prefs in (prefs_a, prefs_b, prefs_c))
    prefs_a.save(MODEL, checked=prefs_a.load(), confirmed=True)
    assert prefs_b.load().selection == MODEL, "Directory binding no longer crosses these two names"
    assert prefs_c.load().status == "missing", "Different directory should remain isolated"
    return True


def _queued_attachment(db):
    _initialize(db)
    # Stage the legal batch through the real Workbench intake, but keep the
    # first generation's worker stopped so it remains queued at shutdown.
    with patch.object(server.Workbench, "_run", new=lambda _self: None):
        workbench = server.Workbench(db)
        try:
            task = workbench.new({"instruction": "Summarize the synthetic note", "expected": 1})
            status = workbench.upload(task["batch_id"], {"event_id": "fixture-file-event",
                "filename": "fixture.txt", "data": b64encode(DOC).decode("ascii")})
            assert status["state"] == "queued"
            return status["batch_id"]
        finally:
            workbench.close()


def _wait(get, expected):
    due = time.monotonic() + 8
    while time.monotonic() < due:
        state = get()
        if state["state"] == "complete":
            assert state["result"]["mode"] == expected
            return
        assert state["state"] != "failed"
        time.sleep(.04)
    raise AssertionError("fixture never settled")


def _ordinary_offline_control(root):
    db = root / "offline.sqlite"
    task = _queued_attachment(db)
    called = Event()

    def would_dispatch(*_args):
        called.set()
        raise AssertionError("offline control attempted model dispatch")

    with patch.object(server, "ask_model", new=would_dispatch):
        instance = server.Workbench(db)
        try:
            _wait(lambda: instance.status(task), "offline")
            assert not called.is_set()
        finally:
            instance.close()
    return True


def _ordinary_windows_source_launch_control(root):
    # The Windows launcher source is invoked unchanged. On Debian this is not
    # evidence for installed Windows/Tk/ACL, only its actual wiring into the
    # host-independent backend. Replace GUI drawing but do not generate actions.
    app_data = root / "windows-localappdata"
    folder = app_data / "Dottttt" / "data"
    folder.mkdir(mode=0o700, parents=True)
    db = folder / "assistant.sqlite"
    task = _queued_attachment(db)
    prefs = LocalModelPreferences(folder)
    prefs.save(MODEL, checked=prefs.load(), confirmed=True)
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
        assert port != MODEL.port
    asked = []

    def would_dispatch(endpoint_port, model_name, _instruction, files):
        # This fake hook is the provider-call boundary; it sends nothing.
        assert (endpoint_port, model_name) == (MODEL.port, MODEL.name)
        assert len(files) == 1 and files[0]["正文"].encode("utf-8") == DOC
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as read:
            outcome = read.execute("SELECT outcome FROM workbench_tasks WHERE id=?", (task,)).fetchone()
        assert outcome == ("running",)
        asked.append(True)
        return "Only a synthetic result"

    def observe_ready(actual_port, _web, *, phone_setup_context, model_setup):
        assert actual_port == port and model_setup[1].source == "saved"
        api = AssistantAPI(actual_port)
        assert api.request(BASE)["model_enabled"] is True
        # Read only; no new task, confirm, chat or provider check.
        _wait(lambda: api.request("/api/tasks/" + task), "local-model")

    with patch.dict(os.environ, {"LOCALAPPDATA": str(app_data)}), \
            patch.object(windows_launcher, "run_gui", new=observe_ready), \
            patch.object(server, "ask_model", new=would_dispatch), \
            patch("tkinter.messagebox.showerror", side_effect=AssertionError("launch unexpectedly failed")):
        assert windows_launcher.main(["--port", str(port)]) == 0
    assert asked == [True], "Expected exactly one synthetic attempt from the previous queue"
    return True


def main():
    # This proof performs one ordinary test-app loopback connection; the fake
    # provider is never a socket. Fail closed outside a sealed Linux namespace.
    parent_network = os.environ.get("DOT_PREFLIGHT_PARENT_NETWORK")
    current_network = os.readlink("/proc/self/ns/net")
    interfaces = Path("/proc/self/net/dev").read_text().splitlines()[2:]
    if (not parent_network or parent_network == current_network
            or {line.split(":", 1)[0].strip() for line in interfaces} != {"lo"}):
        raise RuntimeError("Requires a separately sealed Linux loopback namespace")
    with TemporaryDirectory(prefix="dot-unix-model-preflight-") as directory:
        root = Path(directory).resolve()
        assert _same_directory_control(root)
        assert _ordinary_offline_control(root)
        assert _ordinary_windows_source_launch_control(root)
    print("Observed: same-folder distinct DBs share the existing preference helper's settings; different folders do not.")
    print("Observed: the offline comparison completed the old queued file without a model.")
    print("Observed: unchanged Windows launcher source on Linux picked the saved setting; the old queued file reached running at exactly one synthetic model call and finished in local-model mode without any new owner action.")
    print("No real model, credentials, installation, device or profile touched.")


if __name__ == "__main__":
    main()
