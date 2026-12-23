"""Disposable installed PYZ Tk and deterministic offline queue evidence for the ordinary EXE."""
import argparse
import base64
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import stat
import time
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from windows.installed_attachment_edge import FrozenProduct
from windows.mobile_bundle import LOCAL_MODEL_MODULES

PHASES = ("save-local", "save-offline", "restored-offline")
MODEL = "packaged-model-fixture:test"
OFFLINE = "离线模式（未启用模型）"
CONFIGURED = "本机模型已配置（未检查连通性）"
STAGE_PHASE = "stage-offline-queue"
QUEUED_INSTRUCTION = "核对已在离线模式排队的合成附件"
QUEUED_SOURCE = b"Synthetic previous offline attachment; no personal data.\n"
QUEUED_FILE = {"filename": "old-offline-fixture.txt", "sha256": sha256(QUEUED_SOURCE).hexdigest()}


def task_manifest(files):
    return [{name: item[name] for name in QUEUED_FILE} for item in files]


def stage_offline_queue(data, assistant_port, model_port):
    """Use the frozen app's normal writers, with only this test worker paused."""
    from assistant_store import AssistantStore
    from desktop_local_model_dialog import ModelSetupPreview
    from desktop_local_model_settings import LocalModelPreferences, choose_model_launch
    from server import Workbench

    db = data / "assistant.sqlite"
    prefs = LocalModelPreferences(data)
    launch = choose_model_launch(prefs, assistant_port=assistant_port, cli_model=None, cli_url=None)
    assert db.is_file() and launch.source == "offline" and launch.name is None
    config = data / "model-preferences" / "startup-v1.json"
    before = config.read_bytes()
    assert json.loads(before) == {"version": 1, "mode": "offline"}

    def deny_io(*_args, **_kwargs):
        raise AssertionError("the offline staging and save helper must not initiate networking")

    with patch.object(socket, "socket", side_effect=deny_io), \
            patch.object(socket, "getaddrinfo", side_effect=deny_io):
        # Acquire the app's real Workbench lock. The previous EXE exited;
        # keeping this one fixture worker idle makes the old queue deterministic.
        with patch.object(Workbench, "_run", new=lambda _worker: None):
            with closing(Workbench(db, model=None, model_port=model_port)) as offline:
                assert offline.tasks()["tasks"] == [], "use only the empty disposable task profile"
                queued = offline.new({"expected": 1, "instruction": QUEUED_INSTRUCTION})
                assert queued["state"] == "collecting" and queued["files"] == []
                task = queued["batch_id"]
                saved = offline.upload(task, {"event_id": "synthetic-offline-upload",
                                              "filename": QUEUED_FILE["filename"],
                                              "data": base64.b64encode(QUEUED_SOURCE).decode("ascii")})
                assert saved["state"] == "queued" and saved["ready"] == 1 and saved["result"] is None
                assert task_manifest(saved["files"]) == [QUEUED_FILE]
        with closing(AssistantStore(str(db))) as store:
            assert store.alerts() == [], "old queued attachment already produced a notice"
        assert config.read_bytes() == before, "attachment was not staged in an offline preference lifetime"
        # Exactly the next-launch review/confirm path used by the Tk dialog.
        # Its native dialog/buttons are exercised separately in the normal phases.
        choice = ModelSetupPreview(prefs, launch, assistant_port)
        proposed = (True, MODEL, str(model_port))
        assert choice.check(*proposed) is not None
        assert config.read_bytes() == before, "format preview changed the stored offline preference"
        choice.apply(*proposed, confirmed=True)
        assert json.loads(config.read_bytes()) == {"version": 1, "mode": "local",
                                                   "model": MODEL, "port": model_port}
    return task


def stage_frozen_queue(executable, sandbox, assistant_port, model_port):
    required = frozenset((*LOCAL_MODEL_MODULES, "assistant_store", "inbox", "server"))
    mount = FrozenProduct(executable, required=required)
    sys.meta_path.insert(0, mount)
    task = stage_offline_queue(sandbox / "Dottttt" / "data", assistant_port, model_port)
    if not required <= mount.loaded:
        raise RuntimeError("required installed queue and settings modules did not execute")
    # Machine-only output to the smoke hook (never echo a task ID in the runner log).
    print(task)


