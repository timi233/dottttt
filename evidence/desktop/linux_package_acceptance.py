"""Inspect and privately stage a *generated* Dottttt Linux package, never install it.

Usage: python -IB evidence/desktop/linux_package_acceptance.py /absolute/file.deb
       python -IB evidence/desktop/linux_package_acceptance.py /absolute/file.pkg.tar.zst

The default runs the real packaged Tk/HTTP lifecycle gate in the caller's
verified private display/network context. --inspect-only labels just format
and extraction evidence. --verify-installed is a read-only comparison of the
actual product paths with a trusted local candidate, not a package-manager,
signature, workspace, or runtime certification.
"""
import argparse
from collections import deque
from contextlib import contextmanager
import configparser
from gzip import GzipFile
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
from xml.etree import ElementTree


APP = "opt/dottttt"
RUNTIME = APP + "/_internal"
EXE = APP + "/Dottttt"
MENU = "usr/share/applications/dottttt.desktop"
ICON = "usr/share/icons/hicolor/scalable/apps/dottttt.svg"
STATIC = {MENU, ICON}
PRODUCT = "dottttt-desktop"
VERSION = "0.1.0"
EXPECTED = STATIC | {EXE, *(
    RUNTIME + "/" + name for name in (
        "base_library.zip", "assistant_web.html", "web.html", "_tcl_data/init.tcl", "_tk_data/tk.tcl",
    )
)}
PACKAGE_METADATA = {".PKGINFO", ".MTREE", ".BUILDINFO"}
ARCHIVE_BYTES = 256 * 1024 * 1024
META_BYTES = 2 * 1024 * 1024
PATH = re.compile(r"[a-zA-Z0-9_+.-]+(?:/[a-zA-Z0-9_+.-]+)*\Z", re.ASCII)


def need(value, why):
    if not value:
        raise RuntimeError(why)


def decompress(command, output, limit):
    # Stream a bounded amount; nothing is written to a system install root.
    with TemporaryFile() as diagnostic, output.open("xb") as destination:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=diagnostic)
        total = 0
        try:
            with child.stdout:
                while data := child.stdout.read(1024 * 1024):
                    total += len(data)
                    need(total <= limit, "generated package stream exceeds the evidence limit")
                    destination.write(data)
            need(child.wait(timeout=10) == 0, "package stream could not be decoded")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


def canonical(info):
    name = info.name.removeprefix("./").rstrip("/")
    if name in ("", "."):
        need(info.isdir() and info.name in (".", "./"), "invalid archive root")
        return ""
    need(len(name) <= 350 and PATH.fullmatch(name)
         and all(part not in (".", "..") for part in name.split("/")), "unexpected archive member name")
    return name


def archive_members(archive):
    result, total = {}, 0
    for info in archive:
        name = canonical(info)
        need(name not in result, f"duplicate archive member: {name}")
        need(info.uid == info.gid == 0, f"non-system archive ownership: {name}")
        if info.isdir():
            need(info.mode == 0o755 and info.size == 0, f"unexpected directory mode: {name}")
        elif info.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
            total += info.size
            need(info.mode in (0o644, 0o755) and total <= ARCHIVE_BYTES, f"unexpected file mode or size: {name}")
        elif info.issym():
            need(name.startswith(RUNTIME + "/") and info.mode == 0o777 and info.size == 0,
                 f"unexpected symbolic link: {name}")
        else:
            raise RuntimeError(f"unexpected archive member type: {name}")
        need(not (set(info.pax_headers) - {"atime", "mtime", "ctime", "path", "linkpath", "size"}),
             f"unexpected archive extended metadata: {name}")
        result[name] = info
        need(len(result) <= 3000, "too many package members")
    return result


def read_member(archive, info, limit=META_BYTES):
    need(info.isfile() and 0 <= info.size <= limit, f"unexpected metadata size: {info.name}")
    with archive.extractfile(info) as source:
        data = source.read(limit + 1)
    need(len(data) == info.size, f"incomplete package metadata: {info.name}")
    return data


