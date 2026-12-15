"""Build a private, reviewable Linux x86-64 package input, not an install.

Input is a verified PyInstaller one-directory runtime in a trusted ephemeral
build. Output contains only opt/dottttt and the two exact desktop assets.
Nothing here runs a bundled file, changes a system directory, or selects or
reads the user's application workspace.
"""
import argparse
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys


RUNTIME = "opt/dottttt"
ASSETS = {
    "usr/share/applications/dottttt.desktop": "dottttt.desktop",
    "usr/share/icons/hicolor/scalable/apps/dottttt.svg": "dottttt.svg",
}
MAX_FILE = 64 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_MEMBERS = 4096
MAX_DEPTH = 20
MAX_ASSET = 128 * 1024
_MAX_LINK_HOPS = 32
_NAME = re.compile(r"[A-Za-z0-9_+@~-][A-Za-z0-9_.+@~-]{0,127}\Z", re.ASCII)
_STATE = re.compile(r"\.(?:sqlite[0-9]*|db)(?:$|[-.])|\.service-lock(?:$|[-.])", re.I | re.ASCII)
_SHARED_OBJECT = re.compile(r"\.so(?:\.[0-9]+)*\Z", re.ASCII)
_SYSTEM_DESTINATIONS = frozenset(("bin", "boot", "dev", "etc", "lib", "lib64", "opt",
                                  "proc", "run", "sbin", "sys", "usr"))
_ELF = struct.Struct("<16sHHIQQQIHHHHHH")
_PROGRAM = struct.Struct("<IIQQQQQQ")


class StageError(ValueError):
    """The input or stage does not meet the fixed offline package contract."""


@dataclass(frozen=True, slots=True)
class Member:
    path: str
    kind: str
    mode: int
    size: int = 0
    sha256: str | None = None
    target: str | None = None


def _directory(path):
    path = Path(path)
    if path.anchor != "/" or ".." in path.parts or path == Path("/"):
        raise StageError("an absolute physical directory is required")
    # The explicit build root should not be replaceable through a linked or
    # writable ancestor. A root-owned sticky system temp directory is safe
    # when its selected child belongs to the build user (or root).
    try:
        current = Path("/")
        for name in ("", *path.parts[1:]):
            current /= name
            info = current.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                    or info.st_mode & 0o022 and not (
                        info.st_uid == 0 and info.st_mode & stat.S_ISVTX
                        and current in (Path("/tmp"), Path("/var/tmp")))):
                raise StageError("a trusted physical build directory is required")
    except OSError:
        raise StageError("a trusted physical build directory is required") from None
    return path


