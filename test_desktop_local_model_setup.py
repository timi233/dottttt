"""Real installed source entry/local service, no model access, and native-only gate."""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory, mkstemp
from unittest import TestCase, skipUnless
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, local_model_status
from desktop_local_model_dialog import LocalModelDialog, ModelSetupPreview
from desktop_local_model_settings import (
    DEFAULT_MODEL_URL, LocalModelPreferences, ModelLaunch, ModelSetting,
    _FILENAME, _FOLDER, _new_private_folder, _remove_original_stage,
    _stage_identity, _windows_new_stage, choose_model_launch, preview_model_setting,
)
from mobile_desktop_phone_setup import _LocalPaths
import windows_launcher as launcher


def available_port():
    with closing(socket.socket()) as reserve:
        reserve.bind(("127.0.0.1", 0))
        return reserve.getsockname()[1]


class TestLocalModelSetup(TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(TemporaryDirectory(prefix="dot-model-settings-"))).resolve()
        self.prefs = LocalModelPreferences(self.data)
        self.folder = self.data / _FOLDER
        self.file = self.folder / _FILENAME

    def test_native_badge_distinguishes_configuration_from_preview_and_connectivity(self):
        self.assertEqual(local_model_status(True), "本机模型已配置（未检查连通性）")
        self.assertIn("离线模式", local_model_status(False))
        self.assertIn("未确认", local_model_status(None))
        self.assertNotIn("已连接", local_model_status(True))

    def test_check_never_touches_model_or_creates_settings(self):
        with patch("socket.create_connection", side_effect=AssertionError("preview must not open a socket")), \
                patch.object(launcher, "Backend", side_effect=AssertionError("preview must not restart")):
            setup = ModelSetupPreview(self.prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing"), 8765)
            value = setup.check(True, "local-fixture:7b", "11434")
            self.assertEqual(value.url, DEFAULT_MODEL_URL)
            self.assertFalse(self.folder.exists())
            with self.assertRaisesRegex(ValueError, "未保存"):
                setup.apply(True, "local-fixture:7b", "11434", confirmed=False)
            with self.assertRaisesRegex(ValueError, "未保存"):
                setup.apply(True, "different", "11434", confirmed=True)
            setup.invalidate()
            with self.assertRaisesRegex(ValueError, "未保存"):
                setup.apply(True, "local-fixture:7b", "11434", confirmed=True)
            self.assertFalse(self.folder.exists())

    def test_only_plain_local_model_name_and_bounded_numeric_port(self):
        for value in ("https://remote.invalid", "127.0.0.1:4326/v1", r"C:\models\x",
                      "../child", "example/foo?one=two", "\x00", "sk-placeholder",
                      "hf_not-a-model", "A" * 97, "a\nb", "a b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                preview_model_setting(enabled=True, name=value, port="11434", assistant_port=8765)
        for port in ("", "0", "+11434", "011434", "65536", "８０", "80\n", "8765", 11434, True):
            with self.subTest(port=port), self.assertRaises(ValueError):
                preview_model_setting(enabled=True, name="synthetic:test", port=port, assistant_port=8765)
        self.assertEqual(preview_model_setting(enabled=True, name="org/fixture-test:Q4_K_M",
                                              port="8080", assistant_port=8765).port, 8080)
        self.assertIsNone(preview_model_setting(enabled=False, name="ignored", port="ignored", assistant_port=8765))

    def test_atomic_save_overwrite_restore_offline_and_stale_review(self):
        original = self.prefs.load()
        one, two = ModelSetting("synthetic:one", 22451), ModelSetting("synthetic:two", 22452)
        self.assertEqual(original.status, "missing")
        self.prefs.save(one, checked=original, confirmed=True)
        loaded = self.prefs.load()
        self.assertEqual(loaded.selection, one)
        self.assertEqual(json.loads(self.file.read_bytes()),
                         {"version": 1, "mode": "local", "model": one.name, "port": one.port})
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.prefs.save(two, checked=original, confirmed=True)
        old = self.file.read_bytes()
        with patch("desktop_local_model_settings.os.replace", side_effect=OSError("synthetic unavailable")), \
                self.assertRaisesRegex(ValueError, "未保存"):
            self.prefs.save(two, checked=loaded, confirmed=True)
        self.assertEqual(self.file.read_bytes(), old)
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        self.prefs.save(two, checked=loaded, confirmed=True)
        self.assertEqual(self.prefs.load().selection, two)
        self.prefs.save(None, checked=self.prefs.load(), confirmed=True)
        self.assertEqual(self.prefs.load().status, "offline")
        self.assertEqual(json.loads(self.file.read_bytes()), {"version": 1, "mode": "offline"})

    def test_attachment_format_roundtrip_next_launch_only_and_cli_never_inherits(self):
        def start(port=8765, model=None, url=None):
            return choose_model_launch(LocalModelPreferences(self.data), assistant_port=port,
                                       cli_model=model, cli_url=url)

        with patch("socket.socket", side_effect=AssertionError("settings must not connect")):
            current = start()
            for mode in ("off", "gbnf", "json", "off"):
                proposal = ModelSetupPreview(self.prefs, current, 8765)
                value = proposal.check(True, "fixture", "31194", mode)
                before = self.prefs.load()
                with self.assertRaises(ValueError):
                    proposal.apply(True, "fixture", "31194", "json" if mode != "json" else "off", confirmed=True)
                self.assertEqual(self.prefs.load(), before)
                proposal.apply(True, "fixture", "31194", mode, confirmed=True)
                self.assertEqual(self.prefs.load().selection, value)
                self.assertEqual(current.attachment_review_mode, "off")
                self.assertEqual(start().attachment_review_mode, mode)
                self.assertEqual(start(31194).attachment_review_mode, "off")
                self.assertEqual(start(model="fixture", url=value.url).attachment_review_mode, "off")
                profile = json.loads(self.file.read_bytes())
                self.assertEqual(profile["version"], 1 if mode == "off" else 2)
                if mode != "off":
                    self.assertEqual(profile["attachment_review_mode"], mode)

    def test_attachment_format_corrupt_or_unreviewed_never_loads_or_overwrites(self):
        self.prefs.save(ModelSetting("sample", 31194, "gbnf"), checked=self.prefs.load(), confirmed=True)
        profile = json.loads(self.file.read_bytes())
        with patch("desktop_local_model_settings.os.replace", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(ValueError):
                self.prefs.save(ModelSetting("sample", 31194, "json"), checked=self.prefs.load(), confirmed=True)
        self.assertEqual(json.loads(self.file.read_bytes()), profile)
        self.assertEqual(list(self.folder.iterdir()), [self.file])
        for changes in ({"version": 1}, {"attachment_review_mode": True}, {"attachment_review_mode": None},
                        {"attachment_review_mode": "GBNF"}, {"attachment_review_mode": ["json"]},
                        {"grammar": True}, {"mode": "offline"}):
            self.file.write_text(json.dumps({**profile, **changes}))
            self.assertEqual(self.prefs.load().status, "invalid")
            launch = choose_model_launch(self.prefs, assistant_port=8765, cli_model=None, cli_url=None)
            self.assertIsNone(launch.name)
            self.assertEqual(launch.attachment_review_mode, "off")
        self.file.write_text(json.dumps({k: v for k, v in profile.items() if k != "attachment_review_mode"}))
        self.assertEqual(self.prefs.load().status, "invalid")

    def test_invalid_configuration_never_probes_or_gets_overwritten(self):
        self.prefs.save(None, checked=self.prefs.load(), confirmed=True)
        bad_values = (b'{"version":1,"mode":"local","port":8100,"model":"ok","key":"private"}',
                      b'{"version":1,"version":2,"mode":"offline"}',
                      b'{"version":true,"mode":"offline"}',
                      b'{"version":1,"mode":"local","port":true,"model":"ok"}',
                      b'{"version":1,"mode":"local","port":9000,"model":"http://elsewhere"}',
                      b"x" * 513)
        for value in bad_values:
            with self.subTest(length=len(value)):
                self.file.write_bytes(value)
                current = self.prefs.load()
                self.assertEqual(current.status, "invalid")
                launch = choose_model_launch(self.prefs, assistant_port=8765, cli_model=None, cli_url=None)
                self.assertEqual((launch.name, launch.source), (None, "invalid"))
                with self.assertRaisesRegex(ValueError, "未保存"):
                    self.prefs.save(ModelSetting("new", 9001), checked=current, confirmed=True)
                self.assertEqual(self.file.read_bytes(), value)

    def test_explicit_cli_takes_precedence_and_does_not_load_saved_profile(self):
        with patch.object(self.prefs, "load", side_effect=AssertionError("must not consult stale or invalid pref")):
            from_url = choose_model_launch(self.prefs, assistant_port=8765, cli_model=None,
                                           cli_url="http://127.0.0.1:11435/v1/chat/completions")
            from_model = choose_model_launch(self.prefs, assistant_port=8765, cli_model="cli-profile", cli_url=None)
            self.assertEqual((from_url.name, from_url.source), (None, "cli"))
            self.assertEqual((from_model.name, from_model.url, from_model.source),
                             ("cli-profile", DEFAULT_MODEL_URL, "cli"))
        self.prefs.save(ModelSetting("synthetic:test", 12345), checked=self.prefs.load(), confirmed=True)
        result = choose_model_launch(self.prefs, assistant_port=12345, cli_model=None, cli_url=None)
        self.assertEqual((result.name, result.source), (None, "port_conflict"))

    @skipUnless(os.name == "posix", "POSIX link construction fixture")
    def test_linked_path_or_profile_never_read_or_overwritten(self):
        outside = self.data / "outside"
        outside.mkdir(0o700)
        claimed = outside / _FILENAME
        keep = b'{"version":1,"mode":"offline"}'
        claimed.write_bytes(keep)
        claimed.chmod(0o600)
        self.folder.symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.prefs.load().status, "unavailable")
        with self.assertRaisesRegex(ValueError, "未保存"):
            self.prefs.save(None, checked=self.prefs.load(), confirmed=True)
        self.assertEqual(claimed.read_bytes(), keep)
        self.folder.unlink()
        self.folder.mkdir(0o700)
        os.link(claimed, self.file)
        self.assertEqual(self.prefs.load().status, "unavailable")
        self.file.unlink()
        self.file.symlink_to(claimed)
        self.assertEqual(self.prefs.load().status, "unavailable")
        self.assertEqual(claimed.read_bytes(), keep)

    def test_stage_cleanup_does_not_remove_a_replaced_path(self):
        stage = self.data / "test-original"
        other = self.data / "test-other"
        stage.write_bytes(b"original staging object")
        other.write_bytes(b"other synthetic contents")
        expected = _stage_identity(stage.lstat())
        os.replace(other, stage)
        _remove_original_stage(stage, expected)
        self.assertEqual(stage.read_bytes(), b"other synthetic contents")
        _remove_original_stage(stage, _stage_identity(stage.lstat()))
        self.assertFalse(stage.exists())

    @staticmethod
    def _private_windows_shape(path, *, directory):
        from mobile_windows_private_acl import _ACL, _Native, _private_sddl
        native = _Native()
        owner = native.user_sid()
        handle = native.open(str(path), read_acl=True)
        try:
            descriptor = native.sddl(handle)
            shape = _ACL.fullmatch(descriptor)
            return {
                "canonical_descriptor": shape is not None,
                "owner_current": shape[1] == owner if shape else None,
                "private_policy": _private_sddl(descriptor, owner, directory=directory),
                "single_link": native.info(handle)[1] == 1,
            }
        finally:
            native.close(handle)

    @skipUnless(os.name == "nt", "actual fixed-volume NTFS protection check")
    def test_created_windows_profile_and_file_both_have_verified_private_acl(self):
        phase, report = "app_data_guard", {}
        try:
            with ExitStack() as pins:
                guard = _LocalPaths(pins)
                guard.check(self.data, directory=True)
                phase = "directory_creation"
                _new_private_folder(self.folder)
                phase = "directory_security"
                report["directory"] = self._private_windows_shape(self.folder, directory=True)
                guard.check(self.folder, directory=True, private=True)
                phase = "legacy_stage_shape"
                fd, legacy_file = mkstemp(prefix=".legacy-evidence-", dir=self.folder)
                os.close(fd)
                report["legacy_stage"] = self._private_windows_shape(legacy_file, directory=False)
                Path(legacy_file).unlink()
                phase = "explicit_stage_creation"
                fresh = self.folder / ".explicit-evidence-file"
                fd = _windows_new_stage(fresh)
                with os.fdopen(fd, "wb") as output:
                    identity = _stage_identity(os.fstat(output.fileno()))
                    output.write(b"synthetic marker")
                    output.flush()
                    os.fsync(output.fileno())
                phase = "explicit_stage_security"
                report["explicit_stage"] = self._private_windows_shape(fresh, directory=False)
                with ExitStack() as leaf_pins:
                    _, info = _LocalPaths(leaf_pins).check(fresh, private=True)
                    self.assertTrue(_stage_identity(info) == identity, "descriptor versus path identity")
                phase = "collision_without_reopen"
                with self.assertRaises(FileExistsError):
                    _windows_new_stage(fresh)
                self.assertEqual(fresh.read_bytes(), b"synthetic marker")
                _remove_original_stage(fresh, identity)
                self.assertFalse(fresh.exists())

            phase = "first_publish_and_readback"
            checked = ModelSetting("fixture:10", 6789)
            self.prefs.save(checked, checked=self.prefs.load(), confirmed=True)
            self.assertEqual(self.prefs.load().selection, checked)
            report["published_file"] = self._private_windows_shape(self.file, directory=False)
            phase = "verified_replacement"
            self.prefs.save(None, checked=self.prefs.load(), confirmed=True)
            self.assertEqual(self.prefs.load().status, "offline")
        except (OSError, TypeError, ValueError, AttributeError, AssertionError) as exc:
            # Do not render a native exception, filesystem path, ACL, SID, or bytes.
            win_code = getattr(exc, "winerror", None)
            raise AssertionError(f"model preference native phase={phase} kind={type(exc).__name__} "
                                 f"winerror={win_code} categories={report}") from None
        print("model preference native checks:", report, flush=True)

    @skipUnless(os.name == "nt", "first-save native rename semantics")
    def test_windows_first_save_race_cannot_replace_an_unseen_target(self):
        snapshot = self.prefs.load()
        real_rename = os.rename

        def another_owner_approved_write_precedes(_stage, target):
            target.write_bytes(b"synthetic competing file; must remain byte-for-byte intact")
            real_rename(_stage, target)

        with patch("desktop_local_model_settings.os.rename", side_effect=another_owner_approved_write_precedes):
            with self.assertRaisesRegex(ValueError, "未保存"):
                self.prefs.save(ModelSetting("fixture:5", 6778), checked=snapshot, confirmed=True)
        self.assertEqual(self.file.read_bytes(), b"synthetic competing file; must remain byte-for-byte intact")
        self.assertEqual(list(self.folder.iterdir()), [self.file])


class TestInstalledLocalModelSourceEntry(TestCase):
    def test_start_menu_equivalent_entry_saves_next_launch_only(self):
        sandbox = Path(self.enterContext(TemporaryDirectory(prefix="dot-model-entry-"))).resolve()
        modes = []
        current = []
        connect = socket.create_connection

        def only_app_http(address, *args, **kwargs):
            self.assertEqual(address, ("127.0.0.1", current[-1]), "unexpected provider or remote request")
            return connect(address, *args, **kwargs)

        def show_current(port, _web, *, phone_setup_context, model_setup):
            prefs, launch = model_setup
            client = AssistantAPI(port)
            before = client.request(BASE)
            modes.append((launch.source, before["model_enabled"], launch.name))
            if len(modes) == 1:
                self.assertEqual(prefs.load().status, "missing")
                screen = ModelSetupPreview(prefs, launch, port)
                check = screen.check(True, "installed-model:local", "49163")
                self.assertEqual(check.port, 49163)
                self.assertEqual(prefs.load().status, "missing")
                screen.apply(True, "installed-model:local", "49163", confirmed=True)
                self.assertFalse(client.request(BASE)["model_enabled"], "save must not reconfigure live service")
            elif len(modes) == 3:
                screen = ModelSetupPreview(prefs, launch, port)
                screen.check(False, "", "")
                screen.apply(False, "", "", confirmed=True)
                self.assertTrue(client.request(BASE)["model_enabled"], "offline save must not stop live service")

        with patch.dict(os.environ, {"LOCALAPPDATA": str(sandbox)}), \
                patch.object(launcher, "run_gui", side_effect=show_current), \
                patch.object(socket, "create_connection", side_effect=only_app_http), \
                patch("server.ask_model", side_effect=AssertionError("no model call from launcher or preview")), \
                patch("tkinter.messagebox.showerror", side_effect=AssertionError("startup must work")):
            for extra in ([], [], ["--model", "explicit-fixture"], []):
                port = available_port()
                while port == 49163:
                    port = available_port()
                current.append(port)
                self.assertEqual(launcher.main(["--port", str(port), *extra]), 0)
                with closing(socket.socket()) as client:
                    self.assertNotEqual(client.connect_ex(("127.0.0.1", port)), 0)
        self.assertEqual(modes, [("missing", False, None), ("saved", True, "installed-model:local"),
                                 ("cli", True, "explicit-fixture"), ("offline", False, None)])


class TestLocalModelNativeWindow(TestCase):
    def test_native_dialog_requires_clicks_and_keeps_current_state_distinct(self):
        import tkinter as tk
        from tkinter import messagebox
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("native Tk display unavailable")
        self.addCleanup(root.destroy)
        data = Path(self.enterContext(TemporaryDirectory(prefix="dot-model-tk-"))).resolve()
        prefs = LocalModelPreferences(data)
        dialog = LocalModelDialog(root, prefs, ModelLaunch(None, DEFAULT_MODEL_URL, "missing"), 8765)
        self.addCleanup(dialog.close)
        root.update()
        self.assertEqual(str(dialog.save_button["state"]), "disabled")
        dialog.toggle.invoke()
        dialog.name_field.insert(0, "fixture-live")
        dialog.check_button.invoke()
        self.assertIn("连接测试为选做", dialog.detail.get())
        self.assertEqual(dialog.service_detail.get(), "未测试连接。")
        self.assertEqual(str(dialog.test_button["state"]), "normal")
        self.assertEqual(prefs.load().status, "missing")
        dialog.name_field.insert("end", "-changed")
        self.assertEqual(str(dialog.save_button["state"]), "disabled")
        dialog.check_button.invoke()
        with patch.object(messagebox, "askyesno", return_value=False):
            dialog.save_button.invoke()
        self.assertEqual(prefs.load().status, "missing")
        with patch.object(messagebox, "askyesno", return_value=True):
            dialog.save_button.invoke()
        self.assertIn("手动打开助理", dialog.detail.get())
        self.assertEqual(prefs.load().selection, ModelSetting("fixture-live-changed", 11434))
        self.assertEqual(str(dialog.toggle["state"]), "disabled")
