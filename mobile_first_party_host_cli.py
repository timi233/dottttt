"""Explicit local operator for the loopback-only first-party phone host.

This is a separate, opt-in owner console, not the app's default entry point.
Use a dedicated existing chat-only workspace (ordinary desktop service
stopped), a previously trusted external TLS certificate/key, and a configured
local model. No network binding selection, credential persistence or logs.
"""
from argparse import ArgumentParser
from contextlib import ExitStack, closing, contextmanager
from getpass import getpass
from pathlib import Path
import os
import re
import signal
import sqlite3
import ssl
import stat
import sys
from threading import current_thread, main_thread
import unicodedata

from assistant_store import AssistantStore
from mobile_first_party_host import _tls_file, open_first_party_mobile_host
from mobile_loopback_text_provider import LoopbackMobileTextProvider
from mobile_windows_private_acl import verify_private_mobile_directory
from server import Workbench


_THREAD = re.compile(r"[a-f0-9]{32}")
_DATABASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,71}\.(?:db|sqlite|sqlite3)")
_CODE = re.compile(r"[0-9]{6}")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_APP_DB_SIDE = ("", "-journal", "-wal", "-shm", ".service-lock", ".service-lock-journal",
                ".service-lock-wal", ".service-lock-shm")
_TASK_TABLES = ("workbench_tasks", "batches", "outbox", "files", "workbench_feishu_jobs")
_HELP = "命令：invite 邀请；approve 核对；devices 设备；allow 允许；revoke 撤权；unpair 解绑；quit 退出。"


class _Stopped(Exception):
    pass


class _Refusal(ValueError):
    """Known operator-actionable refusal with no raw path, payload or secret."""


class _Parser(ArgumentParser):
    def error(self, _message):
        self.exit(2, "参数不完整或无效。请运行 python -m mobile_first_party_host_cli --help。\n")


class _Terminal:
    def read(self, text, *, private=False):
        if private:
            return getpass(text)
        return input(text)

    def write(self, text):
        print(text, flush=True)


def _safe_title(text):
    safe = "".join(c if c.isprintable() and not unicodedata.category(c).startswith("C") else "?"
                   for c in str(text)[:70])
    return safe or "未命名"


def _plain(path, expect, *, optional=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise _Refusal("没有找到指定的本地私有目录或数据库。") from None
    if (not expect(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE
            or expect is stat.S_ISREG and info.st_nlink != 1):
        raise _Refusal("拒绝链接、重解析点或非普通本机文件。")
    return info


def _private_windows_file(path):
    # Use the same binary ACL verifier as the existing private mobile store.
    # No ACL is adjusted; unknown/inherited-grants-outside-owner fail closed.
    from mobile_windows_private_acl import _DIRECTORY, _REPARSE as WIN_REPARSE, _Native, _private_sddl
    try:
        native = _Native()
        handle = native.open(str(path), read_acl=True)
        try:
            attrs, links = native.info(handle)
            return (not attrs & (_DIRECTORY | WIN_REPARSE) and links == 1
                    and _private_sddl(native.sddl(handle), native.user_sid(), directory=False))
        finally:
            native.close(handle)
    except (OSError, TypeError, ValueError, AttributeError):
        return False


def _private_directory(path):
    if not path.is_absolute() or ".." in path.parts:
        raise _Refusal("请使用私有工作目录的绝对路径。")
    local = path.resolve(strict=True)
    info = _plain(path, stat.S_ISDIR)
    if local != path:
        raise _Refusal("私有工作目录不能经过链接或跳转。")
    if os.name == "nt":
        if not verify_private_mobile_directory(local):
            raise _Refusal("Windows 私有目录 ACL 未通过；未修改系统权限。")
    elif info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise _Refusal("工作目录须由当前用户独占访问，例如 Unix 的 0700 私有目录。")
    return local


def _database(directory, name):
    if not isinstance(name, str) or not _DATABASE.fullmatch(name):
        raise _Refusal("数据库须为指定工作目录内的普通文件名。")
    db = directory / name
    for suffix in _APP_DB_SIDE:
        path = db.with_name(name + suffix)
        info = _plain(path, stat.S_ISREG, optional=bool(suffix))
        if info is None:
            continue
        if os.name == "nt":
            if not _private_windows_file(path):
                raise _Refusal("Windows 数据库文件 ACL 未通过；未修改文件。")
        elif info.st_uid != os.geteuid():
            raise _Refusal("数据库不是由当前用户拥有。")
    return db


@contextmanager
def _preflight(db):
    # These queries need neither historical messages nor task/attachment
    # contents. mode=ro ensures a wrong filename never initializes a DB.
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.5)) as conn:
            conn.execute("PRAGMA query_only=ON")
            yield conn
    except sqlite3.Error:
        raise _Refusal("无法只读核对现有数据库；确认普通桌面服务已退出且数据库可用。") from None


