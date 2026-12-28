#!/usr/bin/env -S python3 -IBS
"""Per-user Dottttt source installation for macOS and Linux, offline by default."""
import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
import sys


PROGRAM = ".dottttt-program"
ENTRY, LOCK, STATE, MANIFEST = "dottttt", "use.lock", "managed.json", "payload.json"
MARKER = b"Dottttt user source distribution lock v1\n"
MAX_BYTES = 2 * 1024 * 1024
MAX_PAYLOAD = 8 * 1024 * 1024
MAX_RELEASES = 32
MAX_RELEASE_FILES = 113
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
NAME = re.compile(r"[a-z][a-z0-9_]{0,79}\.(?:py|html|css|mjs)\Z")
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
UNIT = "当前安装的程序目录"
SYSTEM_STICKY_TEMP = {Path(p) for p in (
    "/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp", "/private/var/folders",
)}
# This is a source-distribution allowlist, not a scan of a user's checkout.
# It includes the runtime dependency closure, not tests, models, configs, or data.
MODULES = """
    ordinary_history_archive ordinary_history_snapshot
    ordinary_native_text_entry ordinary_native_text_owner
    native_attachment_review ordinary_attachment_model_entry attachment_model_workbench
    attachment_model_transport attachment_model_owner attachment_model_projection openqa_physical_evidence
    attachment_office_sources attachment_typed_sources attachment_typed_projection attachment_typed_field attachment_row_witness
    desktop_local_model_dialog desktop_local_model_probe
    approved_action assistant_api assistant_desktop assistant_proposal assistant_store
    attachment_answer_verifier attachment_chronology attachment_evidence_packet attachment_mentions
    attachment_numeric_comparison attachment_version_changes
    desktop desktop_local_model_settings docx_evidence feishu_intake file_watch file_watch_workbench inbox
    literal_fields managed_memory_lookup mobile_attachment_owner_dialog mobile_backend_local
    mobile_coordinator_device_proof mobile_coordinator_mailbox mobile_coordinator_service
    mobile_desktop_operation_permit mobile_desktop_phone_setup mobile_desktop_phone_setup_dialog mobile_first_party_attachment_protocol mobile_first_party_attachments
    mobile_first_party_chat mobile_first_party_context mobile_first_party_host
    mobile_first_party_send_bootstrap mobile_gateway_core mobile_grants mobile_local_operation_ipc mobile_local_stage_ipc mobile_loopback_text_provider
    mobile_model_call mobile_model_consent_dialog mobile_model_context mobile_model_coordinator
    mobile_model_live_consent mobile_model_owner_control mobile_native_operation_authority mobile_native_thread_access
    mobile_outbound_client mobile_outbound_desktop_controls mobile_outbound_https mobile_outbound_identity mobile_outbound_owner mobile_outbound_owner_dialog
    mobile_outbound_runtime mobile_outbound_turn mobile_outbound_workspace mobile_owner_workspace mobile_pairing_dialog mobile_pairing_owner mobile_policy
    mobile_private_phone_network mobile_private_phone_preflight mobile_projection
    mobile_readonly_protocol mobile_sessions mobile_windows_private_acl openqa_publication
    paired_docx record_word_pair result_export server unix_launcher
    windows_tk_startup_geometry xlsx_intake xlsx_query
""".split()
ASSETS = """
    web.html assistant_web.html mobile_first_party_pair.html mobile_first_party_pair.css mobile_first_party_pair.mjs
    mobile_first_party_phone.html mobile_first_party_phone.css mobile_first_party_phone.mjs
    mobile_conversation_composer.css mobile_conversation_composer.mjs
""".split()
# The opt-in Linux recovery entry has a separate, verified dependency closure.
# Linux bundle builds may request it explicitly. Never include it on macOS.
RECOVERY_MODULES = (
    "linux_recover_chat", "mobile_windows_app_preflight", "mobile_windows_private_workspace",
    "unix_frozen_dialogs", "unix_frozen_entry", "windows_ordinary_backup",
    "windows_ordinary_backup_chat_catalog", "windows_ordinary_backup_chat_projection",
    "windows_ordinary_backup_preflight", "windows_ordinary_backup_schema",
) if sys.platform == "linux" else ()
CORE_FILES = tuple(sorted([name + ".py" for name in MODULES] + ASSETS))
FILES = tuple(sorted((*CORE_FILES, *(name + ".py" for name in RECOVERY_MODULES))))
REQUIRED = {"unix_launcher.py", "server.py", "desktop.py", "assistant_desktop.py", "web.html", "assistant_web.html"}


