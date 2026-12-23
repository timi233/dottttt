"""Portable, inert chat-history text. No application store, network or restore API.

Archives are plaintext. Format fields do not carry identifiers, file paths,
timestamps, tasks or authority; message text itself is exported verbatim.
Only the Linux private-file implementation is enabled. Other platforms may
use the codec, but are not presumed to provide Linux ownership or ACL semantics.
"""
from contextlib import ExitStack, contextmanager
import errno
import json
import os
import stat
import sys
import unicodedata

MAX_FILE_BYTES = 1024 * 1024
MAX_MESSAGES = 500
MAX_TITLE_CHARS = 160
MAX_TEXT_CHARS = 16000
FORMAT = "dottttt-chat-history"
FILE_IO_SUPPORTED = (sys.platform == "linux" and
                     all(hasattr(os, x) for x in ("O_TMPFILE", "O_PATH", "O_NOFOLLOW", "O_DIRECTORY",
                                                  "O_CLOEXEC", "O_NONBLOCK", "geteuid")))


class ArchiveLocationRefused(ValueError):
    """Private local filesystem requirements failed; do not present any content."""


class ArchivePublicationUnconfirmed(OSError):
    """An exclusive link succeeded, but its final location/durability was not proved."""


def _invalid():
    raise ValueError("不是受支持的会话文字归档，或内容超出限制。")


def _text(value, limit, *, multiline):
    if type(value) is not str or not 1 <= len(value) <= limit or not value.strip():
        _invalid()
    visible = False
    for i, ch in enumerate(value):
        if multiline and (ch in "\n\t" or (ch == "\r" and value[i+1:i+2] == "\n")):
            continue
        # ZWJ and ZWNJ permit normal emoji/script shaping. Direction overrides,
        # other format controls, C0/C1, unpaired surrogates and line controls do not.
        category = unicodedata.category(ch)
        if ch not in ("\u200c", "\u200d") and category in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            _invalid()
        if not ch.isspace() and category not in ("Cf", "Mn", "Me"):
            visible = True
    if not visible:
        _invalid()
    return value


def _row(role, text):
    if type(role) is not str or role not in ("user", "assistant"):
        _invalid()
    return role, _text(text, MAX_TEXT_CHARS, multiline=True)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def encode_history(title, messages):
    """Encode exact strings and original order; never clip or serialize arbitrary records."""
    _text(title, MAX_TITLE_CHARS, multiline=False)
    if type(messages) not in (list, tuple) or len(messages) > MAX_MESSAGES:
        _invalid()
    out = bytearray(b'{"format":' + _json(FORMAT) + b',"version":1,"title":' + _json(title) + b',"messages":[')
    for i, record in enumerate(messages):
        if type(record) not in (list, tuple) or len(record) != 2:
            _invalid()
        role, text = _row(*record)
        part = _json({"role": role, "text": text})
        if len(out) + bool(i) + len(part) + 3 > MAX_FILE_BYTES:
            _invalid()
        if i:
            out.append(44)
        out.extend(part)
    out.extend(b"]}\n")
    return bytes(out)


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            _invalid()
        obj[k] = v
    return obj


def _version(token):
    if token != "1":
        _invalid()
    return 1


def _bounded_structure(data):
    # Cap nesting/collection count *before* constructing arbitrary JSON trees.
    level = separators = 0
    quoted = escaped = False
    for b in data:
        if quoted:
            if escaped:
                escaped = False
            elif b == 92:
                escaped = True
            elif b == 34:
                quoted = False
        elif b == 34:
            quoted = True
        elif b in (123, 91):
            level += 1
            if level > 3:
                _invalid()
        elif b in (125, 93):
            level -= 1
            if level < 0:
                _invalid()
        elif b == 44:
            separators += 1
            if separators > 2 * MAX_MESSAGES + 3:
                _invalid()
    if quoted or level:
        _invalid()