def _select_existing_chat(db, thread):
    if type(thread) is not str or not _THREAD.fullmatch(thread):
        raise _Refusal("需要两次提供同一个完整的现有会话编号。")
    with _preflight(db) as conn:
        if conn.execute("SELECT 1 FROM assistant_threads WHERE id=?", (thread,)).fetchone() is None:
            raise _Refusal("指定会话不存在；未启动。")
        # Workbench is exact type-checked by the host and has a normal task
        # worker. Do not start it against any existing attachment/task data
        # (including old imports or outbox rows). Ordinary app Workbench
        # instances also hold the standard exclusive database service lock.
        table_types = dict(conn.execute("SELECT name,type FROM sqlite_master WHERE name IN (?,?,?,?,?)",
                                       _TASK_TABLES))
        for table in _TASK_TABLES:
            if table in table_types and (table_types[table] != "table"
                    or conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None):
                raise _Refusal("独立续聊入口仅使用现有的纯对话工作目录；未打开含附件任务的工作目录。")


def _list_chats(db, console):
    with _preflight(db) as conn:
        rows = conn.execute("""SELECT id, substr(title,1,70) FROM assistant_threads
                           ORDER BY created_at DESC, id LIMIT 40""").fetchall()
    for key, title in rows:
        if type(key) is str and _THREAD.fullmatch(key):
            console.write(f"{key}  {_safe_title(title)}")
    if not rows:
        console.write("这一工作目录没有现有会话。")


def _choose_phone(host, console):
    phones = host.pairing.snapshot().phones
    if not phones:
        console.write("没有已配对设备。")
        return None
    if len({phone.label for phone in phones}) != len(phones):
        console.write("设备显示名称不唯一。为避免选错，本次没有执行。")
        return None
    for number, phone in enumerate(phones, 1):
        console.write(f"{number}. {phone.label}")
    raw = console.read("选设备序号（回车取消）：").strip()
    if not re.fullmatch(r"[1-8]", raw) or int(raw) > len(phones):
        console.write("未选择设备。")
        return None
    return phones[int(raw) - 1]


def run_owner_panel(host, thread, console):
    """Local owner control loop, also usable through an injected test console."""
    console.write(f"本机私有入口：{host.origin}/mobile/chat/")
    console.write(f"仅回环 · 已选择会话 {thread[-8:]} · 未自动授权任何设备。")
    console.write(_HELP)
    while True:
        command = console.read("本机控制 > ").strip().lower()
        if command in ("quit", "exit", "退出"):
            return
        if command in ("help", "帮助", ""):
            console.write(_HELP)
        elif command in ("invite", "邀请"):
            if console.read("创建短时邀请码会替换上一次未完成邀请。输入「创建邀请」确认：").strip() != "创建邀请":
                console.write("未发出邀请。")
                continue
            invitation = host.pairing.new_invitation(confirmed=True)
            if invitation is None:
                console.write("当前无法创建邀请。")
            else:
                # Only the explicitly requested local operator view receives
                # this value. No URLs, command-line arguments, logs or caches.
                console.write(f"临时邀请码（{invitation.valid_for_seconds} 秒）：{invitation.secret}")
                console.write("只在你信任的设备上使用；收到核对请求后运行 approve。")
        elif command in ("approve", "核对"):
            shown = host.pairing.snapshot().comparison
            if shown is None:
                console.write("还没有待核对的配对请求。")
                continue
            console.write(f"电脑核对码：{shown.code}")
            code = console.read("确认设备和电脑显示一致后，输入设备上的六位核对码：", private=True).strip()
            if _CODE.fullmatch(code) and host.pairing.approve(shown, code):
                console.write("比较码核对通过；等设备完成配对。续聊权限还没开启。")
            else:
                console.write("没有批准这次配对。")
        elif command in ("devices", "设备"):
            phones = host.pairing.snapshot().phones
            if not phones:
                console.write("没有已配对设备。")
            for phone in phones:
                console.write(f"{phone.label}：{host.owner_controls.snapshot(phone, thread).status_text}")
        elif command in ("allow", "允许", "revoke", "撤权", "unpair", "解绑"):
            phone = _choose_phone(host, console)
            if phone is None:
                continue
            positive = command in ("allow", "允许")
            unpair = command in ("unpair", "解绑")
            action = "允许续聊" if positive else "解除配对" if unpair else "撤回续聊"
            if console.read(f"{phone.label} · 会话 {thread[-8:]}。输入「{action}」确认：").strip() != action:
                console.write("未变更设备权限。")
                continue
            if phone not in host.pairing.snapshot().phones:
                console.write("该设备已经变更，请重新选择。")
                continue
            if positive:
                success = (host.allow_status_for_thread(phone, confirmed=True)
                           and host.owner_controls.allow(phone, thread, confirmed=True).state == "allowed")
                console.write("已允许这台设备继续当前会话。" if success else "没能开启续聊。")
            elif unpair:
                success = host.pairing.revoke(phone, confirmed=True)
                console.write("已解除这台设备的配对。" if success else "这台设备已不可用。")
            else:
                success = host.owner_controls.revoke(phone, thread, confirmed=True)
                console.write("已撤回这台设备的续聊权限。" if success else "当前没有可撤回的续聊权限。")
        else:
            console.write("未识别命令。输入 help 查看可用操作。")