class InstallError(Exception):
    pass


def bad(message):
    raise InstallError(message)


def encoded(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n"


def digest(value):
    return sha256(value).hexdigest()


def is_digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def check_home_component(path, info, uid, *, final):
    mode = stat.S_IMODE(info.st_mode)
    if final:
        if path == Path("/") or info.st_uid != uid or mode & 0o022:
            bad("HOME 必须属于当前用户、不能让其他用户写入，也不能是根目录。")
    elif info.st_uid not in (0, uid) or (mode & 0o022 and not (
            info.st_uid == 0 and mode & stat.S_ISVTX and path in SYSTEM_STICKY_TEMP)):
        # Under a root-owned sticky temp directory, the next component must
        # still belong to the owner or root; an unrelated UID cannot swap it.
        bad("HOME 的上级目录不安全；请使用其他用户无法改名或替换的物理路径。")


@contextmanager
def directory(path, *, owner=False):
    if not path.is_absolute() or ".." in path.parts or path.anchor != "/":
        bad("目录必须是无跳转的绝对路径。")
    current = Path("/")
    parent = os.open(current, DIR_FLAGS)
    try:
        for component in path.parts[1:]:
            if owner:
                check_home_component(current, os.fstat(parent), os.getuid(), final=False)
            child = os.open(component, DIR_FLAGS, dir_fd=parent)
            os.close(parent)
            parent = child
            current /= component
        if owner:
            check_home_component(current, os.fstat(parent), os.getuid(), final=True)
        yield parent
    finally:
        os.close(parent)


def same_inode(parent, name, opened):
    try:
        actual = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    reserved = os.fstat(opened)
    return (actual.st_dev, actual.st_ino) == (reserved.st_dev, reserved.st_ino)


@contextmanager
def subdir(parent, name):
    child = os.open(name, DIR_FLAGS, dir_fd=parent)
    try:
        info = os.fstat(child)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            bad(f"{UNIT}不是当前用户的私有目录；未接管。")
        yield child
    finally:
        os.close(child)


def file_bytes(directory_fd, name, *, mode=None):
    fd = os.open(name, FILE_FLAGS, dir_fd=directory_fd)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or not 1 <= before.st_size <= MAX_BYTES
                or (mode is not None and (before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != mode))):
            bad(f"文件 {name} 不是预期的独占普通文件；未读取或覆盖。")
        with os.fdopen(os.dup(fd), "rb") as stream:
            value = stream.read(MAX_BYTES + 1)
        after = os.fstat(fd)
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if (len(value) != before.st_size or before.st_mtime_ns != after.st_mtime_ns or after.st_nlink != 1
                or (after.st_dev, after.st_ino) != (named.st_dev, named.st_ino)):
            bad(f"文件 {name} 在读取时发生变化；已停止。")
        return value
    finally:
        os.close(fd)


def flush_file(fd, contents):
    with os.fdopen(os.dup(fd), "wb") as output:
        output.write(contents)
        output.flush()
    os.fsync(fd)


def new_file(parent, name, contents, mode=0o600):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=parent)
    try:
        flush_file(fd, contents)
    except BaseException:
        if same_inode(parent, name, fd):
            os.unlink(name, dir_fd=parent)
        raise
    finally:
        os.close(fd)


def state_doc(root):
    raw = file_bytes(root, STATE, mode=0o600)
    try:
        state = json.loads(raw)
        if type(state) is not dict or set(state) != {"schema", "manager", "active", "previous", "versions"}:
            raise ValueError
        versions = state["versions"]
        if (type(state["schema"]) is not int or state["schema"] != 1 or not is_digest(state["manager"])
                or not isinstance(versions, list) or not 1 <= len(versions) <= MAX_RELEASES
                or not all(map(is_digest, versions)) or len(versions) != len(set(versions))
                or state["active"] not in versions or (state["previous"] is not None and (
                    state["previous"] not in versions or state["previous"] == state["active"]))
                or raw != encoded(state)):
            raise ValueError
    except (ValueError, TypeError):
        bad("安装记录不完整或无法核对；没有修改程序或用户资料。")
    if digest(file_bytes(root, ENTRY, mode=0o700)) != state["manager"]:
        bad("安装入口内容已变；没有覆盖外来文件。")
    if set(os.listdir(root)) != {ENTRY, LOCK, STATE, *("v-" + key for key in versions)}:
        bad("程序目录中有未登记的内容或缺少文件；没有删除或覆盖任何内容。")
    return state


