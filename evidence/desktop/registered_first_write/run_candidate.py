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
# paired.py.in documents the experiment's historical origin. The exact
# reviewed inputs below supersede that historical checkout: only worker
# result processing, idle scans, HTTP and later store operations changed; startup, first DDL,
# the seams, and the NTFS witness itself did not. Never derive pins at run time.
PRE = {
    "assistant_store.py": "9993f641d986398707cc0834ae14d5cd1b7cc6d6",
    "server.py": "caadf42e93fcf654a881d06c84c6031d76b050d5",
}
POST = {
    "assistant_store.py": "e472be80799083cacd306d8948d038507c5a19b0",
    "server.py": "f03d7ecf1b66af196438a7d468a2eaae170c6722",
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
        ("seams.patch", "seams.patch", "65ab3fd00e3332d1baecde7cf85684e11047806ae4ab639e4a32c70c8d6e9192"),
        ("paired.py.in", "paired.py", "ea6fb993eafe9dcf7c1259b5225627923a9df7d75283228fbc060a7fdc3dddd8"),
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
