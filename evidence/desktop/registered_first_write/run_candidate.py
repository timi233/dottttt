"""Run only the reviewed Win32 scratch candidate, on source copies outside the checkout.

Invoke with -I -S -B. Neither normal startup nor the installer imports this.
This is a source experiment: a pass is not an installed first run or a phone grant.
"""
from hashlib import sha1, sha256
from importlib import import_module
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PRE = {
    "assistant_store.py": "83cdb7e2b369a9f314fc402fb773d551a02cf74e",
    "server.py": "288765a45a6831d638e81e71c43c89904d9a512b",
}
POST = {
    "assistant_store.py": "5c575b45047c6a5c180f1448de8c02911e0ba734",
    "server.py": "ea7d01e9376a2ad10a43b1918bf81c00a68c1981",
    "mobile_windows_ordinary_connection_candidate.py": "896e7a782a196dd2f579c4ddca1b173d347739e1",
}
BASE_HELPERS = (
    "evidence.desktop.test_fresh_private_workspace_probe",
    "evidence.mobile.test_windows_borrowed_workspace_observation",
    "test_mobile_windows_owned_sqlite_scope",
    "mobile_windows_app_preflight",
)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def normalized(path):
    # actions/checkout may give Windows working files CRLF.
    return path.read_bytes().replace(b"\r\n", b"\n")


def blob(raw):
    return sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def stage(overlay):
    require(not overlay.is_relative_to(ROOT), "scratch must be outside the checkout")
    for name, expected in PRE.items():
        data = normalized(ROOT / name)
        require(blob(data) == expected, "base changed: review candidate before testing " + name)
        (overlay / name).write_bytes(data)
    for source, name, digest in (
        ("seams.patch", "seams.patch", "0704c81f274428b161ac84057e6f6165d6cf7b7dfbc1e8b8ddd22d3c0587141a"),
        ("paired.py.in", "paired.py", "5a0969e12c54cdb1ebc5e61ab34fd542e7e990f3c9a70babd6a504cf544dd5bd"),
    ):
        data = normalized(HERE / source)
        require(sha256(data).hexdigest() == digest, "candidate input changed: " + source)
        (overlay / name).write_bytes(data)
    cmd = ["git", "-c", "core.autocrlf=false", "apply", "--no-index", "--whitespace=error"]
    subprocess.run([*cmd, "--check", "seams.patch"], cwd=overlay, check=True)
    subprocess.run([*cmd, "seams.patch"], cwd=overlay, check=True)
    for name, expected in POST.items():
        require(blob((overlay / name).read_bytes()) == expected, "wrong staged blob: " + name)


def origins(overlay):
    imported = {name[:-3]: overlay / name for name in POST}
    imported.update({m: ROOT.joinpath(*m.split(".")).with_suffix(".py") for m in BASE_HELPERS})
    for name, path in imported.items():
        require(Path(import_module(name).__file__).resolve(strict=True) == path,
                "wrong module origin: " + name)


def status():
    return subprocess.check_output(["git", "--no-optional-locks", "status", "--porcelain=v1", "-z",
                                    "--untracked-files=all"], cwd=ROOT)


def main():
    if os.name != "nt":
        raise SystemExit("NOT RUN: native Windows required")
    require(len(sys.argv) == 1 and sys.flags.isolated and sys.flags.no_site
            and sys.dont_write_bytecode, "invoke with -I -S -B and no inputs")
    temp = Path(gettempdir()).resolve(strict=True)
    require(temp == Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
            and not temp.is_relative_to(ROOT), "disposable runner temp required")
    before = status()
    try:
        with TemporaryDirectory(prefix="pa-ntfs-source-", dir=temp) as scratch:
            overlay = Path(scratch).resolve(strict=True)
            stage(overlay)
            sys.path[:0] = [str(overlay), str(ROOT)]
            try:
                origins(overlay)
                runpy.run_path(str(overlay / "paired.py"), run_name="__main__")
            finally:
                del sys.path[:2]
    finally:
        require(status() == before, "scratch test altered the checked-out tree")


if __name__ == "__main__":
    main()
