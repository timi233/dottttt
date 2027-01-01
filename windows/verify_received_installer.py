"""Compare a received private QA copy to two builder-supplied pins, without installing it.

Standalone reader: doesn't run git, launch the package, search build outputs, or
grant any authority. Use a trusted, quiescent, local staging directory.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys


EXE = "Dottttt-Setup-x64.exe"
MANIFEST = "installer.json"


def require(ok, error):
    if not ok:
        raise ValueError(error)


def plain(path, *, directory=False):
    st = path.lstat()
    require(not (getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (stat.S_ISDIR(st.st_mode) if directory else
                 stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size > 0),
            "Expected a plain staging directory or a single regular file")
    return st


def stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns


@contextmanager
def _windows_open(path):
    """Open only the named, plain disk file for reading and inspect its handles."""
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt

    # CPython path stat and descriptor fstat do not always encode Windows
    # timestamps and mode alike. Use native observations from both open handles.
    # Microsoft GetFileInformationByHandleEx: FileBasicInfo, FileStandardInfo
    # and FileIdInfo (volume serial + 128-bit identifier).
    class Basic(c.Structure):
        _fields_ = [(name, c.c_int64) for name in ("created", "accessed", "written", "changed")] + [
            ("attributes", w.DWORD)]

    class Standard(c.Structure):
        _fields_ = [("allocated", c.c_int64), ("size", c.c_int64), ("links", w.DWORD),
                    ("delete_pending", c.c_ubyte), ("directory", c.c_ubyte)]

    class FileId(c.Structure):
        _fields_ = [("volume", c.c_uint64), ("file", c.c_ubyte * 16)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    def bind(name, restype, *args):
        method = getattr(kernel, name)
        method.restype, method.argtypes = restype, args
        return method

    open_file = bind("CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p,
                     w.DWORD, w.DWORD, w.HANDLE)
    close = bind("CloseHandle", w.BOOL, w.HANDLE)
    file_type = bind("GetFileType", w.DWORD, w.HANDLE)
    info = bind("GetFileInformationByHandleEx", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
    # GENERIC_READ, FILE_SHARE_READ (no write/delete sharing), OPEN_EXISTING,
    # FILE_FLAG_OPEN_REPARSE_POINT. No creation, execution or policy changes.
    handle = open_file(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle in (None, c.c_void_p(-1).value):
        raise c.WinError(c.get_last_error())
    try:
        require(file_type(handle) == 1, "Received member is not a disk file")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    # The fd now owns the native handle.
    try:
        reader = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
    with reader:
        def observe():
            def get(kind, result):
                if not info(handle, kind, c.byref(result), c.sizeof(result)):
                    raise c.WinError(c.get_last_error())
                return result

            basic, standard, identity = get(0, Basic()), get(1, Standard()), get(18, FileId())
            file_id = bytes(identity.file)
            require(not (basic.attributes & (stat.FILE_ATTRIBUTE_REPARSE_POINT | 0x10))
                    and not standard.directory and not standard.delete_pending and standard.links == 1
                    and identity.volume and any(file_id) and standard.size > 0,
                    "Received native member is not a single plain file with a stable identity")
            # Last access can legitimately change on reads; creation, last
            # write, metadata change, attributes and the real file ID cannot.
            return (identity.volume, file_id, standard.size, basic.attributes,
                    basic.created, basic.written, basic.changed)
        yield reader, observe


def _consume(reader, size, manifest):
    digest = sha256()
    if manifest:
        data = reader.read(size + 1)
        require(len(data) == size, "Received manifest changed")
        digest.update(data)
    else:
        data = None
        remaining = size
        while remaining:
            block = reader.read(min(remaining, 1024 * 1024))
            require(block, "Received installer shortened")
            digest.update(block)
            remaining -= len(block)
        require(not reader.read(1), "Received installer grew")
    return digest.hexdigest(), data


def _read_windows(path, size, manifest):
    # Both the held byte stream and a new opening of the same name must agree.
    # Keep the first handle open for all checks and fail on any native error.
    with _windows_open(path) as (reader, observe):
        before = observe()
        require(before[2] == size, "Received file size differs")
        result = _consume(reader, size, manifest)
        require(observe() == before, "Received native file changed")
        with _windows_open(path) as (_, witness):
            require(witness() == before and observe() == before, "Received native file changed")
        return result


def read_member(path, size, *, manifest=False):
    before = plain(path)
    require(before.st_size == size, "Received file size differs")
    if os.name == "nt":
        result = _read_windows(path, size, manifest)
    else:
        with path.open("rb") as reader:
            require(stamp(os.fstat(reader.fileno())) == stamp(before), "Received file changed")
            result = _consume(reader, size, manifest)
            require(stamp(os.fstat(reader.fileno())) == stamp(before), "Received file changed")
    # Retain the original path/reparse/single-link checks before and after.
    require(stamp(plain(path)) == stamp(before), "Received file changed")
    return result


def check_copy(directory, commit, installer_sha256, manifest_sha256):
    require(re.fullmatch(r"[0-9a-f]{40}", commit)
            and all(re.fullmatch(r"[0-9a-f]{64}", pin) for pin in (installer_sha256, manifest_sha256)),
            "Supply full builder-recorded commit, installer SHA-256 and manifest SHA-256")
    directory = Path(directory)
    require(directory.is_absolute() and ".." not in directory.parts
            and not directory.anchor.startswith(("//", "\\\\"))
            and directory.name == "qa-" + commit,
            "Select the absolute local qa-<full commit> directory")
    for parent in reversed(directory.parents):
        plain(parent, directory=True)
    before = plain(directory, directory=True)
    require({entry.name for entry in directory.iterdir()} == {EXE, MANIFEST},
            "Received directory must contain exactly the staged installer and manifest")
    path = directory / MANIFEST
    size = plain(path).st_size
    require(0 < size <= 1024, "Invalid staged manifest size")
    receipt_digest, raw = read_member(path, size, manifest=True)
    require(receipt_digest == manifest_sha256, "Received manifest differs from the builder pin")
    doc = json.loads(raw.decode("ascii"))
    require(isinstance(doc, dict) and set(doc) == {"schema", "configuration_version", "commit",
            "file", "sha256", "bytes"} and type(doc["schema"]) is int and doc["schema"] == 1
            and doc["commit"] == commit and doc["file"] == EXE and doc["sha256"] == installer_sha256
            and type(doc["bytes"]) is int and 0 < doc["bytes"] <= sys.maxsize
            and isinstance(doc["configuration_version"], str)
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{0,63}", doc["configuration_version"])
            and raw == (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii"),
            "Staged manifest does not match the supplied candidate")
    digest, _ = read_member(directory / EXE, doc["bytes"])
    require(digest == installer_sha256, "Received installer differs from the builder pin")
    require(stamp(plain(directory, directory=True)) == stamp(before), "Staging directory changed")
    return {"evidence": "received_copy_matches_supplied_pins", "commit": commit,
            "installer_sha256": digest, "manifest_sha256": receipt_digest, "bytes": doc["bytes"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--expected-installer-sha256", required=True)
    parser.add_argument("--expected-manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        doc = check_copy(args.directory, args.commit, args.expected_installer_sha256,
                         args.expected_manifest_sha256)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Received copy not verified: {exc}\n")
    print(json.dumps(doc, sort_keys=True))


if __name__ == "__main__":
    main()
