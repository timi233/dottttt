"""Recover one chosen conversation into a NEW private Linux workspace. Offline, opt-in."""
import argparse
from contextlib import closing, contextmanager
import ctypes
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from unix_frozen_entry import _absolute, _identity, _parent
from windows_ordinary_backup import _COPY_SECONDS, _MAX_BYTES, _schema
from windows_ordinary_backup_chat_catalog import _catalog_page, _catalog_rows
from windows_ordinary_backup_chat_projection import _project_rows
from windows_ordinary_backup_preflight import _validated_image
from windows_ordinary_backup_schema import V3

# The Linux tool never imports a Windows write/restore entry.
_TARGET = re.compile(r"recovered-[a-z0-9][a-z0-9-]{0,39}")

_MAIN = "assistant.sqlite"
_ERRORS = (ValueError, OSError, RuntimeError, sqlite3.Error, AttributeError, OverflowError)


def _require(ok):
    if not ok:
        raise ValueError("目录、文件或会话选择未通过核对")


def _timer():
    end = monotonic() + _COPY_SECONDS
    def check():
        if monotonic() >= end:
            raise TimeoutError("超出恢复时间限制")
    return check


def _paths(source, target):
    _require(sys.platform == "linux" and os.name == "posix")
    source, target = _absolute(Path(source)), _absolute(Path(target))
    _require(source.name == _MAIN and _TARGET.fullmatch(target.name)
             and all(c.isprintable() for c in str(source) + str(target)))
    return source, target


def _stamp(s):
    return (s.st_dev, s.st_ino, s.st_uid, s.st_mode, s.st_nlink, s.st_size,
            s.st_mtime_ns, s.st_ctime_ns)


@contextmanager
def _fd(name, flags, parent):
    f = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    try:
        yield f
    finally:
        os.close(f)


def _only_db(folder):
    with os.scandir(folder) as members:
        first = next(members, None)
        return first is not None and first.name == _MAIN and next(members, None) is None


class _DestinationExists(ValueError):
    """The requested new leaf already exists; never overwrite it."""


def _absent(folder, name):
    try:
        os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise _DestinationExists("目标已经存在")


def _source_file(s):
    return (stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and s.st_nlink == 1
            and s.st_mode & 0o400 and not (s.st_mode & 0o077) and 100 <= s.st_size <= _MAX_BYTES)