@contextmanager
def _graceful_sigterm():
    if current_thread() is not main_thread() or not hasattr(signal, "SIGTERM"):
        yield
        return
    previous = signal.getsignal(signal.SIGTERM)

    def stop(_signum, _frame):
        raise _Stopped()

    signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run(args, console):
    directory = _private_directory(Path(args.workspace))
    db = _database(directory, args.database)
    if args.list_threads:
        if args.enable_loopback:
            raise _Refusal("列会话和启动服务须分别运行。")
        _list_chats(db, console)
        return
    if not args.enable_loopback:
        raise _Refusal("默认不开启监听。需要明确指定 --enable-loopback。")
    if args.thread_id != args.confirm_thread or not isinstance(args.thread_id, str):
        raise _Refusal("需要两次提供同一个完整的现有会话编号。")
    if args.model_port is None or not args.model_name or not args.cert_file or not args.key_file:
        raise _Refusal("请指定已有的本机模型端口/名称和外部证书/密钥文件。")
    model = LoopbackMobileTextProvider(args.model_name, args.model_port, enabled=True)
    code = Path(__file__).resolve().parent
    cert = _tls_file(Path(args.cert_file), secret=False, code_root=code)
    key = _tls_file(Path(args.key_file), secret=True, code_root=code)
    if os.name == "nt" and not _private_windows_file(key):
        raise _Refusal("Windows TLS 密钥文件 ACL 未通过；未修改文件。")
    # Check the actual pair before touching the database, and refuse an
    # unexpected encrypted key instead of prompting for a signing password.
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key, password=lambda: "")
    except (OSError, ssl.SSLError):
        raise _Refusal("无法加载指定的证书和密钥；未打开工作目录。") from None
    _select_existing_chat(db, args.thread_id)
    with ExitStack() as exits:
        # Workbench takes its ordinary exclusive service lock before writing
        # anything to the existing database. No competing app is stopped.
        work = exits.enter_context(closing(Workbench(db)))
        assistant = exits.enter_context(closing(AssistantStore(db)))
        host = exits.enter_context(open_first_party_mobile_host(enabled=True, workbench=work,
                    assistant=assistant, thread_id=args.thread_id, local_model=model,
                    cert_file=cert, key_file=key, verify_private_directory=verify_private_mobile_directory))
        try:
            run_owner_panel(host, args.thread_id, console)
        except (EOFError, InterruptedError, KeyboardInterrupt, _Stopped):
            pass
    console.write("本机入口已关闭，本次配对和邀请已撤销。")


def main(argv=None, *, console=None):
    parser = _Parser(description="第一方手机续聊 · 本机专用操作台", allow_abbrev=False)
    parser.add_argument("--workspace", required=True, help="已存在的私有纯会话工作目录，绝对路径")
    parser.add_argument("--database", default="dottttt.sqlite3", help="目录内已存在的数据库文件名")
    parser.add_argument("--list-threads", action="store_true", help="只读列出现有会话编号，不启动服务")
    parser.add_argument("--enable-loopback", action="store_true", help="明确开启本机 IPv4 临时 HTTPS 端口")
    parser.add_argument("--thread-id", help="从现有会话选择的完整编号")
    parser.add_argument("--confirm-thread", help="再次填写同一个会话编号")
    parser.add_argument("--cert-file", help="项目目录以外的本机可信 TLS 证书路径")
    parser.add_argument("--key-file", help="项目目录以外的本机私有 TLS 密钥路径")
    parser.add_argument("--model-port", type=int, help="已知的本机模型端口")
    parser.add_argument("--model-name", help="本机模型名称")
    args = parser.parse_args(argv)
    if console is None:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            print("需要本机交互终端；不会向重定向的输出发放配对凭证。", file=sys.stderr)
            return 2
        console = _Terminal()
    try:
        with _graceful_sigterm():
            _run(args, console)
        return 0
    except _Refusal as error:
        console.write(str(error))
    except (OSError, TypeError, ValueError, RuntimeError, sqlite3.Error, _Stopped, KeyboardInterrupt):
        console.write("本机入口未启动或未确认完全退出。请检查证书、模型、私有目录和普通桌面服务是否占用数据库。")
    return 2


if __name__ == "__main__":
    sys.exit(main())
