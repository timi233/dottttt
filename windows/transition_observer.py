"""Offline observations for two ordinary Windows builds; never installs/launches them.

For a trusted, isolated test driver only. It supplies previously recorded independent
digests, performs the actual install/exit sequence itself, and creates the synthetic
records through the ordinary app. This observer accepts no self-reported "passed"
flags or JSON transcript. Even a complete observation is NOT installer execution,
Win11 standard-user custody, a signature, or a release acceptance result.
"""
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
from tempfile import mkdtemp
from uuid import uuid4

from windows.installer_identity import candidate, checked, identity


@dataclass(frozen=True)
class Build:
    root: Path
    commit: str
    installer_sha: str
    exe_sha: str
    assistant_html_sha: str
    workbench_html_sha: str

    def _verify_pages(self, folder):
        # The two ordinary app entry pages are PyInstaller *data*, separate
        # from the executable. A stale/mixed onedir tree can have the right exe.
        checked(folder, directory=True)
        for name, pin in (("assistant_web.html", self.assistant_html_sha),
                          ("web.html", self.workbench_html_sha)):
            if identity(folder / name)[0] != pin:
                raise ValueError(f"Wrong ordinary web entry bytes: {name}")

    def verify(self):
        # candidate(..., expected=None) stages files; this observer must NEVER
        # enter that branch, including for malformed inputs.
        if not all(type(x) is str and re.fullmatch("[0-9a-f]{64}", x)
                   for x in (self.installer_sha, self.exe_sha,
                             self.assistant_html_sha, self.workbench_html_sha)):
            raise ValueError("All independent SHA-256 pins are required")
        # Reuse the exact original + staged copy + pinned manifest comparison.
        candidate(self.root, self.commit, expected=self.installer_sha)
        bundle = self.root / "windows-output/bundle"
        checked(bundle, directory=True)
        checked(bundle / "Dottttt", directory=True)
        if identity(bundle / "Dottttt/Dottttt.exe")[0] != self.exe_sha:
            raise ValueError("Build payload differs from its independently pinned bytes")
        self._verify_pages(self.root)
        self._verify_pages(bundle / "Dottttt/_internal")


class TransitionObserver:
    """Keep in one process. Caller owns the enclosing temporary directory's cleanup."""

    def __init__(self, scratch, a, b):
        a.verify()
        b.verify()
        if a.commit == b.commit or a.installer_sha == b.installer_sha or a.exe_sha == b.exe_sha:
            raise ValueError("Two distinct checkout, installer, and executable identities required")
        self._sequence = (("A", a), ("B", b), ("A", a))
        # Never reuse an existing user's workspace or installation path.
        root = Path(mkdtemp(prefix="ordinary-transition-", dir=scratch))
        self._root = root
        self.profile = root / "fixture-profile"
        self.profile.mkdir()
        self.app_dir = root / "fixture-application"
        tag = uuid4().hex
        self.title = f"Synthetic transition {tag}"
        self.message = f"合成跨版本会话 {tag}"
        self.memory = f"合成升级前记录 {tag}\n第二行保留。"
        self.marker = f"B 新增合成记录 {tag}\n回退后保留。"
        self._index = 0
        self._stopped = False

    @property
    def snapshots_complete(self):
        return not self._stopped and self._index == 3

    def launch_target(self, phase):
        """Read-only preflight for the next ordinary EXE; never launches or advances."""
        if self._stopped or self._index >= 3:
            raise ValueError("Observation has already stopped")
        try:
            expected, build = self._sequence[self._index]
            if phase != expected:
                raise ValueError("Wrong observation order")
            build.verify()
            checked(self._root, directory=True)
            checked(self.app_dir, directory=True)
            exe = self.app_dir / "Dottttt.exe"
            if identity(exe)[0] != build.exe_sha:
                raise ValueError("Unexpected installed executable")
            build._verify_pages(self.app_dir / "_internal")
            return exe
        except Exception:
            self._stopped = True
            raise

    def observe(self, phase):
        try:
            # Read actual files after exit again, regardless of preflight.
            self.launch_target(phase)
            for folder in (self.profile, self.profile / "Dottttt", self.profile / "Dottttt/data"):
                checked(folder, directory=True)
            workspace, preserved, marker = self._read_fixture()
            if self._index == 0:
                if marker:
                    raise ValueError("B marker already exists in A")
                self._workspace, self._preserved = workspace, preserved
            else:
                if workspace != self._workspace or preserved != self._preserved:
                    raise ValueError("Synthetic workspace or original records changed")
                if len(marker) != 1 or self._index == 2 and marker != self._marker:
                    raise ValueError("Expected one identical B marker by record identity")
                self._marker = marker
            self._index += 1
        except Exception:
            self._stopped = True
            raise

    def _read_fixture(self):
        path = self.profile / "Dottttt/data/assistant.sqlite"
        def clean():
            if any(os.path.lexists(str(path) + ext) for ext in ("-wal", "-shm", "-journal")):
                raise ValueError("Workspace has a SQLite sidecar; require a closed checkpoint")
            s = checked(path)
            if not s.st_ino or s.st_size > 16 * 1024 * 1024:
                raise ValueError("Unidentifiable or oversized synthetic workspace")
            return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns

        before = clean()
        with path.open("rb") as stream:
            raw = stream.read(before[2] + 1)
        if len(raw) != before[2] or clean() != before:
            raise ValueError("Synthetic workspace changed during observation")
        # Inspect only an in-memory copy. No SQLite writes/sidecar opens on disk.
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(raw)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            def rows(query, param):
                return tuple(db.execute(query, (param,)).fetchall())

            threads = rows("SELECT id,title,created_at FROM assistant_threads WHERE title=? LIMIT 2",
                           self.title)
            if len(threads) != 1:
                raise ValueError("Expected exactly one seeded conversation")
            history = rows("SELECT id,thread_id,role,text,created_at FROM assistant_messages "
                           "WHERE thread_id=? ORDER BY rowid LIMIT 3", threads[0][0])
            if not (1 <= len(history) <= 2 and history[0][2:4] == ("user", self.message)
                    and (len(history) == 1 or history[1][2] == "assistant")):
                raise ValueError("Seeded conversation history differs")
            q = "SELECT id,text,created_at FROM assistant_memory WHERE text=? ORDER BY rowid LIMIT 2"
            memory = rows(q, self.memory)
            if len(memory) != 1:
                raise ValueError("Expected exactly one original multiline memory")
            marker = rows(q, self.marker)
            return before[:2], (threads, history, memory), marker
