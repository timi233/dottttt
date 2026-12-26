"""Owner-only development entry for opt-in local recurring reminders (POSIX).

No ordinary service imports this module. Only a freshly created private profile
with our final marker, SQLite application ID and schema version is accepted.
"""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
import time as clock
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
APP = 0x50415231
DB = "cycle-v1.sqlite"
MARK = "cycle-v1.ready"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# POSIX fcntl SQLite locks are process scoped. Closing a separate file
# descriptor for the DB header can release our process's existing lock.
# Serialize our own opens/header reads until the prior connection has closed.
# Independent CLI/window processes still arbitrate via SQLite itself.
_DB_LOCK = threading.RLock()
SCHEMA = """
CREATE TABLE rules(
 id TEXT PRIMARY KEY, title TEXT NOT NULL, zone TEXT NOT NULL, minute TEXT NOT NULL,
 weekday INTEGER, enabled INTEGER NOT NULL CHECK(enabled IN(0,1)),
 since TEXT NOT NULL, last_day TEXT);
CREATE TABLE notices(
 rule_id TEXT NOT NULL REFERENCES rules(id), day TEXT NOT NULL,
 due TEXT NOT NULL, delivered TEXT NOT NULL, PRIMARY KEY(rule_id,day));
"""


def stamp(at):
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError("需要有时区的时刻")
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def current(at):
    return datetime.now(UTC) if at is None else at


def ensure_posix():
    if os.name != "posix":
        raise ValueError("独立开发资料夹目前只支持 POSIX；不会使用 Windows 正式资料夹")


def physical_path(p):
    # Refuse linked/untrusted lexical parents instead of resolving through
    # another account's directory. Sticky system temporary folders are fine.
    p = Path(p).absolute()
    if ".." in p.parts:
        raise ValueError("资料夹路径不能包含上级目录跳转")
    for parent in reversed(p.parents):
        st = parent.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, os.getuid())
                or (st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX)):
            raise ValueError("请使用无符号链接、由本用户或系统控制的父目录")
    return p


def private(p, directory=False, missing_ok=False):
    try:
        st = p.lstat()
    except FileNotFoundError:
        if missing_ok:
            return False
        raise
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
            or (not directory and st.st_nlink != 1)):
        raise ValueError("仅支持本用户独占的普通文件与资料夹")
    return True


def companions(p):
    found = set()
    for suffix in ("-journal", "-wal", "-shm"):
        # Missing companion is normal between transactions. A symlink to a
        # missing target is still a present, unsafe leaf (lstat, not exists).
        if private(p / (DB + suffix), missing_ok=True):
            found.add(suffix)
    if found - {"-journal"}:
        # v1 is a single-database rollback-journal profile. WAL read-only
        # connections can still open/update SHM; no WAL mode here at all.
        raise ValueError("独立资料夹 v1 不接受 WAL/SHM 模式")
    return found


def marker(p, kind):
    # Written last: an interrupted init/copy never opens as a runnable profile.
    with (p / MARK).open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write((kind + "\n").encode("ascii"))


def fresh(p):
    ensure_posix()
    p = physical_path(p)
    p.mkdir(mode=0o700, parents=False, exist_ok=False)
    private(p, True)
    with (p / DB).open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
    if companions(p):
        raise ValueError("新资料夹不得有现存日志")
    return p


@contextmanager
def db(p, *, kind="profile", write=False, recover=False):
    with _DB_LOCK, _checked_db(p, kind=kind, write=write, recover=recover) as c:
        yield c