def deb_fields(archive, members, *, inventory=False):
    members.pop("", None)
    need(set(members) == {"control"},
         "unexpected Debian control member: package must not carry maintainer scripts, triggers or config hooks")
    need(all(item.isfile() and item.mode == 0o644 for item in members.values()), "unsafe Debian control mode")
    source = read_member(archive, members["control"]).decode("utf-8")
    data, key = {}, None
    for line in source.splitlines():
        if not line:
            continue
        if line[:1] in (" ", "\t"):
            need(key is not None, "invalid Debian metadata continuation")
            data[key] += "\n" + line
            continue
        key, sep, value = line.partition(":")
        need(sep and re.fullmatch(r"[a-zA-Z0-9-]+", key) and key not in data, "invalid Debian metadata")
        data[key] = value.strip()
    need(data.get("Package") == PRODUCT and data.get("Version") == VERSION
         and data.get("Architecture") == "amd64", "unexpected Debian package identity")
    need(set(data) == {"Package", "Version", "Architecture", "Section", "Priority", "Maintainer",
                      "Depends", "Recommends", "Description"} and data.get("Section") == "utils"
         and data.get("Priority") == "optional" and bool(data.get("Description")),
         "unexpected Debian integration metadata")
    result = {"format": "deb", "name": data["Package"], "version": data["Version"], "architecture": "amd64"}
    if inventory:
        result["declared_dependencies"] = {k: data[k] for k in ("Depends", "Recommends")}
        result["build"] = {"recipe_sha256": None, "exact_pyinstaller_version": "unknown"}
    return result


