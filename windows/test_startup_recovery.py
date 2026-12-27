"""Run from the repo root: python -B -m unittest discover -s windows -p test_startup_recovery.py."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from windows_launcher import Backend, StartupFailure, startup_failure


class WindowsLauncherRecovery(unittest.TestCase):
    def test_conflicting_listener_is_not_contacted_and_only_explicit_retry_starts(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "assistant.sqlite"
            with socket.socket() as occupied:
                if sys.platform == "win32":
                    occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                occupied.bind(("127.0.0.1", 0))
                occupied.listen(1)
                port = occupied.getsockname()[1]
                blocked = Backend(db, port)
                with self.assertRaises(StartupFailure) as raised:
                    blocked.start()
                self.assertEqual(raised.exception.title, "Dottttt · 本机端口不可用")
                blocked.close()
                self.assertFalse(db.exists())
                occupied.setblocking(False)
                with self.assertRaises(BlockingIOError):
                    occupied.accept()
            self.assert_idle_until_retry(db, port)

    def assert_idle_until_retry(self, db, port):
        with socket.socket() as probe:
            self.assertNotEqual(probe.connect_ex(("127.0.0.1", port)), 0)
        retry = Backend(db, port)
        try:
            self.assertEqual(retry.start(), port)
            with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
                conn.request("GET", "/api/assistant")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertFalse(json.loads(resp.read())["model_enabled"])
        finally:
            retry.close()

    def test_unreadable_db_survives_the_failed_process_and_can_be_backed_up(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "assistant.sqlite"
            original = b"synthetic invalid SQLite file and private note" * 64
            db.write_bytes(original)
            # The windowed executable exits after the user dismisses the
            # error; match that lifetime before checking backup/retry access.
            exercise = (
                "import sys, json; from windows_launcher import Backend, StartupFailure\n"
                "b = Backend(sys.argv[1],0)\n"
                "try: b.start()\n"
                "except StartupFailure as e: print(json.dumps([e.title,str(e)]));sys.exit(1)\n"
                "finally: b.close()\n"
            )
            result = subprocess.run([sys.executable, "-B", "-c", exercise, str(db)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 1, result.stderr)
            title, note = json.loads(result.stdout)
            self.assertEqual(title, "Dottttt · 本机数据无法读取")
            self.assertIn("完整备份", note)
            self.assertNotIn(str(db), note)
            self.assertEqual(db.read_bytes(), original)
            with closing(sqlite3.connect(str(db) + ".service-lock", timeout=0)) as check:
                check.execute("BEGIN IMMEDIATE")
                check.rollback()
            self.assertEqual(db.read_bytes(), original)

    def test_workspace_lock_keeps_data_and_other_owner_alive(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "assistant.sqlite"
            with closing(sqlite3.connect(db)) as s, s:
                s.execute("CREATE TABLE synthetic_marker (n INTEGER)")
                s.execute("INSERT INTO synthetic_marker VALUES (71)")
            old_hash = sha256(db.read_bytes()).hexdigest()
            with closing(sqlite3.connect(str(db) + ".service-lock", timeout=0)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                blocked = Backend(db, 0)
                with self.assertRaises(StartupFailure) as raised:
                    blocked.start()
                blocked.close()
                self.assertEqual(raised.exception.title, "Dottttt · 无法锁定本机数据")
                self.assertTrue(lock.in_transaction)
                self.assertEqual(sha256(db.read_bytes()).hexdigest(), old_hash)
                lock.rollback()
            retry = Backend(db, 0)
            try:
                self.assertGreater(retry.start(), 0)
            finally:
                retry.close()
            with closing(sqlite3.connect(db)) as s:
                self.assertEqual(s.execute("SELECT n FROM synthetic_marker").fetchone(), (71,))

    def test_native_sqlite_full_has_fixed_storage_guidance(self):
        # Actual SQLite capacity-limit failure, without exhausting a real
        # disk. This checks the portable Windows launcher classifier only.
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE fixture(value BLOB)")
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
            conn.execute(f"PRAGMA max_page_count={pages}")
            with self.assertRaises(sqlite3.OperationalError) as failure:
                conn.execute("INSERT INTO fixture VALUES(zeroblob(1024 * 1024))")
        self.assertEqual(failure.exception.sqlite_errorcode, sqlite3.SQLITE_FULL)
        problem = startup_failure(failure.exception)
        self.assertEqual(problem.title, "Dottttt · 本机存储空间不足")
        self.assertIn("容量限制", str(problem))
        self.assertIn("全部辅助文件", str(problem))
        self.assertIn("不要删除锁文件", str(problem))
        self.assertNotIn("本机数据正在使用", str(problem))

    def test_unknown_sqlite_or_os_error_is_not_diagnosed_as_corruption(self):
        for exc in (sqlite3.DatabaseError("private note: file is not a database"),
                    OSError("private denied path"), ValueError("private text")):
            problem = startup_failure(exc)
            self.assertEqual(problem.title, "Dottttt 启动失败")
            self.assertNotIn("private", str(problem))

if __name__ == "__main__":
    unittest.main()