@contextmanager
def _source_fd(parent):
    # Keep pathname resolution metadata-only until this exact source inode
    # is proved regular, private, single-link and bounded. O_NONBLOCK alone
    # does not avoid a FIFO/device data open. Refuse unsupported O_PATH or
    # proc-fd reopen; never fall back to a pathname-based data open.
    before = os.stat(_MAIN, dir_fd=parent, follow_symlinks=False)
    _require(_source_file(before))
    pin = os.open(_MAIN, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    try:
        _require(_stamp(os.fstat(pin)) == _stamp(before))
        fd = os.open(f"/proc/self/fd/{pin}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            _require(_stamp(os.fstat(fd)) == _stamp(before)
                     and _stamp(os.stat(_MAIN, dir_fd=parent, follow_symlinks=False)) == _stamp(before))
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(pin)


def _read(fd, check):
    s = os.fstat(fd)
    _require(_source_file(s))
    buf = bytearray()
    while len(buf) < s.st_size:
        check()
        chunk = os.read(fd, min(1024 * 1024, s.st_size - len(buf)))
        _require(chunk)
        buf.extend(chunk)
    _require(not os.read(fd, 1) and _stamp(os.fstat(fd)) == _stamp(s))
    return buf, _stamp(s)


@contextmanager
def _image(source, target):
    check = _timer()
    with _parent(source) as src, _parent(target) as dst:
        ids = _identity(os.fstat(src)), _identity(os.fstat(dst))
        _require(ids[0] != ids[1] and _only_db(src))
        _absent(dst, target.name)
        with _source_fd(src) as f:
            image, state = _read(f, check)
            def review():
                check()
                with _parent(source) as s, _parent(target) as d:
                    _require((_identity(os.fstat(s)), _identity(os.fstat(d))) == ids
                             and _only_db(s) and _stamp(os.fstat(f)) == state
                             and _stamp(os.stat(_MAIN, dir_fd=s, follow_symlinks=False)) == state)
            review()
            yield image, (*ids, state, sha256(image).digest()), check, review
            review()


@dataclass(frozen=True, repr=False)
class Selection:
    source: Path
    target: Path
    binding: tuple
    rows: tuple
    more: bool
    number: int = 1


def inspect(source, target):
    source, target = _paths(source, target)
    with _image(source, target) as (image, binding, check, _):
        with _validated_image(image, check) as db:
            rows, more = _catalog_rows(db, check)
    return Selection(source, target, binding, rows, more)


class _PageStep(Enum):
    NEWER = -1
    OLDER = 1


def _change_page(plan, step):
    _require(type(plan) is Selection and plan.rows and type(step) is _PageStep)
    newer = step is _PageStep.NEWER
    _require(plan.number > 1 if newer else plan.more)
    anchor = (plan.rows[0] if newer else plan.rows[-1]).id
    # An explicit page gesture authorizes only another bounded catalog read.
    # Bind all pages to the same source image, inode and destination parent;
    # do not auto-restart at page 1 or retain a prior selection upon failure.
    with _image(plan.source, plan.target) as (image, binding, check, _):
        _require(binding == plan.binding)
        with _validated_image(image, check) as db:
            rows, more_in_direction = _catalog_page(db, check, anchor=anchor, newer=newer)
            _require(rows and (not newer or more_in_direction == (plan.number > 2)))
    return Selection(plan.source, plan.target, binding, rows, True if newer else more_in_direction,
                     plan.number + step.value)


def _clean_copy(rows, check):
    # Create only the application's audited schema, never DDL from the source.
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN")
        for kind in ("table", "index", "trigger"):
            for typ, _, _, sql in V3:
                if kind == typ and sql is not None:
                    db.execute(sql)
        _require(_schema(db) == V3)
        (t,) = rows.threads
        db.execute("INSERT INTO assistant_threads(rowid,id,title,created_at) VALUES(?,?,?,?)",
                   (t.rowid, t.id, t.title, t.created_at))
        db.executemany("INSERT INTO assistant_messages(rowid,id,thread_id,role,text,created_at) "
                       "VALUES(?,?,?,?,?,?)", ((m.rowid, m.id, m.thread_id, m.role, m.text, m.created_at)
                                              for m in rows.messages))
        db.commit()
        result = db.serialize()
    with _validated_image(result, check) as db:
        for typ, name, _, _ in V3:
            if typ == "table" and name not in ("assistant_threads", "assistant_messages"):
                _require(db.execute(f"SELECT 1 FROM main.{name} LIMIT 1").fetchone() is None)
        _require(db.execute("SELECT count(*) FROM assistant_threads").fetchone() == (1,)
                 and db.execute("SELECT count(*) FROM assistant_messages").fetchone() == (len(rows.messages),)
                 and _project_rows(db, (t.id,), check) == rows)
    return result


def _publish(parent, stage, target):
    # Never fall back to plain rename, which can replace even a directory on Unix.
    fn = ctypes.CDLL(None, use_errno=True).renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(parent, os.fsencode(stage), parent, os.fsencode(target), 1) != 0:  # RENAME_NOREPLACE
        raise OSError(ctypes.get_errno(), "未发布")


def _probe_recovery_path(target, check):
    """Test this Python's SQLite filename budget using only synthetic scratch.

    The ordinary Workbench opens a separate SQLite service-lock database,
    which has a longer pathname than assistant.sqlite and its own journal.
    A filesystem can accept our FD-based publish even if SQLite cannot
    reopen it. Probe at least that many encoded pathname bytes, using the
    same default VFS and an actual rollback-journal transaction. No arbitrary
    SQLite length constant, no SQLite data open of the source or target.
    """
    required = len(os.fsencode(target / (_MAIN + ".service-lock")))
    with TemporaryDirectory(prefix="dottttt-recovery-path-", dir="/tmp") as scratch:
        parent = Path(scratch).resolve(strict=True)
        base = "probe.sqlite"
        minimum = len(os.fsencode(parent / base))
        total = max(required, minimum)
        # Bound the synthetic allocation by the scratch filesystem's path
        # capability including the associated journal; this is not a
        # hard-coded SQLite VFS limit and does not inspect the destination.
        bound = os.pathconf(parent, "PC_PATH_MAX")
        _require(0 < bound and total + len("-journal") < bound)
        extra = total - minimum
        while extra > 160:
            check()
            parent /= "d" * 159
            parent.mkdir(mode=0o700)
            extra -= 160
        probe = parent / ("p" * extra + base)
        _require(len(os.fsencode(probe)) == total)
        probe.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(probe.as_uri() + "?mode=rw", uri=True,
                                     isolation_level=None, timeout=0)) as db:
            _require(db.execute("PRAGMA journal_mode").fetchone() == ("delete",))
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE path_probe(value INTEGER)")
            db.execute("INSERT INTO path_probe VALUES(1)")
            _require(probe.with_name(probe.name + "-journal").is_file())
            db.commit()
            _require(db.execute("SELECT value FROM path_probe").fetchall() == [(1,)])
        check()


