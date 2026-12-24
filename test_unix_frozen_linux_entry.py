"""Linux bundle command routing; no unreviewed switches or ordinary startup changes."""
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import unix_frozen_linux_entry as app


class LinuxBundleEntry(TestCase):
    def test_non_recovery_input_is_ordinary_desktop_and_never_reads_backup(self):
        for argv in ([], ["--db", "/synthetic/assistant.sqlite"], ["recover"], ["--port", "0", "recover-chat"]):
            with patch("unix_frozen_entry.main", return_value=17) as desktop, \
                    patch("linux_recover_chat.main") as recover:
                self.assertEqual(app.main(argv), 17)
                expected = {"linux_recovery_help": True} if sys.platform == "linux" else {}
                desktop.assert_called_once_with(argv, **expected)
                recover.assert_not_called()

    def test_recovery_needs_one_explicit_source_and_target_outside_program_tree(self):
        backup, dest = "/source/assistant.sqlite", "/parent/recovered-sample"
        for args in ([], ["--backup", backup], ["--backup", backup, "--backup", backup],
                     ["--back", backup, "--new-workspace", dest],
                     ["--backup", backup, "--new-workspace", "../relative"],
                     ["--backup", "/source/../assistant.sqlite", "--new-workspace", dest],
                     ["--backup", backup, "--new-workspace", "/opt/dottttt/recovered-demo"],
                     ["--db", "sensitive-value", "--port", "0"]):
            with redirect_stderr(StringIO()) as errors, patch("unix_frozen_entry.main") as desktop, \
                    patch("linux_recover_chat.main") as recover:
                self.assertEqual(app.main(["recover-chat", *args]), 2)
                self.assertNotIn("sensitive-value", errors.getvalue())
                desktop.assert_not_called()
                recover.assert_not_called()

    def test_complete_request_obeys_running_host_not_path_spelling(self):
        # Use this runner's native paths, not an emulated OS or a patched
        # sys.platform. The installed Linux X11 suite covers actual recovery.
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src, dst = root / "assistant.sqlite", root / "recovered-sample"
            def command(backup, dest):
                return ["recover-chat", "--new-workspace", dest, "--backup", backup]
            with patch("unix_frozen_entry.main") as desktop:
                if sys.platform == "linux":
                    with patch("linux_recover_chat.main", return_value=12) as recover:
                        self.assertEqual(app.main(command(str(src), str(dst))), 12)
                        recover.assert_called_once_with(["--backup", str(src), "--new-workspace", str(dst)])
                else:
                    # A POSIX-looking spelling on Windows or a valid absolute
                    # path on macOS must not even import the Linux backend.
                    for backup, dest in ((str(src), str(dst)), ("/source/assistant.sqlite", "/parent/recovered-chat")):
                        with self.subTest(backup=backup), redirect_stderr(StringIO()) as errors, \
                                patch.dict(sys.modules, {"linux_recover_chat": None}):
                            self.assertEqual(app.main(command(backup, dest)), 2)
                            self.assertIn("仅支持在 Linux", errors.getvalue())
                            self.assertNotIn(backup, errors.getvalue())
                desktop.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])
