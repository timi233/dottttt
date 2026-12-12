"""Layered file memory per bot.

bots/<name>/MEMORY.md        short index, injected into every run (size-capped)
bots/<name>/memory/DATE.md   daily notes, appended by botd after each model run,
                             never injected; read only by the weekly upkeep
bots/<name>/memory/archive/  previous MEMORY.md versions kept by upkeep
"""
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import tempfile


def sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def append_daily_note(bot, when, line):
    path = bot.notes_dir / f"{when:%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        if path.stat().st_size == 0:
            fh.write(f"# {bot.name} · {when:%Y-%m-%d}\n\n")
        fh.write(f"- {when:%H:%M} {line.strip()}\n")


def recent_notes(bot, today, days=7):
    chunks = []
    for i in range(days - 1, -1, -1):
        day = today - timedelta(days=i)
        path = bot.notes_dir / f"{day:%Y-%m-%d}.md"
        if path.exists():
            chunks.append(path.read_text(encoding="utf-8"))
    return "\n".join(chunks)


class Conflict(Exception):
    pass


def write_checked(path, new_text, expected_sha):
    """Write only if the file still has the content the editor/proposal started from."""
    current = Path(path).read_text(encoding="utf-8") if Path(path).exists() else ""
    if sha(current) != expected_sha:
        raise Conflict("文件已被别处修改，请刷新后再保存")
    atomic_write(path, new_text)


def apply_memory(bot, new_text, expected_sha, now=None):
    now = now or datetime.now()
    current = bot.memory()
    if sha(current) != expected_sha:
        raise Conflict("MEMORY.md 在整理提案生成后被改过，提案作废，请重新整理")
    if current.strip():
        atomic_write(bot.notes_dir / "archive" / f"MEMORY-{now:%Y%m%d-%H%M%S}.md", current)
    atomic_write(bot.memory_path, new_text.rstrip() + "\n")
