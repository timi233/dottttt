"""Fixture-only Tk evidence from installed PYZ against the ordinary installed EXE."""
import argparse
import json
from pathlib import Path
import socket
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
                           "格式正确。连接测试为选做，不影响保存。")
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
    parser.add_argument("phase", choices=PHASES)
    args = parser.parse_args()
    sandbox = args.sandbox.resolve(strict=True)
    if sandbox.name != "Model settings fixture" or not sandbox.parent.name.startswith("dottttt-win-"):
        parser.error("requires the disposable installed smoke profile")
    if args.assistant_port == args.model_port or not all(1 <= port <= 65535
                                                        for port in (args.assistant_port, args.model_port)):
        parser.error("requires two distinct numeric fixture ports")
    exercise_frozen(args.executable.resolve(strict=True), sandbox, args.assistant_port, args.model_port, args.phase)
