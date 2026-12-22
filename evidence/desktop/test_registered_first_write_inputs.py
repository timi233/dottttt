"""Portable evidence for staging the exact Windows experiment, not native acceptance."""
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.desktop.registered_first_write import run_candidate as runner


def copied_module(name, path):
    spec = spec_from_file_location(name, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegisteredInputs(unittest.TestCase):
    def test_unchanged_candidate_stages_and_uses_the_registered_connection(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            runner.stage(root)
            # Load only the copies; don't initialize the product or import native fixtures.
            store = copied_module("scratch_assistant_store", root / "assistant_store.py")
            with patch.dict(sys.modules, {"assistant_store": store}):
                helper = copied_module("scratch_registered", root / "mobile_windows_ordinary_connection_candidate.py")
            init = helper._initialize_registered_connection
            with closing(sqlite3.connect(root / "denied.db", isolation_level=None)) as db:
                denied = []
                def reject(action, name, *_):
                    if action == sqlite3.SQLITE_CREATE_TABLE:
                        denied.append(name)
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK
                db.set_authorizer(reject)
                with self.assertRaises(sqlite3.DatabaseError) as caught:
                    init(db, confirmed=True)
                self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_AUTH)
                self.assertEqual(denied, ["assistant_task_alerts"])
                self.assertFalse(db.in_transaction)
            with closing(sqlite3.connect(root / "denied.db")) as audit:
                self.assertEqual(audit.execute("SELECT name FROM sqlite_schema").fetchall(), [])
            catalog = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
            with closing(sqlite3.connect(root / "registered.db", isolation_level=None)) as live:
                with closing(init(live, confirmed=True)) as bound:
                    self.assertIs(bound._db, live)
                    actual = [tuple(row) for row in live.execute(catalog)]
                    self.assertIn("assistant_threads", {r[1] for r in actual})
                with self.assertRaises(sqlite3.ProgrammingError):
                    live.execute("SELECT 1")
            # Compare the candidate result to the unmodified product, not the staged seam.
            ordinary = copied_module("original_assistant_store", runner.ROOT / "assistant_store.py")
            with closing(ordinary.AssistantStore(root / "ordinary.db")) as control:
                self.assertEqual(actual, [tuple(row) for row in control._db.execute(catalog)])

    def test_unreviewed_input_refused_before_applying_any_seam(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            checkout, scratch = root / "base", root / "overlay"
            checkout.mkdir()
            scratch.mkdir()
            for name in runner.PRE:
                (checkout / name).write_bytes(runner.normalized(runner.ROOT / name))
            with (checkout / "server.py").open("ab") as file:
                file.write(b"# unreviewed edit\n")
            with patch.object(runner, "ROOT", checkout), patch.object(runner.subprocess, "run") as apply:
                with self.assertRaisesRegex(RuntimeError, "base changed.*server.py"):
                    runner.stage(scratch)
                apply.assert_not_called()

    def test_reviewed_output_cannot_be_replaced_even_if_patch_command_succeeds(self):
        with TemporaryDirectory() as work:
            root = Path(work).resolve()
            git_run = runner.subprocess.run
            def change_after_apply(command, **kwargs):
                result = git_run(command, **kwargs)
                if "--check" not in command:
                    with (root / "server.py").open("ab") as modified:
                        modified.write(b"# unexpected staged output\n")
                return result
            with patch.object(runner.subprocess, "run", side_effect=change_after_apply):
                with self.assertRaisesRegex(RuntimeError, "wrong staged blob: server.py"):
                    runner.stage(root)
