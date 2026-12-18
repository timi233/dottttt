"""Build the private Arch x86_64 desktop candidate from an already staged tree.

Only a local .pkg.tar.zst is produced. No makepkg hooks, pacman operations,
installation, execution of the payload, signatures, or publishing.
"""
import argparse
from contextlib import ExitStack
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import platform
import runpy
from shutil import which
import stat
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
import sys
import tarfile
from tempfile import NamedTemporaryFile


PKGNAME = "dottttt-desktop"
PKGVER = "0.1.0-1"
ARCH = "x86_64"
OWNED = "Dottttt local candidate builder"
RECIPE = Path(__file__).resolve()
STAGER = RECIPE.with_name("stage_desktop.py")
# The runtime carries its own Python and Tcl/Tk, not a Python system dependency.
_DEPENDS = ("glibc", "zlib", "libx11", "libxext", "libxrender", "libxft", "fontconfig")


def _absolute(path):
    result = Path(path)
    if not result.is_absolute() or ".." in result.parts:
        raise ValueError("use an absolute local path without '..'")
    return result


def _destination(value, stage):
    output = _absolute(value)
    if not output.name.endswith(".pkg.tar.zst") or output.name == ".pkg.tar.zst":
        raise ValueError("output must have a .pkg.tar.zst filename")
    if output.parent.resolve(strict=True) != output.parent or not output.parent.is_dir():
        raise ValueError("output parent must be an existing real directory")
    if output == stage or stage in output.parents:
        raise ValueError("output must not be part of the staged payload")
    if os.path.lexists(output):
        raise ValueError("choose a fresh output filename")
    return output


def _fields(*pairs):
    return "".join(f"{key} = {value}\n" for key, value in pairs).encode("utf-8")


def _pkginfo(size, epoch):
    return _fields(("pkgname", PKGNAME), ("pkgbase", PKGNAME), ("xdata", "pkgtype=pkg"),
        ("pkgver", PKGVER), ("pkgdesc", "Offline-first native personal assistant"),
        ("url", "https://github.com/timi233/dottttt"), ("builddate", epoch), ("packager", OWNED),
        ("size", size), ("arch", ARCH), *(("depend", name) for name in _DEPENDS),
        ("optdepend", "noto-fonts-cjk: Chinese desktop font coverage"))


def _buildinfo(epoch):
    # This is a direct repackaging recipe, not makepkg/Arch distribution
    # provenance. Identify the exact recipe bytes in the recipe-hash field,
    # never leak the real build directory or invent a list of installed tools.
    return _fields(("format", 2), ("pkgname", PKGNAME), ("pkgbase", PKGNAME), ("pkgver", PKGVER),
                   ("pkgarch", ARCH), ("pkgbuild_sha256sum", sha256(RECIPE.read_bytes()).hexdigest()),
                   ("packager", OWNED), ("builddate", epoch), ("builddir", "/build"),
                   ("startdir", "/build"), ("buildtool", "dottttt-build-arch"), ("buildtoolver", "0.1.0"))


def _epoch():
    selected = os.environ.get("SOURCE_DATE_EPOCH", "0")
    if not 1 <= len(selected) <= 10 or not selected.isascii() or not selected.isdecimal():
        raise ValueError("SOURCE_DATE_EPOCH must be bounded nonnegative decimal seconds")
    return int(selected)


def _mtree_escape(value):
    return "".join(chr(ch) if 33 <= ch <= 126 and ch not in b"\\#=" else f"\\{ch:03o}"
                   for ch in value.encode("utf-8"))


def _mtree_line(path, kind, mode, epoch, *, size=0, digest=None, target=None):
    common = f"./{_mtree_escape(path)} type={kind} uid=0 gid=0 mode={mode:o} time={epoch}.0"
    if kind == "file":
        common += f" size={size} sha256digest={digest}"
    elif kind == "link":
        common += f" link={_mtree_escape(target)}"
    return common + "\n"


def _info(name, mode, epoch, kind=tarfile.REGTYPE):
    info = tarfile.TarInfo(name)
    info.type, info.mode, info.mtime = kind, mode, epoch
    info.uid, info.gid, info.uname, info.gname = 0, 0, "root", "root"
    return info


def _add_metadata(archive, name, data, epoch):
    info = _info(name, 0o644, epoch)
    info.size = len(data)
    archive.addfile(info, BytesIO(data))
    return _mtree_line(name, "file", info.mode, epoch, size=info.size, digest=sha256(data).hexdigest())


_OPEN_DIR = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)
_OPEN_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _parts(name):
    p = PurePosixPath(name)
    if p.is_absolute() or str(p) != name or not p.parts or ".." in p.parts:
        raise ValueError("invalid staged member path")
    return p.parts


def _close_fd(stack, fd):
    stack.callback(os.close, fd)
    return fd


def _member_parent(root_fd, name, stack):
    parts = _parts(name)
    fd = root_fd
    for part in parts[:-1]:
        fd = _close_fd(stack, os.open(part, _OPEN_DIR, dir_fd=fd))
    return fd, parts[-1]


def _elf_x86_64(raw):
    # ELFCLASS64, little-endian, current version and EM_X86_64.
    return (len(raw) >= 20 and raw[:7] == b"\x7fELF\x02\x01\x01"
            and raw[18:20] == b"\x3e\x00")


class _HashedFile:
    def __init__(self, file):
        self.file = file
        self.hash = sha256()

    def read(self, count):
        data = self.file.read(count)
        self.hash.update(data)
        return data