def decode_history(data):
    if type(data) is not bytes or not 1 <= len(data) <= MAX_FILE_BYTES:
        _invalid()
    _bounded_structure(data)
    try:
        root = json.loads(data.decode("utf-8", "strict"), object_pairs_hook=_unique,
                          parse_int=_version, parse_float=lambda _: _invalid(), parse_constant=lambda _: _invalid())
        if (type(root) is not dict or set(root) != {"format", "version", "title", "messages"}
                or root["format"] != FORMAT or type(root["version"]) is not int or root["version"] != 1):
            _invalid()
        title = _text(root["title"], MAX_TITLE_CHARS, multiline=False)
        rows = root["messages"]
        if type(rows) is not list or len(rows) > MAX_MESSAGES:
            _invalid()
        result = []
        for item in rows:
            if type(item) is not dict or set(item) != {"role", "text"}:
                _invalid()
            result.append(_row(item["role"], item["text"]))
        return title, tuple(result)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("不是受支持的会话文字归档，或内容超出限制。") from None


def _guarded_dir(info, *, final):
    uid = os.geteuid()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino or info.st_uid not in (0, uid):
        return False
    if final:
        return info.st_uid == uid and not info.st_mode & 0o022
    return not info.st_mode & 0o022 or (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX))


def _fs(fd):
    # Reuse the existing exact fd mount-ID -> local Linux filesystem allowlist.
    from file_watch import _mount, _mount_type, _LOCAL_FS, WatchUnavailable
    try:
        if _mount_type(fd) not in _LOCAL_FS:
            raise ArchiveLocationRefused("请选择受支持的本机文件系统。")
        return _mount(fd)
    except (WatchUnavailable, OSError):
        raise ArchiveLocationRefused("无法核对本机文件系统。") from None


@contextmanager
def _destination(path):
    if not FILE_IO_SUPPORTED:
        raise ValueError("当前系统尚未开放归档文件读写。")
    raw = os.fspath(path)
    if (type(raw) is not str or not raw.startswith("/") or len(raw) > 4096
            or any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp") for ch in raw)):
        raise ValueError("请选择本机普通文件的完整路径。")
    parts = raw[1:].split("/")
    if not 2 <= len(parts) <= 64 or any(p in ("", ".", "..") or len(os.fsencode(p)) > 255 for p in parts):
        raise ValueError("请选择明确的本机目录与文件名。")
    # O_PATH avoids activating an untriggered Linux automount. Check each
    # mount before descending or opening a data-bearing directory descriptor.
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        fds = [os.open("/", flags)]
        stack.callback(os.close, fds[0])
        def check():
            for i, fd in enumerate(fds):
                info = os.fstat(fd)
                if (not _guarded_dir(info, final=i == len(parts) - 1)
                        or i and not os.path.samestat(info, os.stat(parts[i-1], dir_fd=fds[i-1],
                                                                    follow_symlinks=False))):
                    raise ArchiveLocationRefused("所选目录已变化，或不是本人可核对的本机目录。")
        check()
        mount = _fs(fds[0])
        for part in parts[:-1]:
            fd = os.open(part, flags, dir_fd=fds[-1])
            stack.callback(os.close, fd)
            fds.append(fd)
            check()
            mount = _fs(fd)
        parent = os.open(f"/proc/self/fd/{fds[-1]}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        stack.callback(os.close, parent)
        if not os.path.samestat(os.fstat(parent), os.fstat(fds[-1])) or _fs(parent) != mount:
            raise ValueError("归档目录已变化。")
        yield parent, parts[-1], check, mount


def _file(info, *, links):
    return (stat.S_ISREG(info.st_mode) and info.st_ino and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) in (0o400, 0o600) and info.st_nlink == links)


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink, info.st_size,
            info.st_ctime_ns, info.st_mtime_ns)