def replace_state(root, state):
    temporary = ".state-" + token_hex(12)
    new_file(root, temporary, encoded(state))
    try:
        os.replace(temporary, STATE, src_dir_fd=root, dst_dir_fd=root)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=root)
        except FileNotFoundError:
            pass  # Replacement may already have committed when interrupted.
        raise
    # Resolved state is already visible. Files were flushed before publication.
    # Some supported filesystems reject directory fsync; no power-fail claim.
    try:
        os.fsync(root)
    except OSError:
        pass


@contextmanager
def locked(root, *, shared=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(LOCK, flags, dir_fd=root)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != len(MARKER)
                or os.read(fd, len(MARKER) + 1) != MARKER):
            bad("安装锁不是预期文件；未接管。")
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            bad("安装入口正在使用或维护。请正常关闭该助手后再试；不会关闭任何进程。")
        if not same_inode(root, LOCK, fd):
            bad("安装锁在操作期间发生变化；没有继续。")
        yield fd
    finally:
        os.close(fd)


def payload(source, *, core_only=False):
    with directory(source) as root:
        contents, total = {}, 0
        for name in (CORE_FILES if core_only else FILES):
            contents[name] = file_bytes(root, name)
            total += len(contents[name])
            if total > MAX_PAYLOAD:
                bad("源码候选超出程序容量限制；没有安装。")
        with sub_source(root) as scriptdir:
            manager = file_bytes(scriptdir, "install.py")
    manifest = encoded({name: digest(value) for name, value in contents.items()})
    return digest(manifest), manager, contents, manifest


def distribution_id(manager_digest, payload_digest):
    return digest(encoded({"schema": 1, "manager": manager_digest, "payload": payload_digest}))


def source_id(package):
    # Bind the installer as well as the exact payload that will be written.
    # Updates deliberately retain the original fixed entry already on disk.
    version, manager, _, _ = package
    return distribution_id(digest(manager), version)


def describe_status(root, state, expected):
    # state_doc has checked the fixed manager's real bytes; valid_release now
    # checks the active payload's actual tree before reporting an identity.
    valid_release(root, state["active"])
    installed = distribution_id(state["manager"], state["active"])
    previous = state["previous"]
    print(f"程序版号：{state['active']}\n安装身份（固定入口及当前运行文件）：{installed}")
    if previous is None:
        print("可回退代码版号：无")
    else:
        try:
            valid_release(root, previous)
        except (OSError, InstallError):
            # The current program can still be usable, but a damaged earlier
            # payload is not a usable rollback. Never delete or repair it here.
            print(f"可回退代码版号：无\n登记的上一版：{previous}（校验未通过；不能回退）")
        else:
            print(f"可回退代码版号：{previous}")
    if expected is not None:
        if installed != expected:
            bad("当前安装身份与指定源码摘要不同；固定入口可能仍为旧版，或运行文件版号不同。未切换程序或修改资料。")
        print("当前固定入口及运行文件与指定源码摘要一致。")


@contextmanager
def sub_source(root):
    child = os.open("unix", DIR_FLAGS, dir_fd=root)
    try:
        yield child
    finally:
        os.close(child)


def valid_release(root, version):
    with subdir(root, "v-" + version) as release:
        manifest = file_bytes(release, MANIFEST, mode=0o600)
        try:
            names = json.loads(manifest)
            if (digest(manifest) != version or not isinstance(names, dict) or not len(REQUIRED) <= len(names) <= MAX_RELEASE_FILES
                    or not REQUIRED <= names.keys() or raw_names_invalid(names) or manifest != encoded(names)):
                raise ValueError
        except (TypeError, ValueError):
            bad("程序版本的清单无法核对；可以尝试回退到核对通过的上一版。")
        if set(os.listdir(release)) != set(names) | {MANIFEST}:
            bad("程序版本里有未登记的内容或缺少文件；没有删除或覆盖。")
        for name, expected in names.items():
            if digest(file_bytes(release, name, mode=0o600)) != expected:
                bad(f"程序内容 {name} 校验失败；可以尝试回退到核对通过的上一版。")
        return tuple(names)


def raw_names_invalid(doc):
    return any(not NAME.fullmatch(name) or not is_digest(value) for name, value in doc.items())


