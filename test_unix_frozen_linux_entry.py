"""Linux bundle command routing; no unreviewed switches or ordinary startup changes."""
from contextlib import redirect_stderr
from io import StringIO
from unittest import TestCase
from unittest.mock import patch
import unix_frozen_linux_entry as app


class LinuxBundleEntry(TestCase):
    def test_non_recovery_input_is_ordinary_desktop_and_never_reads_backup(self):
        for argv in ([], ["--db", "/synthetic/assistant.sqlite"], ["recover"], ["--port", "0", "recover-chat"]):
            with patch("unix_frozen_entry.main", return_value=17) as desktop, \
                    patch("linux_recover_chat.main") as recover:
                self.assertEqual(app.main(argv), 17)
                desktop.assert_called_once_with(argv)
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
        with patch("unix_frozen_entry.main") as desktop, patch("linux_recover_chat.main", return_value=12) as recover:
            self.assertEqual(app.main(["recover-chat", "--new-workspace", dest, "--backup", backup]), 12)
            desktop.assert_not_called()
            recover.assert_called_once_with(["--backup", backup, "--new-workspace", dest])