def _not_in_use(info, *, except_fd=-1):
    # Opening and closing a second regular fd to this process's live SQLite
    # inode can release its POSIX record locks. Refuse active file identities
    # *before* opening the selected leaf for reading. Never inspect their content.
    with os.scandir("/proc/self/fd") as entries:
        for n, ent in enumerate(entries):
            if n >= 8192 or not ent.name.isascii() or not ent.name.isdecimal():
                raise ValueError("无法核对已打开的文件。")
            fd = int(ent.name)
            if fd == except_fd:
                continue
            try:
                held = os.fstat(fd)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    continue
                raise
            if os.path.samestat(held, info):
                raise ValueError("请选择未正在使用的归档文件。")


def _read_fd(fd, size):
    with os.fdopen(fd, "rb", closefd=False) as stream:
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError("归档读取期间已变化。")
    return data


def read_archive(path):
    with _destination(path) as (parent, name, check, mount), ExitStack() as stack:
        def leaf():
            return os.stat(name, dir_fd=parent, follow_symlinks=False)
        original = leaf()
        if not _file(original, links=1):
            raise ArchiveLocationRefused("请选择本人独享、未链接的普通存档文件。")
        if not 1 <= original.st_size <= MAX_FILE_BYTES:
            raise ValueError("请选择非空且不超过 1 MiB 的存档文件。")
        _not_in_use(original)
        # An O_PATH pin cannot open a FIFO/device for data, even if the entry
        # changed between lstat and open. Read from that same verified inode.
        pin = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        stack.callback(os.close, pin)
        if _stamp(os.fstat(pin)) != _stamp(original) or _fs(pin) != mount:
            raise ValueError("归档位置已变化。")
        _not_in_use(original, except_fd=pin)
        fd = os.open(f"/proc/self/fd/{pin}", os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        stack.callback(os.close, fd)
        if _stamp(os.fstat(fd)) != _stamp(original):
            raise ValueError("归档位置已变化。")
        value = decode_history(_read_fd(fd, original.st_size))
        check()
        if _stamp(os.fstat(fd)) != _stamp(original) or _stamp(leaf()) != _stamp(original):
            raise ValueError("归档读取期间已变化。")
        return value


def write_archive(path, data):
    # Even in-process callers cannot use this feature to publish another file
    # type or arbitrary hidden metadata as if it were an ordinary chat export.
    decode_history(data)
    with _destination(path) as (parent, name, check, mount):
        try:
            os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise FileExistsError("目标已存在，请换一个新文件名。")
        # No visible stage at all. Unsupported O_TMPFILE/hard-link filesystem:
        # fail closed, never use a permissive temp or an overwrite fallback.
        try:
            fd = os.open(".", os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600, dir_fd=parent)
        except OSError as exc:
            if exc.errno in (errno.EOPNOTSUPP, errno.EISDIR, errno.EROFS, errno.EACCES, errno.EPERM):
                raise ArchiveLocationRefused("本机目录不支持创建私有暂存文件。") from None
            raise
        try:
            held = os.fstat(fd)
            if not _file(held, links=0) or stat.S_IMODE(held.st_mode) != 0o600 or _fs(fd) != mount:
                raise ValueError("无法创建与目标同卷的私有暂存文件。")
            remaining = memoryview(data)
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError("归档文件未完整写入。")
                remaining = remaining[written:]
            os.fsync(fd)
            check()
            held = os.fstat(fd)
            if not _file(held, links=0) or held.st_size != len(data):
                raise ValueError("归档暂存未能核对。")
            # linkat from our exact still-open private inode; EEXIST leaves
            # even a newly appeared destination untouched. No name race for
            # a staging file. Once published, never delete or replace it.
            os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=parent, follow_symlinks=True)
            try:
                os.fsync(parent)
                check()
                leaf = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if (not _file(leaf, links=1) or leaf.st_size != len(data)
                        or not os.path.samestat(leaf, held)):
                    raise ValueError()
            except (OSError, ValueError):
                raise ArchivePublicationUnconfirmed("无法确认新归档的保存结果，请先核对目标文件。") from None
        finally:
            os.close(fd)
