"""One local action, no general tool runner. Files are opaque UTF-8, never rendered.

The SQLite workspace and its parent directory must be private to the local OS
user. Hard-link support is required; unsupported filesystems fail closed rather
than fall back to overwrite. No reads/writes in paths supplied by HTTP clients.
"""
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
from threading import RLock
import unicodedata
from uuid import uuid4


KIND = "write_local_markdown_v1"
ID = re.compile(r"[0-9a-f]{32}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
MAX_BYTES = 32 * 1024


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _text(title, body):
    if not isinstance(title, str) or not title.strip() or len(title) > 120 or any(
            unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in title):
        raise ValueError("标题须为 1–120 个字符的单行文本")
    if not isinstance(body, str):
        raise ValueError("缺少 Markdown 正文")
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    if (not body.strip() or len(body) > MAX_BYTES or
            any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in body) or
            len(body.encode("utf-8")) > MAX_BYTES):
        raise ValueError("正文应为不超过 32 KiB 的 UTF-8 文本")
    return title.strip(), body


def _binding(row):
    # Include even the generated ID, not just the content hash. Two identical
    # drafts proposed for different targets cannot authorize one another.
    encoded = json.dumps([KIND, row["id"], row["title"], row["destination"], row["text"]],
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _linklike(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _regular(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not _linklike(info)


class MarkdownActions:
    """Durable proposals, explicit human decisions, and idempotent receipts."""

    def __init__(self, db_path):
        db = Path(db_path).resolve(strict=True)
        self.root = db.parent / (db.name + ".artifacts")
        self.lock = RLock()
        self.db = sqlite3.connect(str(db), timeout=20, isolation_level=None, check_same_thread=False)
        try:
            self._initialize_schema()
        except BaseException:
            # The caller has no instance to close if construction failed.
            with suppress(sqlite3.Error):
                self.db.close()
            raise

    def _initialize_schema(self):
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS local_markdown_actions (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, text TEXT NOT NULL,
            destination TEXT NOT NULL, binding TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','approved','written','rejected')),
            created_at TEXT NOT NULL, decided_at TEXT, written_at TEXT, stage_id TEXT NOT NULL
        )""")

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def _tx(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def _public(self, row):
        keys = ("id", "title", "text", "destination", "binding", "state",
                "created_at", "decided_at", "written_at")
        return {**{key: row[key] for key in keys}, "kind": KIND,
                "content_sha256": hashlib.sha256(row["text"].encode("utf-8")).hexdigest()}

    def _row(self, key):
        row = self.db.execute("SELECT * FROM local_markdown_actions WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("找不到这项操作")
        return row

    def list(self):
        with self.lock:
            return [self._public(r) for r in self.db.execute(
                "SELECT * FROM local_markdown_actions ORDER BY rowid DESC")]

    def propose(self, title, text):
        title, text = _text(title, text)
        key = uuid4().hex
        record = {"id": key, "title": title, "text": text,
                  "destination": str(self.root / (key + ".md"))}
        with self._tx():
            self.db.execute("""INSERT INTO local_markdown_actions
                (id,title,text,destination,binding,state,created_at,stage_id)
                VALUES (?,?,?,?,?,'pending',?,?)""",
                (key, title, text, record["destination"], _binding(record), _now(), uuid4().hex))
            return self._public(self._row(key))

    def decide(self, key, binding, approve):
        if (not isinstance(key, str) or not ID.fullmatch(key) or
                not isinstance(binding, str) or not DIGEST.fullmatch(binding) or type(approve) is not bool):
            raise ValueError("请明确核对操作、目标文件和正文后再决定")
        with self._tx():
            row = self._row(key)
            if (not hmac.compare_digest(binding, row["binding"]) or
                    not hmac.compare_digest(binding, _binding(row)) or
                    row["destination"] != str(self.root / (key + ".md"))):
                raise ValueError("预览不匹配或工作区已迁移，请重新创建预览")
            if row["state"] == "pending":
                self.db.execute("UPDATE local_markdown_actions SET state=?,decided_at=? WHERE id=?",
                                ("approved" if approve else "rejected", _now(), key))
            elif (row["state"] == "rejected") == approve:
                raise ValueError("操作已经决定，不可反转")
            # A completed receipt is historical: if the OS user later moves or
            # edits the file, retries never recreate or overwrite it.
            if not approve or row["state"] == "written":
                return self._public(self._row(key))

        # The grant survives a crash. Only an explicitly approved retry may
        # resume it; startup and GET requests never attempt filesystem effects.
        return self._execute(key, binding)

    def _ensure_root(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or _linklike(info):
            raise ValueError("交付目录不是应用的普通目录，未写入")

    def _publish(self, row):
        self._ensure_root()
        if not ID.fullmatch(row["stage_id"]):
            raise ValueError("暂存记录无效，未写入")
        target = self.root / (row["id"] + ".md")
        stage = self.root / (".pending-" + row["stage_id"])
        data = row["text"].encode("utf-8")
        try:
            stage.lstat()
        except FileNotFoundError:
            # Fully write an exclusive temp file before atomically publishing
            # a private staging inode. A partial temp is never a final result.
            fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".action-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(tmp, stage)
            finally:
                os.unlink(tmp)
        if not _regular(stage):
            raise ValueError("暂存文件类型不正确，未写入")
        with stage.open("rb") as stream:
            if stream.read(MAX_BYTES + 1) != data:
                raise ValueError("暂存内容与批准的正文不同，未写入")
        try:
            os.link(stage, target)  # atomic create-if-absent; NEVER replace.
        except FileExistsError:
            # Only our own staging inode can prove this was a prior publication
            # interrupted before the SQLite receipt. Same bytes are insufficient.
            if not _regular(target) or not stage.samefile(target):
                raise ValueError("目标已存在且不是本次创建的文件；未覆盖") from None
        if os.name == "posix":
            fd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return stage

    def _execute(self, key, binding):
        # SQLite serializes this transition even with multiple app processes.
        with self._tx():
            row = self._row(key)
            if (row["state"] not in ("approved", "written") or
                    not hmac.compare_digest(row["binding"], binding) or
                    not hmac.compare_digest(_binding(row), binding)):
                raise ValueError("找不到对应的已批准写入")
            if row["state"] == "written":
                return self._public(row)
            try:
                stage = self._publish(row)
            except OSError as exc:
                raise ValueError("没有写入回执。请检查磁盘空间、权限和硬链接支持；原文件不会被覆盖") from exc
            self.db.execute("UPDATE local_markdown_actions SET state='written',written_at=? WHERE id=?",
                            (_now(), key))
            receipt = self._public(self._row(key))
        # Keep staging until the durable receipt commits; a crash can leave an
        # inert, hidden hard link but can never produce another destination.
        try:
            stage.unlink()
        except OSError:
            pass
        return receipt