@contextmanager
def _checked_db(p, *, kind, write, recover):
    ensure_posix()
    p = physical_path(p)
    private(p, True)
    private(p / MARK)
    private(p / DB)
    # No SQLite connection (even mode=ro) until all leaves are checked and
    # the file header confirms rollback-journal SQLite, not WAL mode.
    companions(p)
    with (p / DB).open("rb") as f:
        header = f.read(20)
    if header[:16] != b"SQLite format 3\0" or header[18:20] != b"\1\1":
        raise ValueError("独立资料夹 v1 需要普通回滚日志 SQLite 格式")
    with (p / MARK).open("rb") as f:
        mark = f.read(16)
    if mark != (kind + "\n").encode("ascii"):
        raise ValueError("不是可用的独立开发资料夹或快照")
    if kind != "profile" and (write or recover):
        raise ValueError("快照始终只读")
    # Ordinary listing and snapshot sources stay mode=ro. Explicit owner
    # mutation/scan/recover may allow SQLite to roll back an own hot journal;
    # only write=True starts an application writer transaction.
    mode = "rw" if write or recover else "ro"
    with closing(sqlite3.connect((p / DB).absolute().as_uri() + "?mode=" + mode,
                                 uri=True, timeout=2.0)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA trusted_schema=OFF")
        c.execute("PRAGMA foreign_keys=ON")
        if ((c.execute("PRAGMA application_id").fetchone()[0],
             c.execute("PRAGMA user_version").fetchone()[0]) != (APP, 1)):
            raise ValueError("资料库格式不匹配")
        if write:
            c.execute("BEGIN IMMEDIATE")
        with c:
            yield c


def init(p):
    p = fresh(p)
    with closing(sqlite3.connect(p / DB)) as c:
        c.executescript(f"PRAGMA application_id={APP}; PRAGMA user_version=1;" + SCHEMA)
    marker(p, "profile")


def copy_profile(src, dst, *, restore):
    # A snapshot cannot be run; a restored profile cannot generate reminders
    # until its owner explicitly enables an individual rule again.
    with db(src, kind="snapshot" if restore else "profile") as original:
        dst = Path(dst)
        if dst.resolve().is_relative_to(Path(src).resolve()):
            raise ValueError("副本必须在原资料夹以外")
        dst = fresh(dst)
        with closing(sqlite3.connect(dst / DB)) as target:
            original.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("副本核对失败")
            if restore:
                with target:
                    target.execute("UPDATE rules SET enabled=0")
        marker(dst, "profile" if restore else "snapshot")


def add(p, title, zone, minute, weekday=None, at=None):
    title = title.strip()
    if not title or len(title) > 160 or any(ord(ch) < 32 for ch in title):
        raise ValueError("提醒内容应为 1–160 个单行字符")
    if not isinstance(zone, str) or not zone.strip():
        raise ValueError("请指定 IANA 时区，例如 Asia/Shanghai")
    ZoneInfo(zone)  # Explicit zone, no host default or fixed-offset guess.
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", minute):
        raise ValueError("请输入 24 小时时间 HH:MM")
    if weekday is not None and weekday not in DAYS:
        raise ValueError("每周规则应指定 Mon 至 Sun")
    ident = uuid4().hex
    with db(p, write=True) as c:
        c.execute("INSERT INTO rules VALUES (?, ?, ?, ?, ?, 1, ?, NULL)",
                  (ident, title, zone, minute, DAYS.index(weekday) if weekday else None,
                   stamp(current(at))))
    return ident


def enable(p, ident, enabled, at=None):
    with db(p, write=True) as c:
        old = c.execute("SELECT enabled FROM rules WHERE id=?", (ident,)).fetchone()
        if old is None:
            raise ValueError("未找到指定规则")
        if bool(old[0]) != enabled:
            # Resume starts now: do not backfill the deliberately stopped span.
            c.execute("UPDATE rules SET enabled=?, since=? WHERE id=?",
                      (int(enabled), stamp(current(at)), ident))


def latest(rule, now):
    zone = ZoneInfo(rule["zone"])
    today = now.astimezone(zone).date()
    # At most two weeks + today, even after years offline. Only latest eligible
    # occurrence, never a backlog. A whole skipped date or weekly DST gap can
    # require looking back one more week. No minutes/months based approximation.
    for back in range(15):
        day = today - timedelta(days=back)
        sday = day.isoformat()
        if rule["last_day"] is not None and sday <= rule["last_day"]:
            break
        if rule["weekday"] is not None and day.weekday() != rule["weekday"]:
            continue
        local = datetime.combine(day, time.fromisoformat(rule["minute"]))
        # Use first instant of duplicated wall time; skip nonexistent wall time.
        instant = local.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if instant.astimezone(zone).replace(tzinfo=None) != local:
            continue
        due = stamp(instant)
        if due < rule["since"]:
            break
        if instant <= now:
            return sday, due
    return None


def tick(p, at=None):
    now = current(at)
    when = stamp(now)
    inserted = 0
    active = "SELECT * FROM rules WHERE enabled=1"
    with db(p, recover=True) as c:
        if not any(latest(rule, now) for rule in c.execute(active)):
            return 0  # Idle scans do not take a writer lock.
    with db(p, write=True) as c:
        for rule in c.execute(active).fetchall():
            candidate = latest(rule, now)
            if candidate:
                day, due = candidate
                # Notice + watermark become durable together; stop/restart or
                # concurrent pollers cannot split the decision from the write.
                c.execute("INSERT INTO notices VALUES (?,?,?,?)", (rule["id"], day, due, when))
                c.execute("UPDATE rules SET last_day=? WHERE id=?", (day, rule["id"]))
                inserted += 1
    return inserted


def recover_profile(p):
    """Explicit owner action: SQLite may roll back an own hot journal, no tick."""
    with db(p, recover=True) as c:
        if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("独立资料夹检查失败")


def records(p, what):
    q = {"rules": "SELECT * FROM rules ORDER BY rowid",
         "notices": """SELECT n.*, r.title,r.zone,r.minute FROM notices n JOIN rules r
           ON n.rule_id=r.id ORDER BY n.delivered DESC,n.rowid DESC"""}
    with db(p) as c:
        return [dict(r) for r in c.execute(q[what])]


def main(args=None):
    cli = argparse.ArgumentParser(description="独立开发版 · 本机周期提醒（不读写普通助理资料）")
    cli.add_argument("profile", type=Path)
    sub = cli.add_subparsers(dest="action", required=True)
    for act in ("init","rules","notices","window","recover"):
        sub.add_parser(act)
    sub.add_parser("run").add_argument("--once", action="store_true", help="只检查一次，不启动后台服务")
    add_cmd = sub.add_parser("add")
    add_cmd.add_argument("title")
    add_cmd.add_argument("--zone", required=True)
    add_cmd.add_argument("--time", required=True)
    add_cmd.add_argument("--weekday", choices=DAYS)
    for act in ("stop","resume"):
        sub.add_parser(act).add_argument("id")
    for act in ("snapshot","restore"):
        sub.add_parser(act).add_argument("new_dir", type=Path)
    ns = cli.parse_args(args)
    try:
        p, a = ns.profile, ns.action
        if a == "init":
            init(p)
        elif a == "recover":
            recover_profile(p)
            print("资料夹已检查；未扫描或登记提醒。")
        elif a == "add":
            print(add(p, ns.title, ns.zone, ns.time, ns.weekday))
        elif a in ("stop","resume"):
            enable(p, ns.id, a == "resume")
        elif a in ("rules","notices"):
            print(json.dumps(records(p, a), ensure_ascii=False, indent=2))
        elif a in ("snapshot","restore"):
            copy_profile(p, ns.new_dir, restore=a == "restore")
        elif a == "window":
            if __package__:
                from .recurring_window import open_window
            else:
                from recurring_window import open_window
            open_window(p)
        elif a == "run":
            while True:
                tick(p)
                if ns.once:
                    break
                clock.sleep(5)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error, ZoneInfoNotFoundError) as err:
        print(f"未完成：{err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