def _save(plan, data, check_source):
    check = _timer()
    with _parent(plan.target) as parent:
        _require(_identity(os.fstat(parent)) == plan.binding[1])
        _absent(parent, plan.target.name)
        stage = ".chat-recovery-stage-" + uuid4().hex
        os.mkdir(stage, 0o700, dir_fd=parent)
        with _fd(stage, os.O_DIRECTORY | os.O_RDONLY, parent) as folder:
            def check_name(name):
                with _parent(plan.target) as visible:
                    a = os.fstat(folder)
                    b = os.stat(name, dir_fd=visible, follow_symlinks=False)
                    _require(_identity(os.fstat(visible)) == plan.binding[1] and _identity(a) == _identity(b)
                             and a.st_uid == os.geteuid() and stat.S_IMODE(a.st_mode) == 0o700)
            check_name(stage)
            with _fd(_MAIN, os.O_RDWR | os.O_CREAT | os.O_EXCL, folder) as f:
                buf = memoryview(data)
                while buf:
                    check()
                    n = os.write(f, buf[:1024*1024])
                    _require(n > 0)
                    buf = buf[n:]
                os.fsync(f)
                def verify():
                    os.lseek(f, 0, os.SEEK_SET)
                    actual, mark = _read(f, check)
                    _require(actual == data and _only_db(folder)
                             and mark == _stamp(os.stat(_MAIN, dir_fd=folder, follow_symlinks=False)))
                verify()
                os.fsync(folder)
                check_name(stage)
                check_source()
                _publish(parent, stage, plan.target.name)
                os.fsync(parent)
                check_name(plan.target.name)
                verify()
    # No cleanup of uncertain names and no automatic launch/retry.


def recover(plan, ident, *, confirmed=False):
    if confirmed is not True or type(plan) is not Selection:
        return False
    row = next((r for r in plan.rows if r.id == ident), None)
    if row is None:
        return False
    try:
        _paths(plan.source, plan.target)
        with _image(plan.source, plan.target) as (data, binding, check, review):
            _require(binding == plan.binding)
            with _validated_image(data, check) as db:
                rows = _project_rows(db, (ident,), check)
                (t,) = rows.threads
                _require((t.id, t.title, t.created_at, len(rows.messages)) ==
                         (row.id, row.title, row.created_at, row.message_count))
            _probe_recovery_path(plan.target, check)
            output = _clean_copy(rows, check)
            review()
            _save(plan, output, review)
    except _ERRORS:
        return False
    return True