def _pack_member(archive, root_fd, entry, epoch):
    with ExitStack() as stack:
        parent, leaf = _member_parent(root_fd, entry.path, stack)
        observed = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
        if stat.S_IMODE(observed.st_mode) != entry.mode:
            raise ValueError("staged modes changed during packaging")
        if entry.kind == "dir" and stat.S_ISDIR(observed.st_mode):
            archive.addfile(_info(entry.path, entry.mode, epoch, tarfile.DIRTYPE))
            return _mtree_line(entry.path, "dir", entry.mode, epoch)
        if entry.kind == "symlink" and stat.S_ISLNK(observed.st_mode):
            actual = os.readlink(leaf, dir_fd=parent)
            if actual != entry.target:
                raise ValueError("staged symlink changed during packaging")
            info = _info(entry.path, entry.mode, epoch, tarfile.SYMTYPE)
            info.linkname = actual
            archive.addfile(info)
            return _mtree_line(entry.path, "link", entry.mode, epoch, target=actual)
        if entry.kind != "file" or not stat.S_ISREG(observed.st_mode):
            raise ValueError("staged members changed during packaging")
        fd = os.open(leaf, _OPEN_FILE, dir_fd=parent)
        with os.fdopen(fd, "rb") as plain:
            current = os.fstat(plain.fileno())
            if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                    or (current.st_dev, current.st_ino) != (observed.st_dev, observed.st_ino)
                    or stat.S_IMODE(current.st_mode) != entry.mode or current.st_size != entry.size):
                raise ValueError("staged file changed during packaging")
            if entry.path == "opt/dottttt/Dottttt":
                if not _elf_x86_64(plain.read(20)):
                    raise ValueError("staged runtime is not x86_64 ELF")
                plain.seek(0)
            stream = _HashedFile(plain)
            info = _info(entry.path, entry.mode, epoch)
            info.size = entry.size
            archive.addfile(info, stream)
            if stream.hash.hexdigest() != entry.sha256 or plain.read(1):
                raise ValueError("staged bytes changed during packaging")
        return _mtree_line(entry.path, "file", entry.mode, epoch, size=entry.size, digest=entry.sha256)


def _write_tar(pipe, stage, inventory, epoch):
    with ExitStack() as stack:
        root_fd = _close_fd(stack, os.open(stage, _OPEN_DIR))
        arch = stack.enter_context(tarfile.open(fileobj=pipe, mode="w|", format=tarfile.PAX_FORMAT))
        total = sum(entry.size for entry in inventory if entry.kind == "file")
        lines = ["#mtree\n",
                 _add_metadata(arch, ".PKGINFO", _pkginfo(total, epoch), epoch),
                 _add_metadata(arch, ".BUILDINFO", _buildinfo(epoch), epoch)]
        for entry in inventory:
            lines.append(_pack_member(arch, root_fd, entry, epoch))
        # gzip.compress(mtime=0) leaked zlib's platform byte on Python 3.11/3.12.
        # Emit a nameless, zero-time gzip header with the same OS byte on both.
        compressed = BytesIO()
        with GzipFile(filename="", fileobj=compressed, mode="wb", mtime=0, compresslevel=9) as stream:
            stream.write("".join(lines).encode("ascii"))
        _add_metadata(arch, ".MTREE", compressed.getvalue(), epoch)


def _compress(stage, inventory, epoch, destination, compressor):
    # A partial compressor stream stays private under the temporary name.
    with Popen([compressor, "-q", "-z", "-c", "-T1", "--"], stdin=PIPE, stdout=destination, stderr=DEVNULL,
               env={"LC_ALL": "C", "PATH": os.defpath}) as proc:
        try:
            with proc.stdin as pipe:
                _write_tar(pipe, stage, inventory, epoch)
            if proc.wait(timeout=90):
                raise ValueError("zstd did not complete")
        except BaseException:
            if proc.poll() is None:
                proc.kill()  # Exact compressor child, never another process.
                proc.wait()
            raise


def build_arch(staged_root, output):
    if sys.platform != "linux" or platform.machine() != ARCH:
        raise ValueError("the Arch desktop candidate targets Linux x86_64 only")
    stage = _absolute(staged_root)
    if stage.resolve(strict=True) != stage:
        raise ValueError("staged root must be a real canonical directory")
    checked = _destination(output, stage)
    inspector = runpy.run_path(str(STAGER))["inspect_stage"]
    inventory = inspector(stage)
    stamp = _epoch()
    found = which("zstd")
    if found is None:
        raise ValueError("zstd is not installed; no download is attempted")
    compressor = str(Path(found).resolve(strict=True))
    with NamedTemporaryFile(prefix=".dottttt-arch-", dir=checked.parent) as pending:
        _compress(stage, inventory, stamp, pending, compressor)
        pending.flush()
        if os.fstat(pending.fileno()).st_size == 0:
            raise ValueError("zstd output is empty")
        if inspector(stage) != inventory:
            raise ValueError("staged payload changed during packaging")
        os.fchmod(pending.fileno(), 0o644)
        os.link(pending.name, checked)  # Never replace an existing entry.
    return checked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        build_arch(args.stage, args.output)
    except (OSError, ValueError, TimeoutExpired) as error:
        parser.exit(1, f"Arch package not produced: {error}\n")
    print(f"Arch candidate: {PKGNAME} {PKGVER} {ARCH}; no install or release.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