def pkg_fields(raw):
    data = {}
    for line in raw.decode("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        name, marker, value = line.partition(" = ")
        need(marker and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", name), "invalid Arch package metadata")
        data.setdefault(name, []).append(value)
    return data


def arch_fields(archive, members, *, inventory=False):
    need(PACKAGE_METADATA <= members.keys(), "missing Arch package identity")
    for name in PACKAGE_METADATA:
        need(members[name].isfile() and members[name].mode == 0o644, f"unexpected Arch metadata mode: {name}")
    data = pkg_fields(read_member(archive, members[".PKGINFO"]))
    build = pkg_fields(read_member(archive, members[".BUILDINFO"]))
    need(data.get("pkgname") == [PRODUCT] and data.get("pkgver") == [VERSION + "-1"]
         and data.get("arch") == ["x86_64"], "unexpected Arch package identity")
    need(set(data) == {"pkgname", "pkgbase", "xdata", "pkgver", "pkgdesc", "url", "builddate", "packager",
                       "size", "arch", "depend", "optdepend"} and data.get("xdata") == ["pkgtype=pkg"]
         and data.get("pkgbase") == [PRODUCT] and bool(data.get("pkgdesc")),
         "unexpected Arch integration metadata")
    need(build.get("pkgname") == [PRODUCT] and build.get("pkgver") == data["pkgver"]
         and build.get("pkgarch") == data["arch"] and build.get("format") == ["2"]
         and set(build) == {"format", "pkgname", "pkgbase", "pkgver", "pkgarch", "pkgbuild_sha256sum",
                            "packager", "builddate", "builddir", "startdir", "buildtool", "buildtoolver"}
         and len(build["pkgbuild_sha256sum"]) == 1
         and re.fullmatch(r"[a-f0-9]{64}", build["pkgbuild_sha256sum"][0]),
         "Arch recipe metadata does not identify the package")
    result = {"format": "pkg.tar.zst", "name": PRODUCT, "version": VERSION + "-1", "architecture": "x86_64"}
    if inventory:
        result["declared_dependencies"] = {k: data[k] for k in ("depend", "optdepend")}
        # Declared by this package's .BUILDINFO, not attestation of the build host.
        result["build"] = {"recipe_sha256": build["pkgbuild_sha256sum"][0],
                           "exact_pyinstaller_version": "unknown"}
    return result


def link_target(name, info, payload):
    def components(value):
        need(PATH.fullmatch(value) and len(value) <= 512, "invalid bundled link destination")
        return value.split("/")

    base = name.removeprefix(APP + "/").split("/")[:-1]
    todo = deque(components(info.linkname))
    hops, steps = 1, 0
    while todo:
        part = todo.popleft()
        steps += 1
        need(steps <= 1024, "bundled link path exceeds fixture bounds")
        if part == ".":
            continue
        if part == "..":
            need(base, "bundled link leaves the application tree")
            base.pop()
            continue
        target = APP + "/" + "/".join((*base, part))
        found = payload.get(target)
        need(found is not None and not (todo and found.isfile()),
             "missing or inconsistent bundled link target")
        if found.issym():
            hops += 1
            need(hops <= 40, "cyclic or excessive bundled link chain")
            todo.extendleft(reversed(components(found.linkname)))
        else:
            base.append(part)
    need(base, "bundled link points to the root of the application tree")
    return APP + "/" + "/".join(base)


def check_directory_closure(payload):
    # Archive parents must be physical directories (checked separately).
    # Directory aliases may not create a cycle in the visible directory tree.
    graph = {path: [] for path, item in payload.items()
             if item.isdir() and (path == APP or path.startswith(APP + "/"))}
    inbound = dict.fromkeys(graph, 0)
    for name, item in payload.items():
        if name in graph and name != APP:
            target = name
        elif item.issym():
            target = link_target(name, item, payload)
            if not payload[target].isdir():
                continue
        else:
            continue
        graph[posixpath.dirname(name)].append(target)
        inbound[target] += 1
    ready = deque(path for path, count in inbound.items() if count == 0)
    removed = 0
    while ready:
        path = ready.popleft()
        removed += 1
        for target in graph[path]:
            inbound[target] -= 1
            if not inbound[target]:
                ready.append(target)
    need(removed == len(graph), "cyclic bundled directory links")


def inspect_payload(members, *, kind):
    exempt = {"", *(PACKAGE_METADATA if kind == "arch" else ())}
    payload = {name: info for name, info in members.items() if name not in exempt}
    need(EXPECTED <= payload.keys(), "required executable, menu, icon or frozen runtime assets are missing")
    parent_dirs = {part for name in STATIC | {RUNTIME}
                   for i in range(1, len(name.split("/"))) if (part := "/".join(name.split("/")[:i]))}
    parent_dirs.add(RUNTIME)
    for name, info in payload.items():
        in_runtime = name.startswith(RUNTIME + "/")
        need(name in parent_dirs or name in STATIC or name == EXE or in_runtime,
             f"payload outside approved product paths: {name}")
        need(not any(part.lower().endswith((".db", ".sqlite", ".sqlite3", ".service", ".desktop", ".socket"))
                     for part in name.split("/")) or name == MENU,
             f"unexpected preseeded workspace or service/launcher payload: {name}")
        parent = posixpath.dirname(name)
        need(not parent or (parent in payload and payload[parent].isdir()), f"non-directory ancestor: {name}")
        if name in parent_dirs:
            need(info.isdir(), f"expected directory: {name}")
        elif name in STATIC:
            need(info.isfile() and info.mode == 0o644, f"expected static integration file: {name}")
        elif name == EXE:
            need(info.isfile() and info.mode == 0o755, "frozen entry is not a normal executable")
    check_directory_closure(payload)
    return payload


def inspect_assets(archive, payload):
    menu = configparser.ConfigParser(interpolation=None)
    menu.optionxform = str
    menu.read_string(read_member(archive, payload[MENU], 16 * 1024).decode("utf-8"))
    need(menu.sections() == ["Desktop Entry"] and not menu.defaults(), "unexpected desktop menu group")
    entry = menu["Desktop Entry"]
    supported = {"Version", "Type", "Name", "Comment", "Exec", "TryExec", "Icon",
                 "Terminal", "Categories", "Keywords"}
    need(all(key in supported or re.fullmatch(r"(?:Name|Comment|Keywords)\[[a-zA-Z_]+\]", key)
             for key in entry), "unexpected desktop launcher action")
    need(dict(Type=entry.get("Type"), Exec=entry.get("Exec"), Icon=entry.get("Icon"), Terminal=entry.get("Terminal"))
         == dict(Type="Application", Exec="/" + EXE, Icon="dottttt", Terminal="false")
         and entry.get("TryExec", "/" + EXE) == "/" + EXE,
         "desktop menu must launch exactly the installed entry without shell or arguments")
    raw = read_member(archive, payload[ICON], 64 * 1024)
    need(b"<!" not in raw, "icon is not a static SVG")
    icon = ElementTree.fromstring(raw)
    svg = "{http://www.w3.org/2000/svg}"
    need(icon.tag == svg + "svg" and icon.get("viewBox") == "0 0 128 128", "unexpected desktop icon root")
    tags = {"svg", "title", "rect", "path", "circle"}
    attrs = {"width", "height", "viewBox", "x", "y", "rx", "fill", "d", "cx", "cy", "r",
             "stroke", "stroke-width", "stroke-linecap"}
    need(all(n.tag in {svg + tag for tag in tags} and set(n.attrib) <= attrs
             and all(re.fullmatch(r"[a-zA-Z0-9# .,+-]+", value) for value in n.attrib.values())
             for n in icon.iter()), "active or externally linked SVG content")
    return sha256(raw).hexdigest()


def stage(archive, payload, out):
    out.mkdir(mode=0o700)
    digest = sha256()
    files = {}
    for name in sorted(payload):
        item = payload[name]
        destination = out / name
        data = {"path": name, "mode": item.mode}
        if item.isdir():
            destination.mkdir(mode=0o755)
            data["kind"] = "directory"
        elif item.isfile():
            h = sha256()
            with archive.extractfile(item) as source, destination.open("xb") as target:
                copied = 0
                while block := source.read(1024 * 1024):
                    target.write(block)
                    h.update(block)
                    copied += len(block)
            need(copied == item.size, f"incomplete package file: {name}")
            destination.chmod(item.mode)
            files[name] = h.hexdigest()
            data |= {"kind": "file", "size": copied, "sha256": files[name]}
        else:
            link_target(name, item, payload)
            destination.symlink_to(item.linkname)
            data |= {"kind": "link", "target": item.linkname}
        digest.update(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii") + b"\n")
    with (out / EXE).open("rb") as binary:
        magic = binary.read(20)
    need(magic[:6] == b"\x7fELF\x02\x01" and magic[18:20] == b"\x3e\x00", "packaged runtime is not x86-64 ELF")
    return digest.hexdigest(), files


def check_mtree(archive, members, payload, files):
    with GzipFile(fileobj=BytesIO(read_member(archive, members[".MTREE"]))) as stream:
        raw = stream.read(META_BYTES + 1)
    need(len(raw) <= META_BYTES, "Arch inventory too large")
    header, *records = raw.decode("ascii").splitlines()
    need(header == "#mtree", "unexpected Arch inventory format")
    seen = set()
    expected = payload | {name: members[name] for name in (".PKGINFO", ".BUILDINFO")}
    for line in records:
        path, *fields = line.split()
        name = path.removeprefix("./")
        need(path.startswith("./") and name in expected and name not in seen,
             "Arch inventory differs from the archive members")
        seen.add(name)
        info = expected[name]
        kind = "dir" if info.isdir() else "link" if info.issym() else "file"
        descriptor = dict(type=kind, uid="0", gid="0", mode=f"{info.mode:o}", time=f"{int(info.mtime)}.0")
        if kind == "file":
            digest = files.get(name)
            if digest is None:
                digest = sha256(read_member(archive, info)).hexdigest()
            descriptor |= dict(size=str(info.size), sha256digest=digest)
        elif kind == "link":
            descriptor["link"] = info.linkname
        need(len(fields) == len(descriptor) and set(fields) == {f"{k}={v}" for k, v in descriptor.items()},
             f"Arch inventory does not match member {name}")
    need(seen == expected.keys(), "Arch inventory is incomplete")


@contextmanager
def installed_fd(name, parent=None, *, directory=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else os.O_NONBLOCK)
    fd = os.open(name, flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def verify_installed(root, payload, files):
    """Compare the product's installed files only. Never start or repair them."""
    children = {}
    for name in payload:
        prefix, _, leaf = name.rpartition("/")
        children.setdefault(prefix, set()).add(leaf)

    def signature(st):
        return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def visit(fd, prefix):
        expected = children.get(prefix, set())
        if prefix == APP or prefix.startswith(APP + "/"):
            # Reject residual files inside our runtime; never list shared system
            # directories (or follow symlinks to the user's workspace).
            with os.scandir(fd) as scan:
                for entry in scan:
                    need(entry.name in expected, "unexpected entry in installed application")
        for leaf in sorted(expected):
            name = prefix + "/" + leaf if prefix else leaf
            item = payload[name]
            st = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            private = name == APP or name.startswith(APP + "/") or name in STATIC
            if private:
                need(stat.S_IMODE(st.st_mode) == item.mode, f"installed mode mismatch: {name}")
            if item.isdir():
                need(stat.S_ISDIR(st.st_mode), f"installed directory mismatch: {name}")
                with installed_fd(leaf, fd, directory=True) as sub:
                    need(os.path.samestat(st, os.fstat(sub)), "installed directory changed")
                    visit(sub, name)
            elif item.issym():
                need(stat.S_ISLNK(st.st_mode) and os.readlink(leaf, dir_fd=fd) == item.linkname,
                     f"installed link mismatch: {name}")
            else:
                need(stat.S_ISREG(st.st_mode) and st.st_size == item.size,
                     f"installed file mismatch: {name}")
                with installed_fd(leaf, fd) as real:
                    need(signature(st) == signature(os.fstat(real)), "installed file changed")
                    digest = sha256()
                    remaining = item.size
                    while remaining:
                        data = os.read(real, min(1 << 20, remaining))
                        need(data, "installed file shortened")
                        digest.update(data)
                        remaining -= len(data)
                    need(not os.read(real, 1) and digest.hexdigest() == files[name],
                         f"installed content mismatch: {name}")
            # Do not reject unrelated churn in shared system directories.
            after = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
            need((signature(st) == signature(after)) if private else os.path.samestat(st, after),
                 "installed tree changed during verification")

    with installed_fd(root, directory=True) as start:
        visit(start, "")


def inspect(path, work, *, installed_root=None, inventory_sha256=None):
    # Both the control and payload readers use the selected filename. Refuse
    # a positive receipt if that candidate changed during the comparison.
    def identity(st):
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    original = identity(path.lstat())
    inventory = inventory_sha256 is not None
    if inventory:
        need(installed_root is None, "inventory only accepts a generated package")
        need(re.fullmatch(r"[0-9a-f]{64}", inventory_sha256), "provide 64 lowercase hexadecimal SHA-256 digits")
        # Both native readers reopen filenames. Feed them only a private
        # snapshot whose *actual bytes* match the independent build receipt.
        need(path.is_absolute() and not path.is_symlink() and path.is_file()
             and 0 < original[2] <= ARCHIVE_BYTES, "expected one bounded generated package")
        suffix = next((s for s in (".deb", ".pkg.tar.zst") if path.name.endswith(s)), None)
        need(suffix, "provide a generated .deb or .pkg.tar.zst")
        snapshot = work / ("inventory-input" + suffix)
        h, remaining = sha256(), original[2]
        with path.open("rb") as src, snapshot.open("xb") as dst:
            need(identity(os.fstat(src.fileno())) == original, "candidate changed before snapshot")
            while remaining:
                block = src.read(min(remaining, 1024 * 1024))
                need(block, "candidate truncated during snapshot")
                dst.write(block)
                h.update(block)
                remaining -= len(block)
            need(not src.read(1) and identity(os.fstat(src.fileno())) == original
                 and identity(path.lstat()) == original, "candidate changed during snapshot")
        need(h.hexdigest() == inventory_sha256, "candidate does not match the independently supplied SHA-256")
        path, original = snapshot, identity(snapshot.lstat())
    if path.name.endswith(".deb"):
        kind = "deb"
        control = work / "control.tar"
        decompress(["dpkg-deb", "--ctrl-tarfile", str(path)], control, META_BYTES)
        with tarfile.open(control, "r:") as archive:
            metadata = deb_fields(archive, archive_members(archive), inventory=inventory)
        command = ["dpkg-deb", "--fsys-tarfile", str(path)]
    elif path.name.endswith(".pkg.tar.zst"):
        kind = "arch"
        command = ["zstd", "-q", "-d", "-c", "--", str(path)]
    else:
        raise RuntimeError("provide a generated .deb or .pkg.tar.zst")
    incoming = work / "data.tar"
    decompress(command, incoming, ARCHIVE_BYTES)
    with tarfile.open(incoming, "r:") as archive:
        members = archive_members(archive)
        if kind == "arch":
            metadata = arch_fields(archive, members, inventory=inventory)
        payload = inspect_payload(members, kind=kind)
        icon_digest = inspect_assets(archive, payload)
        extracted = work / "staging"
        digest, files = stage(archive, payload, extracted)
        if kind == "arch":
            check_mtree(archive, members, payload, files)
        if installed_root is not None:
            verify_installed(installed_root, payload, files)
    with path.open("rb") as source:
        need(identity(os.fstat(source.fileno())) == original, "candidate changed during verification")
        package_sha = file_digest(source, "sha256").hexdigest()
    need(identity(path.lstat()) == original, "candidate changed during verification")
    if inventory:
        need(package_sha == inventory_sha256, "candidate changed after its SHA-256 check")
        # Never treat a symlink as a second physical file. A filename match
        # only identifies material for review; it does not grant any rights.
        notice_name = re.compile(
            r"(?:licen[cs]es?|copying|copyright|notices?|third[-_]party[-_]notices?)(?:[._-].*)?",
            re.I | re.ASCII)
        metadata.update({
            "file_sha256": files,
            "links": {name: item.linkname for name, item in payload.items() if item.issym()},
            "notice_filename_matches": sorted(name for name in files if notice_name.fullmatch(posixpath.basename(name))),
            "exact_bundled_component_versions": "unknown",
            "redistribution_rights": "unknown",
        })
    return metadata | {"package_sha256": package_sha} | {"payload_entries": len(payload), "payload_sha256": digest, "icon_sha256": icon_digest}, extracted / EXE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-installed", action="store_true",
                       help="compare the package against the installed product files; do not launch")
    modes.add_argument("--inspect-only", action="store_true", help="validate and extract without starting the runtime")
    modes.add_argument("--inventory-sha256", metavar="EXPECTED_DIGEST",
                       help="inventory one known candidate for release review, without installing or launching it")
    args = parser.parse_args()
    need(sys.platform.startswith("linux"), "Linux evidence only")
    need(args.package.is_absolute() and args.package.is_file() and not args.package.is_symlink(),
         "provide the absolute path of a generated regular package file")
    need(args.package.stat().st_size <= ARCHIVE_BYTES, "generated package is too large")
    temporary_parent = None if args.inventory_sha256 is not None else Path.home().resolve(strict=True)
    with TemporaryDirectory(prefix="dottttt-native-package-", dir=temporary_parent) as directory:
        work = Path(directory).resolve(strict=True)
        try:
            metadata, executable = inspect(args.package, work, installed_root="/" if args.verify_installed else None,
                                           inventory_sha256=args.inventory_sha256)
        except (OSError, RuntimeError) as exc:
            parser.exit(1, f"Package verification failed: {exc}\n")
        if args.inventory_sha256 is not None:
            print(json.dumps(metadata | {"evidence": "offline_package_inventory", "system_install": False},
                             sort_keys=True))
            return
        if args.verify_installed:
            print(json.dumps(metadata | {"evidence": "installed_payload_matches_package"}, sort_keys=True))
            return
        print(json.dumps(metadata | {"evidence": "format_and_private_extraction", "system_install": False},
                         sort_keys=True), flush=True)
        if not args.inspect_only:
            helper = Path(__file__).resolve().with_name("frozen_unix_acceptance.py")
            subprocess.run([sys.executable, "-IB", str(helper), str(executable)], cwd=work, check=True, timeout=180)


if __name__ == "__main__":
    main()