def _dir_flags():
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _fd_for(root_fd, relative, *, directory=False):
    fd = os.dup(root_fd)
    try:
        names = relative.split("/")
        for i, name in enumerate(names):
            child = os.open(name, _dir_flags() if directory or i < len(names) - 1
                            else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _sig(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _elf(fd, size, *, executable, shared):
    """Read ELF headers only; never use ldd or execute the supplied runtime."""
    header = os.pread(fd, _ELF.size, 0)
    if not (executable or shared) and not header.startswith(b"\x7fELF"):
        return
    if len(header) != _ELF.size:
        raise StageError("truncated ELF header")
    ident, kind, machine, version, entry, offset, _, _, ehsize, phsize, nph, _, _, _ = _ELF.unpack(header)
    if (ident[:7] != b"\x7fELF\x02\x01\x01" or ident[7] not in (0, 3) or machine != 62
            or kind not in (2, 3) or (shared and kind != 3) or version != 1 or ehsize != _ELF.size
            or phsize != _PROGRAM.size or not 1 <= nph <= 128 or offset < _ELF.size
            or offset + phsize * nph > size):
        raise StageError("runtime binary is not a bounded Linux x86-64 ELF")
    programs = os.pread(fd, phsize * nph, offset)
    if len(programs) != phsize * nph:
        raise StageError("truncated ELF program headers")
    mapped, entry_found = False, False
    for p_type, flags, start, virt, _, count, memory, _ in _PROGRAM.iter_unpack(programs):
        if p_type == 1:  # PT_LOAD
            mapped = True
            if start > size or count > size - start or memory < count:
                raise StageError("ELF segment is outside the runtime file")
            if flags & 1 and 0 < entry and virt <= entry < virt + memory:
                entry_found = True
    if not mapped or executable and not entry_found:
        raise StageError("invalid runtime ELF entry or load map")


def _read_regular(fd, path, *, executable=False, limit=None, out=None):
    limit = MAX_FILE if limit is None else limit
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or info.st_mode & 0o7022 or not 0 <= info.st_size <= limit):
        raise StageError("unexpected file ownership, mode, size or link count")
    _elf(fd, info.st_size, executable=executable, shared=_SHARED_OBJECT.search(path) is not None)
    digest, size = sha256(), 0
    while True:
        block = os.read(fd, 128 * 1024)
        if not block:
            break
        size += len(block)
        if size > info.st_size:
            raise StageError("runtime file grew while reading")
        digest.update(block)
        if out is not None:
            out.write(block)
    if size != info.st_size or _sig(info) != _sig(os.fstat(fd)):
        raise StageError("runtime file changed while reading")
    mode = 0o755 if info.st_mode & 0o111 else 0o644
    if executable and mode != 0o755:
        raise StageError("Dottttt must be executable")
    return Member(path, "file", mode, size, digest.hexdigest())


def _walk(root_fd, *, normalized=False, entry_path="Dottttt"):
    members = []
    count, total = 0, 0

    def scan(fd, prefix, depth):
        nonlocal count, total
        if depth > MAX_DEPTH:
            raise StageError("runtime directory nesting exceeds the bound")
        initial = os.fstat(fd)
        if initial.st_uid != os.geteuid() or initial.st_mode & 0o7022:
            raise StageError("unexpected runtime directory ownership or mode")
        with os.scandir(fd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_MEMBERS:
                    raise StageError("too many runtime paths")
                name = entry.name
                if _NAME.fullmatch(name) is None or _STATE.search(name) is not None:
                    raise StageError("runtime contains an unsafe path or workspace data")
                if depth == 0 and entry_path == "Dottttt" and name not in ("Dottttt", "_internal"):
                    raise StageError("unexpected onedir root member")
                path = prefix + name
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if info.st_uid != os.geteuid():
                    raise StageError("runtime paths must belong to the build user")
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(name, dir_fd=fd)
                    members.append(Member(path, "symlink", 0o777, target=target))
                elif stat.S_ISDIR(info.st_mode):
                    members.append(Member(path, "dir", 0o755))
                    with _fd_for(fd, name, directory=True) as child:
                        if _sig(info) != _sig(os.fstat(child)):
                            raise StageError("runtime directory changed")
                        scan(child, path + "/", depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > MAX_TOTAL:
                        raise StageError("runtime bytes exceed the bound")
                    with _fd_for(fd, name) as child:
                        if _sig(info) != _sig(os.fstat(child)):
                            raise StageError("runtime file changed")
                        members.append(_read_regular(child, path, executable=path == entry_path))
                else:
                    raise StageError("runtime contains a special file")
                mode = 0o755 if stat.S_ISDIR(info.st_mode) else members[-1].mode
                if normalized and stat.S_IMODE(info.st_mode) != mode:
                    raise StageError("staged member mode does not match")
                if _sig(info) != _sig(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                    raise StageError("runtime member changed")
        if _sig(initial) != _sig(os.fstat(fd)):
            raise StageError("runtime directory changed")

    scan(root_fd, "", 0)
    return tuple(sorted(members, key=lambda member: member.path))


def _link_tokens(target):
    if not isinstance(target, str) or not target or len(target) > 512:
        raise StageError("bad relative symlink")
    tokens = target.split("/")
    if any(t not in (".", "..") and _NAME.fullmatch(t) is None for t in tokens):
        raise StageError("bad relative symlink")
    return tokens


def _resolve_link(member, tree):
    resolved = member.path.split("/")[:-1]
    pending = deque(_link_tokens(member.target))
    hops = 1
    while pending:
        token = pending.popleft()
        if token == ".":
            continue
        if token == "..":
            if not resolved:
                raise StageError("relative symlink escapes the private runtime")
            resolved.pop()
            continue
        found = tree.get("/".join((*resolved, token)))
        if found is None or pending and found.kind == "file":
            raise StageError("dangling or inconsistent runtime symlink")
        if found.kind == "symlink":
            hops += 1
            if hops > _MAX_LINK_HOPS:
                raise StageError("cyclic or excessive runtime symlink chain")
            pending.extendleft(reversed(_link_tokens(found.target)))
        else:
            resolved.append(token)
    if not resolved:
        raise StageError("runtime symlink points to the root directory")
    return tree["/".join(resolved)]


def _check_bundle(members):
    tree = {m.path: m for m in members}
    exe, internal = tree.get("Dottttt"), tree.get("_internal")
    if (exe is None or exe.kind != "file" or exe.mode != 0o755
            or internal is None or internal.kind != "dir"
            or any(not (m.path in ("Dottttt", "_internal") or m.path.startswith("_internal/")) for m in members)
            or not any(m.kind == "file" and m.path.startswith("_internal/") for m in members)):
        raise StageError("expected one Linux Dottttt onedir bundle")
    # Directory symlinks are allowed only when the physical directory edges
    # and their resolved edges form an acyclic graph. Never traverse a link
    # while enumerating or reading runtime files.
    graph = {"": []}
    for m in members:
        if m.kind == "dir":
            graph.setdefault(m.path, [])
            graph.setdefault(m.path.rpartition("/")[0], []).append(m.path)
        elif m.kind == "symlink":
            target = _resolve_link(m, tree)
            if target.kind == "dir":
                graph.setdefault(m.path.rpartition("/")[0], []).append(target.path)
    visited, active = set(), set()
    stack = [("", False)]
    while stack:
        path, leave = stack.pop()
        if leave:
            active.remove(path)
            visited.add(path)
        elif path in active:
            raise StageError("cyclic runtime directory symlink")
        elif path not in visited:
            active.add(path)
            stack.append((path, True))
            stack.extend((child, False) for child in graph[path])


def _required_dirs():
    paths = (RUNTIME, *ASSETS)
    dirs = {"opt", RUNTIME}
    for path in paths:
        parent = path.rpartition("/")[0]
        while parent:
            dirs.add(parent)
            parent = parent.rpartition("/")[0]
    return dirs


def _asset(path):
    name = ASSETS[path]
    source = Path(__file__).resolve().with_name(name)
    if source.is_symlink():
        raise StageError("desktop asset is not a trusted file")
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        item = _read_regular(fd, path, limit=MAX_ASSET)
        if item.mode != 0o644 or not item.size:
            raise StageError("invalid desktop asset")
        return item, os.pread(fd, item.size, 0)
    finally:
        os.close(fd)


def inspect_stage(root):
    """Return normalized relative entries and file digests; do not mutate root."""
    path = _directory(root)
    root_fd = os.open(path, _dir_flags())
    try:
        members = _walk(root_fd, normalized=True, entry_path=f"{RUNTIME}/Dottttt")
    finally:
        os.close(root_fd)
    check, actual_dirs, actual_assets = [], set(), set()
    for m in members:
        if m.path.startswith(RUNTIME + "/"):
            check.append(replace(m, path=m.path.removeprefix(RUNTIME + "/")))
        elif m.path in _required_dirs() and m.kind == "dir":
            actual_dirs.add(m.path)
        elif m.path in ASSETS and m == _asset(m.path)[0]:
            actual_assets.add(m.path)
        else:
            raise StageError("unexpected staged desktop entry")
    if actual_dirs != _required_dirs() or actual_assets != ASSETS.keys():
        raise StageError("staged desktop assets or directories missing")
    _check_bundle(check)
    return members


def _mkdir(path):
    path.mkdir(mode=0o755)
    fd = os.open(path, _dir_flags())
    try:
        os.fchmod(fd, 0o755)
    finally:
        os.close(fd)


@contextmanager
def _output(path, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        yield out
        os.fchmod(out.fileno(), mode)


def stage_desktop(bundle, destination):
    """Copy the already-verified private runtime into a new owned stage root."""
    if sys.platform != "linux":
        raise StageError("Linux staging requires a Linux build host")
    source, dest = _directory(bundle), Path(destination)
    if (dest.anchor != "/" or ".." in dest.parts or len(dest.parts) < 3
            or dest.parts[1] in _SYSTEM_DESTINATIONS
            or (dest.parts[1] == "var" and dest.parts[:3] != ("/", "var", "tmp"))
            or dest.is_relative_to(source)
            or source.is_relative_to(dest)):
        raise StageError("choose an independent absolute staging root in the build workspace")
    if source.name != "Dottttt":
        raise StageError("the bundle directory must be named Dottttt")
    parent = _directory(dest.parent)
    parent_info = parent.lstat()
    if parent_info.st_uid != os.geteuid() or parent_info.st_mode & 0o022:
        raise StageError("staging parent must belong to the build user and be non-writable by others")
    if os.path.lexists(dest):
        raise StageError("staging root must be new")
    fd = os.open(source, _dir_flags())
    try:
        members = _walk(fd)
        _check_bundle(members)
        assets = {path: _asset(path) for path in ASSETS}
        dest.mkdir(mode=0o700)
        identity = dest.lstat()
        try:
            for name in sorted(_required_dirs()):
                _mkdir(dest / name)
            for item in members:
                output = dest / RUNTIME / item.path
                if item.kind == "dir":
                    _mkdir(output)
                elif item.kind == "symlink":
                    os.symlink(item.target, output)
                else:
                    with _fd_for(fd, item.path) as child, _output(output, item.mode) as out:
                        if _read_regular(child, item.path, executable=item.path == "Dottttt", out=out) != item:
                            raise StageError("runtime payload changed after validation")
            for path, (item, data) in assets.items():
                with _output(dest / path, item.mode) as out:
                    if len(data) != item.size or sha256(data).hexdigest() != item.sha256:
                        raise StageError("desktop asset changed after validation")
                    out.write(data)
            if _walk(fd) != members:
                raise StageError("source bundle changed during staging")
            final = inspect_stage(dest)
            expected = (tuple(Member(name, "dir", 0o755) for name in _required_dirs())
                        + tuple(replace(m, path=f"{RUNTIME}/{m.path}") for m in members)
                        + tuple(item for item, _ in assets.values()))
            if final != tuple(sorted(expected, key=lambda m: m.path)):
                raise StageError("staged desktop differs from the verified input")
            return final
        except BaseException:
            # Never clean a path we did not create or whose identity changed.
            try:
                now = dest.lstat()
                if stat.S_ISDIR(now.st_mode) and (now.st_dev, now.st_ino) == (identity.st_dev, identity.st_ino):
                    shutil.rmtree(dest)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("stage", type=Path)
    args = parser.parse_args(argv)
    try:
        entries = stage_desktop(args.bundle, args.stage)
    except StageError as exc:
        print(f"staging refused: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("staging failed: check the physical build path and available disk space", file=sys.stderr)
        return 1
    print(f"staged validated Linux x86-64 desktop: {len(entries)} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
