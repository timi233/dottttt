"""Exact content/mode/link copy seal for a trusted disposable frozen build.

This is hosted build QA, not a signature, file chooser or ordinary archive
reader. No dependency execution, user profile lookup, notarization or signing.
Only an exclusively owned, already built local tree may be supplied. Native
macOS has no general atomic regular-only open; this is not an adversarial
same-UID mutation lock or a file acquisition capability.
"""
from collections import Counter, deque
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import stat
import sys


MAX_ENTRIES = 65_536
MAX_DEPTH = 64
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_BUNDLE_BYTES = 2 * 1024 * 1024 * 1024
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)


def require(value, reason):
    if not value:
        raise ValueError(reason)


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_nlink, info.st_mtime_ns, info.st_ctime_ns)


def unchanged(fd, expected):
    require(fingerprint(os.fstat(fd)) == fingerprint(expected), "bundle member identity changed")


def bundle_seal(bundle):
    """Canonical SHA-256 of every real relative member, type, mode and bytes.

    Every symlink target is included literally and resolved only inside the
    metadata inventory; never follow it. The external-hardlink check precedes
    any regular file read. The input must be a trusted, quiescent build tree,
    not a path obtained from user data, Finder, a request or an imported app.
    """
    require(os.name == "posix" and all(hasattr(os, flag) for flag in
            ("O_DIRECTORY","O_NOFOLLOW","O_CLOEXEC","O_NONBLOCK")), "native no-follow QA unavailable")
    nodes, children, link_text, regular = {}, {}, {}, Counter()
    root = os.open(bundle, DIR_FLAGS)
    try:
        root_info = os.fstat(root)
        require(stat.S_ISDIR(root_info.st_mode) and root_info.st_ino
                and not root_info.st_mode & (stat.S_ISUID | stat.S_ISGID), "bundle directory required")
        nodes[()] = root_info
        total = 0

        def list_names(fd):
            with os.scandir(fd) as entries:
                names = []
                for entry in entries:
                    require(len(names) < MAX_ENTRIES, "bundle inventory too large")
                    names.append(entry.name)
            return tuple(sorted(names))

        def inventory(fd, relative):
            nonlocal total
            require(len(relative) <= MAX_DEPTH, "bundle depth exceeds QA bound")
            unchanged(fd, nodes[relative])
            names = list_names(fd)
            children[relative] = names
            for name in names:
                require(len(nodes) < MAX_ENTRIES, "bundle inventory too large")
                path = relative + (name,)
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                require(info.st_ino and info.st_dev == root_info.st_dev
                        and not (info.st_mode & (stat.S_ISUID | stat.S_ISGID)),
                        "unexpected bundle member identity or privilege mode")
                nodes[path] = info
                mode = info.st_mode
                if stat.S_ISDIR(mode):
                    child = os.open(name, DIR_FLAGS, dir_fd=fd)
                    try:
                        inventory(child, path)
                    finally:
                        os.close(child)
                elif stat.S_ISLNK(mode):
                    link_text[path] = os.readlink(name, dir_fd=fd)
                    require(fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)) == fingerprint(info),
                            "bundle link changed during inventory")
                elif stat.S_ISREG(mode):
                    require(0 <= info.st_size <= MAX_FILE_BYTES and info.st_nlink > 0,
                            "bundle regular member exceeds QA bound")
                    total += info.st_size
                    require(total <= MAX_BUNDLE_BYTES, "bundle content exceeds QA bound")
                    regular[(info.st_dev,info.st_ino)] += 1
                else:
                    raise ValueError("unexpected special bundle member")
            unchanged(fd,nodes[relative])

        inventory(root, ())
        require(all(regular[(info.st_dev, info.st_ino)] == info.st_nlink
                    for info in nodes.values() if stat.S_ISREG(info.st_mode)),
                "bundle hardlink leaves owned package")

        # Validate every alias from its real directory, not lexical normpath.
        # This closure scan performs no filesystem lookup at target paths.
        for path in link_text:
            here, todo, hops = (), deque(path), 0
            while todo:
                require(here in children, "bundle alias traverses non-directory")
                name = todo.popleft()
                if name in ("", "."):
                    continue
                if name == "..":
                    require(here, "bundle alias leaves package")
                    here = here[:-1]
                    continue
                candidate = here + (name,)
                require(candidate in nodes, "bundle alias target absent")
                if candidate in link_text:
                    value = link_text[candidate]
                    require(value and not value.startswith("/"), "bundle alias leaves package")
                    hops += 1
                    require(hops <= 40, "bundle alias cycle or excessive depth")
                    todo.extendleft(reversed(value.split("/")))
                else:
                    here = candidate

        records = {}

        def read_verified(fd, relative):
            expected = nodes[relative]
            unchanged(fd, expected)
            names = children[relative]
            require(list_names(fd) == names, "bundle directory entries changed")
            records[relative] = ("directory", stat.S_IMODE(expected.st_mode))
            for name in names:
                path = relative + (name,)
                info = nodes[path]
                require(fingerprint(os.stat(name,dir_fd=fd,follow_symlinks=False)) == fingerprint(info),
                        "bundle member identity changed")
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(name,DIR_FLAGS,dir_fd=fd)
                    try:
                        read_verified(child,path)
                    finally:
                        os.close(child)
                elif stat.S_ISLNK(info.st_mode):
                    require(os.readlink(name,dir_fd=fd) == link_text[path], "bundle link changed")
                    records[path] = ("link", link_text[path])
                else:
                    # All regular member identities/link counts were fenced in
                    # the inventory. On Darwin this remains a trusted build
                    # snapshot, never an atomic regular-only arbitrary opener.
                    child = os.open(name,FILE_FLAGS,dir_fd=fd)
                    try:
                        unchanged(child,info)
                        value = sha256()
                        remaining = info.st_size
                        while remaining:
                            block = os.read(child,min(1_048_576,remaining))
                            require(block, "truncated bundle member")
                            value.update(block)
                            remaining -= len(block)
                        require(not os.read(child,1), "grown bundle member")
                        unchanged(child,info)
                        records[path] = ("regular",stat.S_IMODE(info.st_mode),info.st_size,value.hexdigest())
                    finally:
                        os.close(child)
            require(list_names(fd) == names, "bundle directory entries changed")
            unchanged(fd,expected)

        read_verified(root, ())
        require(fingerprint(os.stat(bundle, follow_symlinks=False)) == fingerprint(root_info),
                "bundle root identity changed")
    finally:
        os.close(root)
    digest = sha256()
    # Stable relative names and literal link text, no inode/owner/time/absolute
    # path. Mode bits are intentional; per-member content is kept even if two
    # names originally shared an internal hardlink. Both copies independently
    # prove every hardlink name is inside their own package.
    for name in sorted(records):
        digest.update(json.dumps((name, records[name]), ensure_ascii=True, separators=(",",":")).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def hosted_bundle(stage):
    # Only the two fixed .app locations in the disposable trusted GitHub
    # runner scratch are eligible. Never use an arbitrary caller pathname.
    require(sys.platform == "darwin" and platform.machine() == "arm64"
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("DOT_RUNNER_KIND") == "github-hosted", "disposable hosted arm64 Mac required")
    require(stage in ("built","installed"), "known copy QA stage required")
    scratch = Path(os.environ["DOT_FROZEN_ROOT"]).resolve(strict=True)
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    info = scratch.lstat()
    require(scratch.parent == temp and scratch.name.startswith("dottttt-macos-frozen.")
            and stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "unexpected hosted scratch")
    relative = ("build/bundle/Dottttt.app" if stage == "built" else "Applications/Dottttt.app")
    target = scratch / relative
    require(target.resolve(strict=True) == target, "unexpected hosted package alias")
    return target


if __name__ == "__main__":
    require(len(sys.argv) == 2, "exact one QA stage required")
    print(bundle_seal(hosted_bundle(sys.argv[1])))
