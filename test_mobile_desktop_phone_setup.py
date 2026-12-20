"""Desktop setup contract using an existing synthetic store and offline TLS.

Tests create disposable certificate fixtures, not application-generated trust.
The validator itself never creates files, imports trust, or contacts a socket.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, replace
import hashlib
import os
from pathlib import Path
from secrets import token_hex
from shutil import which
from subprocess import DEVNULL, run
import ssl
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_store import AssistantStore
from mobile_desktop_phone_setup import (
    DesktopPhoneContext, DesktopPhoneTLSFiles, check_desktop_phone_readiness, check_desktop_phone_setup,
)
import mobile_desktop_phone_setup as setup
import mobile_windows_private_acl as acl


_OPENSSL = which("openssl")
_HIDDEN_TITLE = "合成测试：仅在数据库里存在的会话标题"
_MODEL = "synthetic-local-model"
_URL = "http://127.0.0.1:11434/v1/chat/completions"


def openssl(*args, input_bytes=None):
    source = {"stdin": DEVNULL} if input_bytes is None else {"input": input_bytes}
    return run([_OPENSSL, *args], check=True, capture_output=True, timeout=15, **source).stdout


@unittest.skipUnless(os.name == "posix", "isolated private workspace permissions")
class DesktopPhoneReadinessChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="dot-readiness-"))).resolve()
        self.db = self.root / "workspace.sqlite"
        self.store = self.enterContext(closing(AssistantStore(self.db)))
        self.thread = self.store.new_thread(_HIDDEN_TITLE)["id"]
        self.context = DesktopPhoneContext(self.store, self.db, self.thread, None, "")
        for method in ("socket.socket", "socket.getaddrinfo", "sqlite3.connect", "ssl.SSLContext",
                       "mobile_desktop_phone_setup.LoopbackMobileTextProvider",
                       "mobile_pairing_owner.OwnerMobilePairing.new_invitation"):
            spy = self.enterContext(patch(method, side_effect=AssertionError("no new I/O or authority")))
            self.addCleanup(spy.assert_not_called)

    def check(self, **changes):
        return check_desktop_phone_readiness(**(dict(enabled=True, context=self.context,
                                                   confirmed_thread_id=self.thread) | changes))

    def test_exact_existing_workspace_only_without_model_or_certificate(self):
        queries = []
        self.store._db.set_trace_callback(queries.append)
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        report = self.check()
        self.assertEqual(report.workspace_state, "local_scope_only")
        self.assertIn("尚不能连接手机", report.title)
        self.assertIn("没有可给手机使用的配对卡", report.detail)
        self.assertIn("证书检查通过也不能连接", report.detail)
        self.assertIn("手机上传三份文件：尚不可用", report.detail)
        self.assertNotIn(_HIDDEN_TITLE, repr(report))
        self.assertNotIn(str(self.db), repr(report))
        self.assertNotIn(self.thread, repr(report))
        self.assertEqual([sql for sql in queries if sql.startswith("SELECT ")],
                         [f"SELECT 1 FROM assistant_threads WHERE id='{self.thread}'"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_only_a_failed_filesystem_gate_reports_skipping_the_selected_conversation(self):
        absent = "a" * 32 if self.thread != "a" * 32 else "b" * 32
        missing_row = self.check(context=replace(self.context, selected_thread_id=absent),
                                 confirmed_thread_id=absent)
        self.assertEqual(missing_row.workspace_state, "unavailable")
        self.assertFalse(missing_row.stopped_before_conversation)
        self.assertIsNone(missing_row.storage_stage)
        with patch.object(setup, "_current_thread_exists", side_effect=setup.sqlite3.OperationalError("busy")):
            busy = self.check()
            self.assertEqual(busy.workspace_state, "unavailable")
            self.assertFalse(busy.stopped_before_conversation)
        statements = []
        self.store._db.set_trace_callback(statements.append)
        self.addCleanup(self.store._db.set_trace_callback, None)
        missing_path = self.check(context=replace(self.context, workspace_db=self.root / "missing.sqlite"))
        self.assertEqual(missing_path.workspace_state, "unavailable")
        self.assertTrue(missing_path.stopped_before_conversation)
        self.assertEqual(missing_path.storage_stage, "database")
        self.assertEqual(statements, [])
        self.assertFalse((self.root / "missing.sqlite").exists())

    def test_other_workspaces_and_stale_selection_never_ready(self):
        self.assertEqual(self.check(enabled=1, context=object()).workspace_state, "unchecked")
        self.assertEqual(self.check(confirmed_thread_id="a" * 32).workspace_state, "not_confirmed")
        self.assertEqual(self.check(context=replace(self.context, selected_thread_id="a" * 32),
                                    confirmed_thread_id="a" * 32).workspace_state, "unavailable")
        other = self.root / "other.sqlite"
        other.touch()
        candidate = self.root / "link.sqlite"
        candidate.symlink_to(self.db)
        for path in (other, candidate):
            self.assertEqual(self.check(context=replace(self.context, workspace_db=path)).workspace_state,
                             "unavailable")
        try:
            self.root.chmod(0o755)
            report = self.check()
            self.assertEqual(report.workspace_state, "unavailable")
            self.assertEqual(report.storage_stage, "directory")
        finally:
            self.root.chmod(0o700)


@unittest.skipUnless(_OPENSSL and os.name == "posix", "isolated POSIX setup and disposable OpenSSL TLS fixtures")
class DesktopPhoneSetupChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(prefix="dot-native-setup-test-cert-")
        cls.addClassCleanup(temp.cleanup)
        cls.tls = Path(temp.name).resolve()
        cls.cert, cls.key = cls.pair("correct", "IP:127.0.0.1")
        cls.name_cert, cls.name_key = cls.pair("dns-is-not-ip", "DNS:localhost")
        cls.other_cert, cls.other_key = cls.pair("other-ca", "IP:127.0.0.1")
        cls.password_key = cls.tls / "passphrase.key"
        cls.password_key.write_bytes(openssl("pkcs8", "-topk8", "-in", str(cls.key), "-v2", "aes-256-cbc",
                                             "-passout", "stdin",
                                             input_bytes=(token_hex(32) + "\n").encode("ascii")))
        cls.password_key.chmod(0o600)

    @classmethod
    def pair(cls, name, san):
        cert, key = cls.tls / f"{name}.pem", cls.tls / f"{name}.key"
        config = cls.tls / f"{name}.cnf"
        config.write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
        openssl("req", "-x509", "-new", "-nodes", "-newkey", "rsa:2048", "-sha256", "-days", "1",
                "-config", str(config), "-subj", "/CN=Disposable local setup fixture", "-addext",
                "subjectAltName=" + san, "-out", str(cert), "-keyout", str(key))
        key.chmod(0o600)
        return cert, key

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="dot-native-setup-workspace-"))).resolve()
        self.db_path = self.root / "assistant.sqlite"
        self.app = self.enterContext(closing(AssistantStore(self.db_path)))
        self.thread = self.app.new_thread(_HIDDEN_TITLE)["id"]
        self.unselected = self.app.new_thread("another synthetic conversation")["id"]
        self.context = DesktopPhoneContext(self.app, self.db_path, self.thread, _MODEL, _URL)
        self.files = DesktopPhoneTLSFiles(self.cert, self.key, self.cert)

    @contextmanager
    def offline(self):
        with patch("socket.socket", side_effect=AssertionError("no socket may open")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("no DNS lookup")), \
             patch("sqlite3.connect", side_effect=AssertionError("no second SQLite connection")), \
             patch("server.Workbench", side_effect=AssertionError("no Workbench lifecycle here")), \
             patch("mobile_loopback_text_provider.LoopbackMobileTextProvider.__call__",
                   side_effect=AssertionError("no model contact")), \
             patch("ssl.SSLContext.load_default_certs", side_effect=AssertionError("no system trust access")):
            yield

    def check(self, **changes):
        return check_desktop_phone_setup(**(dict(enabled=True, context=self.context,
            confirmed_thread_id=self.thread, tls_files=self.files) | changes))

    def test_offline_verified_setup_uses_same_store_and_no_ready_to_pair_claim(self):
        statements = []
        self.app._db.set_trace_callback(statements.append)
        self.addCleanup(self.app._db.set_trace_callback, None)
        before_db = hashlib.sha256(self.db_path.read_bytes()).digest()
        before_entries = sorted(p.name for p in self.root.iterdir())
        before_tls = [p.stat().st_mtime_ns for p in (self.cert, self.key)]
        with self.offline():
            result = self.check()
        self.assertEqual(result.view.state, "validated_local_only")
        self.assertEqual(result.view.tls_state, "offline_verified")
        self.assertEqual(result.view.pairing_state, "not_started")
        self.assertIn("端口尚未分配", result.view.destination_label)
        self.assertIn("没有配对", result.view.detail)
        brief = repr(result) + repr(asdict(result.view))
        for private in (self.thread, _MODEL, str(self.db_path), str(self.key), _HIDDEN_TITLE):
            self.assertNotIn(private, brief)
        self.assertEqual(result.prepared.workspace_db, self.db_path)
        self.assertEqual((result.prepared.thread_id, result.prepared.model, result.prepared.model_url),
                         (self.thread, _MODEL, _URL))
        self.assertEqual(result.prepared.tls_files, self.files)
        self.assertEqual((result.prepared.tls_hostname, result.prepared.port), ("127.0.0.1", None))
        leaf = ssl.PEM_cert_to_DER_cert(self.cert.read_text(encoding="ascii"))
        self.assertEqual(result.prepared.leaf_sha256, hashlib.sha256(leaf).hexdigest())
        queries = [item for item in statements if item.startswith("SELECT ")]
        self.assertEqual(queries, [f"SELECT 1 FROM assistant_threads WHERE id='{self.thread}'"] * 2)
        self.assertEqual(hashlib.sha256(self.db_path.read_bytes()).digest(), before_db)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), before_entries)
        self.assertEqual([p.stat().st_mtime_ns for p in (self.cert, self.key)], before_tls)

    def test_disabled_reconfirmation_and_wrong_model_do_not_inspect_paths(self):
        with patch.object(setup._LocalPaths, "check", side_effect=AssertionError("must not read paths yet")), \
             self.offline():
            self.assertEqual(self.check(enabled=False, context=object(), tls_files=object()).view.state, "disabled")
            self.assertEqual(self.check(enabled=1).view.state, "disabled")
            for not_confirmed in (None, "z" * 32, self.unselected, True):
                self.assertEqual(self.check(confirmed_thread_id=not_confirmed).view.state, "confirm_conversation")
            for altered in ({"model":None}, {"model":"injected\nmodel"}, {"model_url": "https://127.0.0.1:443/v1/chat/completions"},
                            {"model_url":_URL + "?"}, {"model_url":_URL.replace("127.0.0.1", "localhost")},
                            {"model_url":_URL.replace("127.0.0.1", "example.invalid")},
                            {"model_url":_URL.replace("11434", "65536")}):
                self.assertEqual(self.check(context=replace(self.context, **altered)).view.state, "local_model_required")

    def test_workspace_and_existing_thread_checked_before_tls_without_repair(self):
        missing_path = self.root / "missing.sqlite"
        foreign_path = self.root / "unrelated.sqlite"
        foreign = self.enterContext(closing(AssistantStore(foreign_path)))
        foreign.new_thread("foreign existing conversation")
        forged = "a" * 32 if self.thread != "a" * 32 else "b" * 32
        with patch.object(setup._LocalPaths, "tls", side_effect=AssertionError("must not read TLS files")), self.offline():
            self.assertEqual(self.check(tls_files=None).view.state, "tls_files_required")
            with patch.object(setup, "_current_thread_exists",
                              side_effect=AssertionError("workspace denied before any conversation lookup")):
                stopped = self.check(context=replace(self.context, workspace_db=missing_path))
            self.assertEqual((stopped.view.state, stopped.view.tls_state, stopped.view.pairing_state),
                             ("workspace_unavailable", "unchecked", "not_started"))
            self.assertIsNone(stopped.prepared)
            self.assertIn("未检查会话和证书", stopped.view.detail)
            self.assertIn("返回桌面", stopped.view.detail)
            self.assertNotIn(str(missing_path), repr(stopped.view))
            for context, selected in ((replace(self.context, workspace_db=foreign_path), self.thread),
                                      (replace(self.context, assistant=foreign), self.thread),
                                      (replace(self.context, selected_thread_id=forged), forged)):
                view = self.check(context=context, confirmed_thread_id=selected).view
                self.assertEqual(view.state, "workspace_unavailable")
                self.assertNotIn("未检查会话和证书", view.detail)
        self.assertFalse(missing_path.exists())

    def test_no_symlinks_hardlinks_relative_paths_or_widened_key(self):
        path_link = self.root / "tls-link"
        path_link.symlink_to(self.tls, target_is_directory=True)
        leaf_link = self.root / "leaf.pem"
        leaf_link.symlink_to(self.cert)
        shared_key = self.root / "hardlink.key"
        os.link(self.key, shared_key)
        self.addCleanup(shared_key.unlink, missing_ok=True)
        wrong_key = self.root / "wide.key"
        wrong_key.write_bytes(self.key.read_bytes())
        wrong_key.chmod(0o644)
        with self.offline():
            for selection in (replace(self.files, certificate=leaf_link),
                              replace(self.files, certificate=path_link / self.cert.name),
                              replace(self.files, private_key=shared_key),
                              replace(self.files, private_key=wrong_key),
                              replace(self.files, certificate="leaf.pem"),
                              replace(self.files, certificate=f"{self.root}/../leaf.pem")):
                with self.subTest(selection=type(selection).__name__):
                    self.assertEqual(self.check(tls_files=selection).view.state, "tls_files_unavailable")
            self.root.chmod(0o755)
            try:
                self.assertEqual(self.check().view.state, "workspace_unavailable")
            finally:
                self.root.chmod(0o700)

    def test_bad_identity_trust_pair_and_encrypted_key_refused_without_prompt(self):
        with self.offline():
            for selection in (DesktopPhoneTLSFiles(self.name_cert, self.name_key, self.name_cert),
                              replace(self.files, trust_bundle=self.other_cert),
                              replace(self.files, private_key=self.other_key),
                              replace(self.files, private_key=self.password_key)):
                result = self.check(tls_files=selection)
                self.assertEqual((result.view.state, result.view.pairing_state), ("tls_not_verified", "not_started"))
                self.assertIsNone(result.prepared)
                self.assertNotIn(str(self.tls), repr(result))

    def test_file_drift_after_offline_handshake_cannot_return_prepared_evidence(self):
        trust = self.root / "current-trust.pem"
        trust.write_bytes(self.cert.read_bytes())
        prove = setup._offline_tls

        def alter(cert, key, root):
            positive = prove(cert, key, root)
            replacement = self.root / "replacement-trust.pem"
            replacement.write_bytes(root.read_bytes())
            replacement.replace(root)
            return positive

        with self.offline(), patch.object(setup, "_offline_tls", side_effect=alter):
            result = self.check(tls_files=replace(self.files, trust_bundle=trust))
        self.assertEqual(result.view.state, "changed_during_check")
        self.assertIsNone(result.prepared)


    def test_selected_thread_disappearing_during_tls_requires_new_confirmation(self):
        prove = setup._offline_tls

        def change_selection(cert, key, root):
            positive = prove(cert, key, root)
            # Synthetic local editing during setup, not a validator DB write.
            with self.app._tx(write=True):
                self.app._db.execute("DELETE FROM assistant_threads WHERE id=?", (self.thread,))
            return positive

        with self.offline(), patch.object(setup, "_offline_tls", side_effect=change_selection):
            result = self.check()
        self.assertEqual(result.view.state, "changed_during_check")
        self.assertEqual(result.view.pairing_state, "not_started")
        self.assertIsNone(result.prepared)


class WindowsPathSafetyFixture(unittest.TestCase):
    def test_unc_mapped_and_reparse_fail_before_sensitive_leaf(self):
        class SyntheticWindows:
            def __init__(self, fixed=True):
                self.fixed = fixed
                self.opened = []
                self.closed = []

            def fixed_ntfs(self, root):
                return self.fixed and root == "C:\\"

            def open(self, path, *, read_acl=False):
                self.opened.append((path, read_acl))
                return path

            def info(self, path):
                return (0x10 if path == "C:\\" else 0x410), 1

            def close(self, path):
                self.closed.append(path)

        for raw, fixed, expected in ((r"\\server\share\material.key", True, []),
                                     (r"C:\dir\file.key:altstream", True, []),
                                     (r"C:\dir\material.key", False, []),
                                     (r"C:\directory-junction\material.key", True,
                                      [("C:\\", False), (r"C:\directory-junction", False)])):
            fake = SyntheticWindows(fixed)
            with self.subTest(raw=raw), patch.object(acl, "_Native", return_value=fake), ExitStack() as held:
                with self.assertRaises(ValueError):
                    setup._LocalPaths(held)._windows_path(raw, directory=False, private=True)
            self.assertEqual(fake.opened, expected)
            self.assertEqual(fake.closed, [p for p, _ in reversed(expected)])


if __name__ == "__main__":
    unittest.main()