def check_stage_profile(executable, sandbox):
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise ValueError("staging is reserved for the disposable Windows CI runner")
    runner = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    selected = Path(os.environ["LOCALAPPDATA"])
    temp = sandbox.parent
    install = temp / "Program Files fixture"
    data = sandbox / "Dottttt" / "data"
    if (selected != sandbox or temp.parent != runner or executable != install / "Dottttt.exe"
            or not temp.name.startswith("dottttt-win-") or sandbox.name != "Model settings fixture"):
        raise ValueError("staging requires this installer and its disposable Windows smoke profile")
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    def plain(path, kind, *, optional=False):
        try:
            meta = path.lstat()
        except FileNotFoundError:
            if optional:
                return
            raise
        if not kind(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & reparse:
            raise ValueError("staging data and installer must be plain files and directories")

    for path in (temp, install, sandbox, data.parent, data):
        plain(path, stat.S_ISDIR)
    for path in (executable, data / "assistant.sqlite", data / "assistant.sqlite.service-lock"):
        plain(path, stat.S_ISREG)
    for stem in ("assistant.sqlite", "assistant.sqlite.service-lock"):
        for suffix in ("-wal", "-shm", "-journal"):
            plain(data / (stem + suffix), stat.S_ISREG, optional=True)


def exercise_frozen(executable, sandbox, port, model_port, phase):
    import tkinter as tk
    from tkinter import messagebox, ttk

    required = frozenset((*LOCAL_MODEL_MODULES, "assistant_desktop"))
    mount = FrozenProduct(executable, required=required)
    sys.meta_path.insert(0, mount)
    from assistant_desktop import AssistantAPI, AssistantWindow
    from desktop_local_model_dialog import LocalModelDialog
    from desktop_local_model_settings import LocalModelPreferences, choose_model_launch

    data = sandbox / "Dottttt" / "data"
    assert (data / "assistant.sqlite").is_file(), "only use the launched fixture profile"
    config = data / "model-preferences" / "startup-v1.json"
    expected_state = {"save-local": "missing", "save-offline": "configured", "restored-offline": "offline"}[phase]
    configured = phase == "save-offline"
    prefs = LocalModelPreferences(data)
    launch = choose_model_launch(prefs, assistant_port=port, cli_model=None, cli_url=None)
    assert launch.source == ("saved" if configured else expected_state)
    assert launch.attachment_review_mode == "off", "ordinary Windows attachment model remains unavailable by default"
    client = AssistantAPI(port)

    def labels(widget):
        for child in widget.winfo_children():
            if isinstance(child, ttk.Label):
                yield child
            yield from labels(child)

    def connect_literal(address, timeout=None, source_address=None, **_kwargs):
        assert address == ("127.0.0.1", port) and source_address is None, "unexpected native connection"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect(address)
            return sock
        except BaseException:
            sock.close()
            raise

    with patch.object(socket, "create_connection", side_effect=connect_literal), \
            patch.object(socket, "getaddrinfo", side_effect=AssertionError("no native DNS in fixture")):
        root = tk.Tk()
        dialog = None
        try:
            view = AssistantWindow(root, client)
            expected_badge = f"127.0.0.1:{port}  ·  " + (CONFIGURED if configured else OFFLINE)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                root.update()
                if view.connection.get() == expected_badge:
                    break
                time.sleep(.04)
            assert view.connection.get() == expected_badge, "bad installed native model-mode wording"
            assert any(label.winfo_viewable() and str(label.cget("textvariable")) == str(view.connection)
                       for label in labels(root)), "model-mode string was not bound to a visible native badge"
            assert prefs.load().status == expected_state
            if phase != "restored-offline":
                dialog = LocalModelDialog(root, prefs, launch, port)
                root.update()
                headline = ("当前助手：本机模型已配置，未检查是否可用。" if configured else
                            "当前助手：离线模式，未启用本机模型。")
                assert any(label.winfo_viewable() and label.cget("text") == headline
                           for label in labels(dialog.window))
                assert dialog.save_button.instate(["disabled"])
                assert dialog.review_mode.get() == "off", "attachment model must remain explicitly disabled"
                assert dialog.test_button.instate(["disabled"]), "an unchecked setting allowed a connection test"
                assert any(label.winfo_viewable() and str(label.cget("textvariable")) == str(dialog.service_detail)
                           for label in labels(dialog.window)), "connection status was not visible"
                assert dialog.service_detail.get() == "未测试连接。", "opening the dialog changed connection status"
                before = config.read_bytes() if config.exists() else None
                dialog.toggle.invoke()
                if not configured:
                    dialog.name_field.insert(0, MODEL)
                    dialog.port_field.delete(0, "end")
                    dialog.port_field.insert(0, str(model_port))
                dialog.check_button.invoke()
                preview = ("格式正确：下次保持离线。" if configured else
                           "格式正确。连接测试为选做，不影响保存。 附件问答：关闭。")
                assert dialog.detail.get() == preview + " 保存后仅在下次手动启动时生效。", (
                    f"{phase}: wrong next-launch format preview")
                assert dialog.test_button.instate(["disabled"] if configured else ["!disabled"]), (
                    f"{phase}: the optional connection action had the wrong state")
                assert dialog.service_detail.get() == "未测试连接。", f"{phase}: format check implied a connection"
                assert (config.read_bytes() if config.exists() else None) == before, "preview wrote a preference"
                with patch.object(messagebox, "askyesno", return_value=False) as confirm:
                    dialog.save_button.invoke()
                    confirm.assert_called_once()
                assert (config.read_bytes() if config.exists() else None) == before
                with patch.object(messagebox, "askyesno", return_value=True) as confirm:
                    dialog.save_button.invoke()
                    confirm.assert_called_once()
                expected = {"version": 1, "mode": "offline"}
                if not configured:
                    expected.update(mode="local", model=MODEL, port=model_port)
                assert json.loads(config.read_bytes()) == expected, "wrong disposable model configuration"
                assert view.connection.get() == expected_badge, "save changed the live badge"
            assert client.request("/api/assistant")["model_enabled"] is configured, "live EXE changed without restart"
        finally:
            if dialog is not None:
                dialog.close()
            for job in root.tk.splitlist(root.tk.call("after", "info")):
                root.after_cancel(job)
            root.destroy()
    if not required <= mount.loaded:
        raise RuntimeError("required installed model modules did not execute")
    print(f"Installed PYZ Tk + live EXE model phase: {phase} (no provider request).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("sandbox", type=Path)
    parser.add_argument("assistant_port", type=int)
    parser.add_argument("model_port", type=int)
    parser.add_argument("phase", choices=(*PHASES, STAGE_PHASE))
    args = parser.parse_args()
    sandbox = args.sandbox.resolve(strict=True)
    if sandbox.name != "Model settings fixture" or not sandbox.parent.name.startswith("dottttt-win-"):
        parser.error("requires the disposable installed smoke profile")
    if args.assistant_port == args.model_port or not all(1 <= port <= 65535
                                                        for port in (args.assistant_port, args.model_port)):
        parser.error("requires two distinct numeric fixture ports")
    executable = args.executable.resolve(strict=True)
    if args.phase == STAGE_PHASE:
        try:
            if args.sandbox != sandbox or args.executable != executable:
                raise ValueError("staging requires canonical fixture paths")
            check_stage_profile(executable, sandbox)
        except (OSError, KeyError, ValueError) as exc:
            parser.error(str(exc) if isinstance(exc, ValueError) else "cannot verify staging fixture paths")
        stage_frozen_queue(executable, sandbox, args.assistant_port, args.model_port)
    else:
        exercise_frozen(executable, sandbox, args.assistant_port, args.model_port, args.phase)