def materialize(root, version, contents, manifest):
    dirname = "v-" + version
    os.mkdir(dirname, 0o700, dir_fd=root)
    placed = []
    try:
        with subdir(root, dirname) as release:
            try:
                for name, value in (*contents.items(), (MANIFEST, manifest)):
                    new_file(release, name, value)
                    placed.append(name)
            except BaseException:
                for name in reversed(placed):
                    os.unlink(name, dir_fd=release)
                raise
        return tuple(placed)
    except BaseException:
        os.rmdir(dirname, dir_fd=root)
        raise


def unmaterialize(root, version, files):
    dirname = "v-" + version
    with subdir(root, dirname) as release:
        for name in files:
            os.unlink(name, dir_fd=release)
    os.rmdir(dirname, dir_fd=root)


def discard_unpublished_install(home, root, lease, version, manager):
    # Called only under the original exclusive lease. Never discard after
    # publication (or after unexpected changes by a different process).
    dirname = "v-" + version
    names = set(os.listdir(root))
    if (not same_inode(home, PROGRAM, root) or not same_inode(root, LOCK, lease)
            or not names <= {LOCK, ENTRY, dirname}):
        return
    if ENTRY in names and file_bytes(root, ENTRY, mode=0o700) != manager:
        return
    if dirname in names:
        files = valid_release(root, version)
        unmaterialize(root, version, (*files, MANIFEST))
    if ENTRY in names:
        os.unlink(ENTRY, dir_fd=root)
    if same_inode(root, LOCK, lease):
        os.unlink(LOCK, dir_fd=root)
    if same_inode(home, PROGRAM, root):
        os.rmdir(PROGRAM, dir_fd=home)


def first_install(home_fd, package):
    version, manager, contents, manifest = package
    try:
        os.mkdir(PROGRAM, 0o700, dir_fd=home_fd)
    except FileExistsError:
        return False
    state = {"schema": 1, "manager": digest(manager), "active": version,
             "previous": None, "versions": [version]}
    with subdir(home_fd, PROGRAM) as root:
        lease = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=root)
        try:
            # A partially initialized lock has no accepted marker, so other
            # consumers cannot acquire a shared lease before we get EX.
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                flush_file(lease, MARKER)
                materialize(root, version, contents, manifest)
                new_file(root, ENTRY, manager, 0o700)
                valid_release(root, version)
                # The last write is the publication boundary. An interrupt
                # after it must not delete this complete installation.
                new_file(root, STATE, encoded(state))
            except BaseException:
                try:
                    discard_unpublished_install(home_fd, root, lease, version, manager)
                except (OSError, InstallError):
                    # Ambiguous ownership/content: retain it for inspection.
                    pass
                raise
        finally:
            os.close(lease)
    return True

def update(root, state, package, *, only_if_same=False):
    version, _, contents, manifest = package
    valid_release(root, state["active"])
    if version == state["active"]:
        return False
    if only_if_same:
        bad("已有其他版本；请从核对过的新源码明确执行 update。")
    # Updates deliberately keep the original installed entry. An earlier
    # entry accepted at most 96 files and could not launch a larger release.
    # Verify its bytes and declared format limit before materializing anything.
    manager = file_bytes(root, ENTRY, mode=0o700)
    if digest(manager) != state["manager"]:
        bad("安装入口内容已变；未更新。")
    limits = re.findall(rb"^MAX_RELEASE_FILES = ([0-9]{1,3})$", manager, re.M)
    limit = min(int(limits[0]), MAX_RELEASE_FILES) if len(limits) == 1 else 96
    if len(contents) > limit:
        bad("现有程序入口不支持新版清单容量。请核对资料备份并正常卸载旧程序后重新安装；未改动程序或数据。")
    previous = state["active"]
    known = version in state["versions"]
    if known:
        valid_release(root, version)
    elif len(state["versions"]) == MAX_RELEASES:
        bad("已保留 32 个程序版本。请核对备份并正常卸载程序后重新安装；资料不受影响。")
    created = materialize(root, version, contents, manifest) if not known else None
    try:
        valid_release(root, version)
        next_state = {**state, "active": version, "previous": previous,
                      "versions": state["versions"] + ([] if known else [version])}
        replace_state(root, next_state)
    except BaseException:
        # A signal can reach Python just after rename has committed. Never
        # delete a new payload unless the exact pre-update state is still live.
        if created is not None:
            try:
                still_old = file_bytes(root, STATE, mode=0o600) == encoded(state)
            except (OSError, InstallError):
                still_old = False
            if still_old:
                unmaterialize(root, version, created)
        raise
    return True


