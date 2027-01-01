"""Compare a received private QA copy to two builder-supplied pins, without installing it.

Standalone reader: doesn't run git, launch the package, search build outputs, or
grant any authority. Use a trusted, quiescent, local staging directory.
"""
import argparse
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


def read_member(path, size, *, manifest=False):
    before = plain(path)
    require(before.st_size == size, "Received file size differs")
    digest = sha256()
    with path.open("rb") as reader:
        require(stamp(os.fstat(reader.fileno())) == stamp(before), "Received file changed")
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
        require(stamp(os.fstat(reader.fileno())) == stamp(before), "Received file changed")
    require(stamp(plain(path)) == stamp(before), "Received file changed")
    return digest.hexdigest(), data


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