def _label(text):
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def select(root, plan):
    import tkinter as tk
    from tkinter import ttk
    root.title("Dottttt · 取回一段聊天")
    frame = ttk.Frame(root, padding=16)
    frame.pack(fill="both", expand=True)
    # Reserve the action bar and selected-chat review before packing
    # potentially tall content. Full paths may legally be thousands of
    # characters; they must not displace the list or confirmation controls.
    bar = ttk.Frame(frame)
    bar.pack(side="bottom", fill="x", pady=(8, 0))
    detail_panel = ttk.Frame(frame)
    detail_panel.pack(side="bottom", fill="x", pady=(6, 0))
    detail = tk.Text(detail_panel, name="selected_chat", height=4, width=1, wrap="char",
                     exportselection=False, takefocus=True, undo=False)
    scroll = ttk.Scrollbar(detail_panel, orient="vertical", command=detail.yview)
    scroll.pack(side="right", fill="y")
    detail.configure(yscrollcommand=scroll.set)
    detail.pack(fill="both", expand=True)
    ttk.Label(frame, text="从备份取回聊天", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
    notice = ttk.Label(
        frame, text=("这会从冷备份创建可单独打开的新工作区，不是打开只读聊天存档。"
                     "只复制所选聊天文字，不复制附件、任务或批准；不覆盖原工作区，不自动启动。"),
        wraplength=600, justify="left")
    notice.pack(anchor="w", pady=(4, 6), fill="x")
    # Keep the exact source and destination reviewable without increasing
    # natural window height according to a path's length. No elision and
    # no editable control that could change either bound path.
    ttk.Label(frame, text="核对完整路径（可滚动查看）").pack(anchor="w")
    paths_panel = ttk.Frame(frame)
    paths_panel.pack(fill="x", pady=(2, 6))
    paths = tk.Text(paths_panel, name="recovery_paths", height=3, width=1,
                    wrap="char", exportselection=False, undo=False, takefocus=True)
    path_scroll = ttk.Scrollbar(paths_panel, orient="vertical", command=paths.yview)
    path_scroll.pack(side="right", fill="y")
    paths.configure(yscrollcommand=path_scroll.set)
    paths.pack(fill="x", expand=True)
    paths.insert("1.0", f"只读备份：{plan.source}\n新工作区：{plan.target}")
    paths.configure(state="disabled")
    def fit_notice(event):
        if event.widget is frame:
            notice.configure(wraplength=max(160, min(600, event.width - 32)))
    frame.bind("<Configure>", fit_notice)

    # Keep paging controls away from the cancel/write row. A short/narrow
    # desktop should never have to hide the final explicit decision.
    pager = None
    if plan.more or plan.number > 1:
        pager = ttk.Frame(frame, name="pages")
        pager.pack(fill="x")
        ttk.Label(pager, text=f"第 {plan.number} 页 · 每页最多 16 段").pack(side="left")
    box = tk.Listbox(frame, name="chats", width=74, height=6, exportselection=False)
    box.pack(fill="both", expand=True)
    for i, row in enumerate(plan.rows):
        title = _label(row.title)
        short = title if len(title) <= 20 else title[:19] + "…"
        # Same titles/timestamps/counts are legal. Page ordinal distinguishes
        # them without claiming that a partial opaque ID is unique.
        when = row.created_at[:16].replace("T", " ")
        box.insert("end", f"{short}  ·  {row.message_count} 条  ·  {when} UTC  ·  #{i+1:02d}")
    choice = reviewed = None
    def render_selected(row):
        nonlocal reviewed
        reviewed = row.id if row is not None else None
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        if row is not None:
            text = (f"完整标题：{_label(row.title)}\n创建时间：{row.created_at}  ·  {row.message_count} 条"
                    f"\n完整会话编号：{row.id}")
        else:
            text = ("请选择一段聊天，可在这里核对完整标题、创建时间和编号。" if plan.rows
                    else "备份目录中没有会话；可以取消，不会创建新工作区。")
        detail.insert("1.0", text)
        detail.configure(state="disabled")
        detail.yview_moveto(0)
        ok.configure(state="normal" if reviewed is not None else "disabled")
    def selection():
        index = box.curselection()
        return plan.rows[index[0]] if len(index) == 1 and 0 <= index[0] < len(plan.rows) else None
    def submit():
        nonlocal choice
        row = selection()
        if row is not None and row.id == reviewed:
            choice = reviewed
            root.quit()
        else:
            # Never act on a stale detail after a selection change. Require
            # another deliberate selection and confirmation, not a fallback.
            render_selected(None)
    cancel = ttk.Button(bar, name="cancel", text="取消", command=root.quit)
    cancel.pack(side="left")
    ok = ttk.Button(bar, name="confirm", text="仅将所选聊天写入上述新目录", state="disabled", command=submit)
    ok.pack(side="right")
    if pager is not None:
        def browse(step):
            nonlocal choice
            choice = step
            root.quit()
        for name, label, step, enabled in (
            ("newer", "较新一页", _PageStep.NEWER, plan.number > 1),
            ("older", "更早一页", _PageStep.OLDER, plan.more),
        ):
            ttk.Button(pager, name=name, text=label, state="normal" if enabled else "disabled",
                       command=lambda step=step: browse(step)).pack(side="left", padx=(4, 0))
    box.bind("<<ListboxSelect>>", lambda _: render_selected(selection()))
    render_selected(None)
    for field in (paths, detail):
        field.bind("<Tab>", lambda event: (event.widget.tk_focusNext().focus_set(), "break")[1])
        field.bind("<Shift-Tab>", lambda event: (event.widget.tk_focusPrev().focus_set(), "break")[1])
        field.bind("<ISO_Left_Tab>", lambda event: (event.widget.tk_focusPrev().focus_set(), "break")[1])
    cancel.focus_set()
    try:
        root.mainloop()
    finally:
        frame.destroy()
    return choice


def main(argv=None):
    p = argparse.ArgumentParser(description="Linux 桌面：从私有单文件冷备份取回一段聊天")
    p.add_argument("--backup", required=True, type=Path)
    p.add_argument("--new-workspace", required=True, type=Path)
    args = p.parse_args(argv)
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        print("本机 Python 缺少 Tk；未读取备份或创建工作区。", file=sys.stderr)
        return 2
    try:
        root = tk.Tk()
    except tk.TclError:
        print("无法打开桌面；未读取备份或创建工作区。", file=sys.stderr)
        return 2
    write_requested = False
    try:
        root.withdraw()
        if not messagebox.askokcancel("查看备份的会话目录？", f"将读取：{_label(str(args.backup))}\n"
                                      "只列出会话，不会自动恢复。", parent=root, default="cancel"):
            return 0
        plan = inspect(args.backup, args.new_workspace)
        if not plan.rows:
            messagebox.showinfo("没有可取回的聊天", "这个备份里没有会话。未创建新工作区。", parent=root)
            return 0
        root.protocol("WM_DELETE_WINDOW", root.quit)
        root.bind("<Escape>", lambda _: root.quit())
        root.deiconify()
        while True:
            chosen = select(root, plan)
            if not isinstance(chosen, _PageStep):
                break
            plan = _change_page(plan, chosen)
        if chosen is None:
            return 0
        root.withdraw()
        write_requested = True
        if not recover(plan, chosen, confirmed=True):
            raise ValueError("未通过核对")
        messagebox.showinfo("已取回一段聊天", f"新工作区：{plan.target}\n未启动服务。", parent=root)
        return 0
    except (*_ERRORS, tk.TclError) as exc:
        if write_requested:
            title = "未确认恢复成功"
            message = ("请保留原件和可能的暂存目录，不要启动未确认的副本。"
                       "若新目录路径过长，请改用更短的私有目录并重新核对确认。")
        elif isinstance(exc, _DestinationExists):
            title = "目标已存在，未恢复"
            message = ("尚未创建或覆盖任何工作区。请保留已有目录，用一个尚不存在的"
                       " recovered- 开头的新目录名重新运行。")
        else:
            title = "没有进入恢复步骤"
            message = ("只读核对未通过，或选择窗口未能完成。尚未写入新工作区。"
                       "请核对备份、私有目录和新目录名后再试。")
        messagebox.showerror(title, message, parent=root)
        return 2
    finally:
        root.destroy()


if __name__ == "__main__":
    raise SystemExit(main())