def uninstall(home_fd, root, state):
    # Verify the complete tree before the first unlink. Do not recurse through
    # arbitrary folders or remove a plausible-looking but unproven file.
    copies = {key: valid_release(root, key) for key in state["versions"]}
    for key, files in copies.items():
        unmaterialize(root, key, (*files, MANIFEST))
    for controlled in (ENTRY, STATE, LOCK):
        os.unlink(controlled, dir_fd=root)
    os.rmdir(PROGRAM, dir_fd=home_fd)


def launch(home, root, state, lease, args):
    db = Path(args.db)
    installation = home / PROGRAM
    if (not db.is_absolute() or db.is_relative_to(installation)
            or db.resolve(strict=False).is_relative_to(installation)):
        bad("请使用程序目录之外的现有或待建 SQLite 文件的绝对路径。")
    valid_release(root, state["active"])
    program = installation / ("v-" + state["active"]) / "unix_launcher.py"
    with directory(home, owner=True) as reopened:
        if not same_inode(reopened, PROGRAM, root):
            bad("程序安装路径在准备启动期间发生变化；没有运行。")
        # Same isolated startup contract as the selected-chat recovery tool.
        # Python ignores ambient paths, user and system site startup hooks;
        # only the exact validated release is explicitly inserted. Continue to
        # use the owner's selected interpreter (do not change their venv).
        bootstrap = ("import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
                     "runpy.run_module('unix_launcher',run_name='__main__',alter_sys=True)")
        argv = [sys.executable, "-IBS", "-c", bootstrap, str(program.parent),
                "--db", str(db), "--port", str(args.port)]
        if args.chat_model:
            # Selection only. The installed launcher validates before startup;
            # only the live native owner's decision can enable the new turn.
            argv.extend(("--chat-model=" + args.chat_model[0], "--chat-model-port=" + args.chat_model_port[0]))
        os.set_inheritable(lease, True)  # Own exactly the foreground child until ordinary exit.
        os.execv(sys.executable, argv)


