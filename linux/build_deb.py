"""Package an inspected Dottttt stage as an unsigned Ubuntu 24.04 amd64 .deb.

Requires dpkg-deb already present. Does not install the package, start the
application, use a network connection, or mutate the supplied stage.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import platform
import runpy
import stat
import subprocess
import sys
import tarfile
import tempfile


PACKAGE = "dottttt-desktop"
VERSION = "0.1.0"
ARCH = "amd64"
DEPENDS = ("libc6 (>= 2.39), libfontconfig1, libx11-6, libxext6, "
           "libxft2, libxrender1, libxss1, zlib1g")
DPKG_DEB = "/usr/bin/dpkg-deb"
CONTROL = (
    f"Package: {PACKAGE}\n"
    f"Version: {VERSION}\n"
    f"Architecture: {ARCH}\n"
    "Section: utils\n"
    "Priority: optional\n"
    # The control format requires a Maintainer. This reserved domain is
    # deliberately not a contact address or a claim of signing identity.
    "Maintainer: Dottttt package builder <metadata@example.invalid>\n"
    f"Depends: {DEPENDS}\n"
    "Recommends: fonts-noto-cjk\n"
    "Description: Local-first desktop personal assistant\n"
    " Runs the Dottttt desktop and local loopback session on demand.\n"
).encode("ascii")
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SOURCE_DATE_EPOCH": "0"}
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def output_path(stage, destination):
    path = Path(destination)
    if path.anchor != "/" or ".." in path.parts or not path.stem or path.suffix != ".deb":
        raise ValueError("choose an absolute fresh .deb output beneath an existing directory")
    output = path.parent.resolve(strict=True) / path.name
    if output.is_relative_to(stage):
        raise ValueError("output must be outside the immutable staging root")
    if os.path.lexists(output):
        raise FileExistsError(f"refusing to overwrite {output}")
    return output


@contextmanager
def opened_dir(path, *, dir_fd=None):
    fd = os.open(path, DIR_FLAGS, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def parent_dir(root_fd, name):
    parts = name.split("/")
    # inspect_stage supplies validated POSIX names; don't weaken that contract.
    if any(part in {"", ".", ".."} or "\\" in part for part in parts):
        raise ValueError("unsafe stage member name")
    at = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR_FLAGS, dir_fd=at)
            os.close(at)
            at = child
        yield at, parts[-1]
    finally:
        os.close(at)


def snapshot_file(parent_fd, name, dest, member):
    fd = os.open(name, FILE_FLAGS, dir_fd=parent_fd)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != member.size or stat.S_IMODE(info.st_mode) != member.mode):
            raise ValueError(f"stage file changed: {member.path}")
        hashed = sha256()
        left = member.size
        with dest.open("xb") as target:
            while left:
                data = source.read(min(left, 1 << 20))
                if not data:
                    raise ValueError(f"stage file shortened: {member.path}")
                left -= len(data)
                hashed.update(data)
                target.write(data)
        if source.read(1) or hashed.hexdigest() != member.sha256:
            raise ValueError(f"stage bytes changed: {member.path}")
    dest.chmod(member.mode)


def snapshot(stage, dest, members):
    dest.mkdir(mode=0o700)
    with opened_dir(stage) as root_fd:
        for member in members:
            target = dest / member.path
            with parent_dir(root_fd, member.path) as (at, name):
                if member.kind == "dir":
                    with opened_dir(name, dir_fd=at) as child:
                        if stat.S_IMODE(os.fstat(child).st_mode) != member.mode:
                            raise ValueError(f"stage directory changed: {member.path}")
                    target.mkdir()
                    target.chmod(member.mode)
                elif member.kind == "file":
                    snapshot_file(at, name, target, member)
                elif member.kind == "symlink":
                    if os.readlink(name, dir_fd=at) != member.target:
                        raise ValueError(f"stage link changed: {member.path}")
                    target.symlink_to(member.target)
                else:
                    raise ValueError("unrecognized stage member type")
            os.utime(target, ns=(0, 0), follow_symlinks=False)
    # Directory creation changes the parent's mtime; normalize after copying.
    for member in reversed(members):
        if member.kind == "dir":
            os.utime(dest / member.path, ns=(0, 0))


def run_dpkg(command, *, stdout=None):
    return subprocess.run([DPKG_DEB, *map(str, command)], env=ENV, check=True,
                          stdout=stdout, timeout=120)


def archive_members(deb, command, expected):
    seen = set()
    with tempfile.TemporaryFile(dir=deb.parent) as stream:
        run_dpkg((command, deb), stdout=stream)
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as tar:
            for item in tar:
                name = item.name.removeprefix("./")
                if name == ".":
                    name = ""
                if name in seen or name not in expected:
                    raise ValueError(f"unexpected or duplicate archive member: {item.name}")
                seen.add(name)
                kind, mode, size, digest, target = expected[name]
                actual_kind = ("dir" if item.isdir() else "file" if item.isfile() else
                               "symlink" if item.issym() else "unexpected")
                if (actual_kind, item.mode, item.size, item.uid, item.gid) != (kind, mode, size, 0, 0):
                    raise ValueError(f"archive member metadata differs: {item.name}")
                if kind == "symlink" and item.linkname != target:
                    raise ValueError(f"archive link differs: {item.name}")
                if kind == "file":
                    with tar.extractfile(item) as content:
                        if sha256_file(content) != digest:
                            raise ValueError(f"archive file bytes differ: {item.name}")
            if seen != expected.keys():
                raise ValueError("missing archive members")


def sha256_file(stream):
    hashed = sha256()
    while block := stream.read(1 << 20):
        hashed.update(block)
    return hashed.hexdigest()


def build(stage, destination):
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise ValueError("the local .deb builder supports Linux x86_64 only")
    stage = Path(stage)
    if stage.anchor != "/" or ".." in stage.parts or stage != stage.resolve(strict=True):
        raise ValueError("staging root must be a physical absolute path")
    output = output_path(stage, destination)
    # Isolated (-I) invocation deliberately does not import from script cwd.
    inspect_stage = runpy.run_path(str(Path(__file__).resolve().with_name("stage_desktop.py")))["inspect_stage"]
    members = inspect_stage(stage)
    with tempfile.TemporaryDirectory(prefix=".dottttt-deb-", dir=output.parent) as temp:
        work = Path(temp)
        private_stage = work / "root"
        snapshot(stage, private_stage, members)
        if inspect_stage(private_stage) != members:
            raise ValueError("private stage snapshot differs")
        control_dir = private_stage / "DEBIAN"
        control_dir.mkdir()
        control_dir.chmod(0o755)
        control = control_dir / "control"
        control.write_bytes(CONTROL)
        control.chmod(0o644)
        private_stage.chmod(0o755)
        for path in (private_stage, control_dir, control):
            os.utime(path, ns=(0, 0))
        temp_deb = work / "artifact.deb"
        run_dpkg(("--root-owner-group", "-Zxz", "-z3", "--threads-max=1",
                  "--build", private_stage, temp_deb))
        directory = ("dir", 0o755, 0, None, None)
        archive_members(temp_deb, "--ctrl-tarfile", {
            "": directory,
            "control": ("file", 0o644, len(CONTROL), sha256(CONTROL).hexdigest(), None),
        })
        archive_members(temp_deb, "--fsys-tarfile", {"": directory} | {
            m.path: (m.kind, m.mode, m.size, m.sha256, m.target) for m in members
        })
        with temp_deb.open("rb") as source:
            digest = sha256_file(source)
        # Atomic no-clobber publish inside the output filesystem only. A
        # concurrently created target (including a symlink) also fails.
        temp_deb.chmod(0o644)
        os.link(temp_deb, output)
    print(f"Verified {PACKAGE} {VERSION} {ARCH} ({len(members)} payload members).")
    print(f"Debian package SHA-256: {digest}")
    print(f"Verified package: {output}")
    return digest


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("staged_root", type=Path, help="fresh stage from linux/stage_desktop.py")
    cli.add_argument("fresh_deb", type=Path, help="absolute nonexistent .deb output path")
    args = cli.parse_args()
    try:
        build(args.staged_root, args.fresh_deb)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as exc:
        cli.exit(1, f"DEB build refused or failed: {exc}\n")


if __name__ == "__main__":
    main()
