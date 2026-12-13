"""Stage or recheck a disposable development installer, never execute or publish it."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
EXE = "Dottttt-Setup-x64.exe"
RECEIPT = "installer.json"


def checked(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and (info.st_nlink != 1 or not info.st_size)):
        raise ValueError(f"Expected a plain, nonempty package entry: {path.name}")
    return info


def identity(path):
    before = checked(path)
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = checked(path)
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
        raise ValueError("Installer changed while hashing")
    return digest.hexdigest(), before.st_size


def receipt(root, commit, digest, size):
    config = (root / "windows" / "Dottttt.iss").read_text(encoding="utf-8-sig")
    versions = re.findall(r"^AppVersion=([^\r\n]+)", config, re.M | re.I)
    if len(versions) != 1 or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{0,63}", versions[0]):
        raise ValueError("Missing or ambiguous installer version")
    doc = {"schema": 1, "configuration_version": versions[0], "commit": commit,
           "file": EXE, "sha256": digest, "bytes": size}
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def candidate(root, commit, *, expected=None):
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("A full checkout commit is required")
    output = root / "windows-output"
    checked(output, directory=True)
    source = output / EXE
    digest, size = identity(source)
    if expected is not None and expected != digest:
        raise ValueError("Original installer differs from the pre-test SHA-256")
    content = receipt(root, commit, digest, size)
    folder = output / ("qa-" + commit)
    staged = folder / EXE
    record = folder / RECEIPT
    if expected is None:
        # A failed/incomplete attempt remains unusable; never merge with or
        # overwrite a previous run. Only this exact file is ever copied.
        folder.mkdir(mode=0o700)
        with source.open("rb") as src, staged.open("xb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
        if identity(staged) != (digest, size):
            raise ValueError("Copy differs from the build")
        with record.open("xb") as dst:
            dst.write(content)

    checked(folder, directory=True)
    if {item.name for item in folder.iterdir()} != {EXE, RECEIPT}:
        raise ValueError("Unexpected candidate file set")
    if checked(record).st_size != len(content) or record.read_bytes() != content:
        raise ValueError("Candidate manifest does not match the checkout and build")
    if identity(staged) != (digest, size):
        raise ValueError("Staged installer differs from the build")
    return content


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("stage", "verify"):
        action = actions.add_parser(name, allow_abbrev=False)
        action.add_argument("--commit", required=True)
        if name == "verify":
            action.add_argument("--expected-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        revision = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, check=True,
                                  capture_output=True, text=True, timeout=10).stdout.strip()
        if revision != args.commit:
            raise ValueError("Checkout does not match the requested commit")
        dirty = subprocess.run(["git", "status", "--porcelain=v1", "--untracked-files=normal"],
                               cwd=ROOT, capture_output=True, timeout=20, check=True).stdout
        if dirty:
            raise ValueError("Use a clean checkout for installer verification")
        doc = candidate(ROOT, args.commit, expected=getattr(args, "expected_sha256", None))
        if args.action == "stage":
            print(json.loads(doc)["sha256"])
        else:
            print("Windows development candidate verified:", doc.decode("ascii").strip())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Installer verification stopped: {exc}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