def launch_recovery(home, root, state, lease, args):
    # Only an explicit subcommand can reach this entry. No backup discovery,
    # workspace initialization, path resolution or service startup here.
    installation = home / PROGRAM
    backup, dest = Path(args.backup[0]), Path(args.new_workspace[0])
    for path in (backup, dest):
        if (path.anchor != "/" or path == Path("/") or ".." in path.parts
                or path.is_relative_to(installation)):
            bad("请明确指定程序目录之外的物理绝对路径。")
    files = valid_release(root, state["active"])
    if any(module + ".py" not in files for module in RECOVERY_MODULES):
        bad("当前安装版本没有完整的聊天恢复工具；请先从核对过的源码更新。")
    program = installation / ("v-" + state["active"])
    with directory(home, owner=True) as reopened, subdir(root, program.name) as payload_fd:
        if not same_inode(reopened, PROGRAM, root) or not same_inode(root, program.name, payload_fd):
            bad("程序安装路径在准备恢复期间发生变化；没有运行。")
        # -I ignores CWD, user site and PYTHON*; -S also skips system site
        # startup hooks. Only explicitly insert this validated release path.
        bootstrap = ("import sys,runpy;sys.path.insert(0,sys.argv.pop(1));"
                     "runpy.run_module('linux_recover_chat',run_name='__main__',alter_sys=True)")
        argv = [sys.executable, "-IBS", "-c", bootstrap, str(program),
                "--backup", str(backup), "--new-workspace", str(dest)]
        os.set_inheritable(lease, True)
        os.execv(sys.executable, argv)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "update"):
        action = command.add_parser(name, allow_abbrev=False)
        action.add_argument("--expect-source-sha256", action="append", help="可信构建记录中的源码摘要（64 位小写十六进制）")
    for name in ("source-id", "rollback", "remove"):
        command.add_parser(name)
    status = command.add_parser("status", allow_abbrev=False)
    status.add_argument("--expect-source-sha256", action="append",
                        help="只读核对当前实际安装与可信源码摘要是否一致")
    if sys.platform == "linux":
        recovery = command.add_parser("recover-chat", allow_abbrev=False,
                                      help="仅取回所选会话到新私有目录，不启动服务")
        recovery.add_argument("--backup", required=True, action="append")
        recovery.add_argument("--new-workspace", required=True, action="append")
    run = command.add_parser("run", allow_abbrev=False)
    run.add_argument("--db", action="append", required=True)
    run.add_argument("--port", action="append", type=int, help="本机端口，默认 8765")
    run.add_argument("--chat-model", action="append", help="仅本次桌面新消息的本机模型名，仍需窗口确认")
    run.add_argument("--chat-model-port", action="append", help="本机模型数字端口，不接受网址")
    args = parser.parse_args(argv)
    # A wrapper and its caller can both specify a target. Never silently
    # replace the user's workspace, listener port, or trusted source digest
    # with the final occurrence; reject before reading any installation.
    if args.command == "run":
        if len(args.db) != 1 or (args.port is not None and len(args.port) != 1):
            run.error("--db 与 --port 各自只能指定一次")
        args.db = args.db[0]
        args.port = 8765 if args.port is None else args.port[0]
    if args.command in ("install", "update", "status") and args.expect_source_sha256 is not None:
        if len(args.expect_source_sha256) != 1:
            parser.error("--expect-source-sha256 只能指定一次")
        args.expect_source_sha256 = args.expect_source_sha256[0]
        if args.command == "status" and not is_digest(args.expect_source_sha256):
            status.error("--expect-source-sha256 须为 64 位小写十六进制摘要")
    if args.command == "recover-chat" and (len(args.backup) != 1 or len(args.new_workspace) != 1):
        recovery.error("来源和新目标各自只能指定一次")
    if args.command == "run" and (args.chat_model or args.chat_model_port):
        if not args.chat_model or not args.chat_model_port:
            run.error("--chat-model 与 --chat-model-port 必须一起指定")
        if len(args.chat_model) != 1 or len(args.chat_model_port) != 1:
            run.error("--chat-model 与 --chat-model-port 各自只能指定一次")
    if sys.platform not in ("darwin", "linux") or sys.version_info < (3, 11):
        parser.exit(2, "需要 macOS 或 Linux，以及 Python 3.11+。\n")

    try:
        os.umask(0o077)
        home_env = os.environ.get("HOME", "")
        home = Path(home_env)
        source = Path(__file__).absolute().parent.parent
        if args.command == "source-id":
            print(source_id(payload(source)))
            return 0
        if args.command in ("install", "update"):
            package = payload(source)
            expected = args.expect_source_sha256
            if expected is not None and (not is_digest(expected) or expected != source_id(package)):
                bad("源码摘要与指定值不符；没有安装或切换程序。")
        with directory(home, owner=True) as home_fd:
            if args.command == "install" and first_install(home_fd, package):
                print('已安装离线程序。启动时使用 "$HOME/.dottttt-program/dottttt" run --db /资料的绝对路径。')
                return 0
            with subdir(home_fd, PROGRAM) as root:
                with locked(root, shared=args.command in ("status", "run", "recover-chat")) as lease:
                    state = state_doc(root)
                    if args.command in ("install", "update"):
                        changed = update(root, state, package, only_if_same=args.command == "install")
                        print("已切换程序版本；未修改资料。" if changed else "相同程序版本已安装；未修改资料。")
                        if digest(package[1]) != state["manager"]:
                            print("固定入口仍为原版，与本次源码入口不同；没有替换。"
                                  "请从已核对的本次源码执行 status 核对实际安装身份。")
                    elif args.command == "status":
                        describe_status(root, state, args.expect_source_sha256)
                    elif args.command == "rollback":
                        previous = state["previous"]
                        if previous is None:
                            bad("尚无上一个程序版本。")
                        valid_release(root, previous)
                        replace_state(root, {**state, "active": previous, "previous": state["active"]})
                        print("已回退代码，未恢复或修改资料。请用上一版资料备份的副本核对。")
                    elif args.command == "remove":
                        uninstall(home_fd, root, state)
                        print("只移除了已核对的程序文件。SQLite 与资料未修改。")
                    elif args.command == "recover-chat":
                        launch_recovery(home, root, state, lease, args)
                    elif args.command == "run":
                        launch(home, root, state, lease, args)
    except KeyboardInterrupt:
        print("已请求取消；请用 status 核对现用程序版号。安装器不会修改资料。", file=sys.stderr)
        return 130
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print("找不到核对所需的源码或安装文件；请检查目录。不会接管其他目录。", file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("无法安全操作程序目录；请核对权限、符号链接、目录内容和磁盘状态。不会接管其他进程。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
