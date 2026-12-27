"""Disposable Mac source fixture: genuine directory picker to an unconfirmed scope.

No ordinary file FD acquisition, content read/write, archive confirmation,
application inclusion, signing, release, or global desktop input.
"""
from contextlib import closing
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


class _NoGo(RuntimeError):
    pass


def _hosted():
    return (sys.platform == "darwin" and platform.machine() == "arm64"
            and os.getuid() != 0 and os.getuid() == os.geteuid()
            and all(os.environ.get(key) == value for key, value in (
                ("GITHUB_ACTIONS", "true"), ("RUNNER_OS", "macOS"),
                ("RUNNER_ENVIRONMENT", "github-hosted"),
                ("DOT_RUNNER_KIND", "github-hosted"),
            )))


def main():
    if not _hosted():
        return "NO-GO: disposable non-root hosted Apple silicon required"
    workspace = Path(__file__).resolve().parents[2]
    if Path(os.environ.get("GITHUB_WORKSPACE", "")).resolve() != workspace:
        return "NO-GO: exact source checkout required"
    sys.path.insert(0, str(workspace))
    from evidence.desktop.macos_archive_source_acceptance import _local_apfs
    from ordinary_native_text_owner import NativeWorkspacePin
    from test_macos_archive_candidate_e2e import _fixture_acl_clear

    temp = Path(os.environ.get("RUNNER_TEMP", ""))
    if not temp.is_absolute() or not temp.is_dir() or not _local_apfs(temp):
        return "NO-GO: local APFS fixture parent required"

    def run(*args, timeout=20, **kwargs):
        # Only local SDK/compiler and fixture children; paths, diagnostics
        # and actual modal URLs are captured, never included in logs.
        return subprocess.run(args, capture_output=True, timeout=timeout,
                              close_fds=True, **kwargs)

    def require(condition, message):
        if not condition:
            raise _NoGo(message)

    with TemporaryDirectory(dir=temp.resolve(strict=True), prefix="pa-aqua-panel.") as folder:
        root = Path(folder)
        _fixture_acl_clear(root)
        source = workspace / "evidence/desktop"
        chooser, broker = root / "aqua-panel", root / "scope-witness"
        compiler = ("/usr/bin/xcrun", "--sdk", "macosx", "clang", "-D_DARWIN_C_SOURCE",
                    "-Wall", "-Wextra", "-Werror")
        def require_compiled(receipt, stage):
            # Numeric line/column coordinates only, never SDK/checkout paths.
            locations = re.findall(rb"(?:macos_archive_aqua_panel\.m|macos_archive_picker_witness\.c):([0-9]{1,5}):([0-9]{1,5}): (?:fatal error|error|warning):", receipt.stderr)
            if receipt.returncode:
                summary = ",".join(f"{int(line)}:{int(column)}" for line, column in locations[:4])
                raise _NoGo(f"{stage} compile refused (rc={receipt.returncode}, lines={summary})")

        compiled = run(*compiler, "-fobjc-arc", "-fblocks", "-framework", "AppKit",
                       str(source / "macos_archive_aqua_panel.m"), "-o", str(chooser))
        require_compiled(compiled, "Aqua")
        compiled = run(*compiler, "-std=c11", str(source / "macos_archive_picker_witness.c"),
                       "-o", str(broker))
        require_compiled(compiled, "C scope")

        panel_home, panel_temp = root / "panel-home", root / "panel-temp"
        for directory in (panel_home, panel_temp):
            directory.mkdir(mode=0o700)
            _fixture_acl_clear(directory)
        panel_env = {key: os.environ[key] for key in ("GITHUB_ACTIONS", "RUNNER_OS",
                     "RUNNER_ENVIRONMENT", "RUNNER_TEMP", "DOT_RUNNER_KIND")}
        panel_env.update(HOME=str(panel_home), TMPDIR=str(panel_temp))

        anchor, outside = root / "anchor", root / "outside"
        selected, unrelated = anchor / "archives", outside / "other-directory"
        for directory in (anchor, selected, outside, unrelated):
            directory.mkdir(mode=0o700)
            _fixture_acl_clear(directory)
        # Exactly one visible directory in each panel parent. Hidden empty
        # synthetic DB is only for the independent, already held Pin.
        db = anchor / ".assistant.sqlite"
        db.touch(mode=0o600)
        _fixture_acl_clear(db)
        leaf = "selected-chat.json"

        def select(parent, action, chosen=None):
            response = run(str(chooser), str(parent), action, timeout=12,
                           stdin=subprocess.DEVNULL, pass_fds=(), env=panel_env)
            if response.returncode:
                # Fixed return code only, no AppKit/profile diagnostics.
                count = re.findall(rb"^PA_AQUA_NO_GO visible_modal_or_response posted=([0-2])$",
                                   response.stderr, re.MULTILINE)
                detail = f", posted={int(count[0])}" if len(count) == 1 else ""
                raise _NoGo(f"Aqua modal witness unavailable (rc={response.returncode}{detail})")
            if action == "cancel":
                require(response.stdout == b"PA_AQUA_CANCEL\n", "missing actual cancel response")
                return None
            # Independent expected fixture identity. NEVER substitute this
            # expected path for the value returned by the real panel.
            exact = b"PA_AQUA_SELECTED\n" + os.fsencode(chosen) + b"\n"
            require(response.stdout == exact, "actual selected directory did not match visible fixture")
            return os.fsdecode(response.stdout.splitlines()[1])

        def stamp(path):
            info = path.lstat()
            return (info.st_dev, info.st_ino, info.st_uid, info.st_mode,
                    info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        initial = {path: stamp(path) for path in (anchor, selected, outside, unrelated, db)}
        with closing(NativeWorkspacePin(db)) as pin:
            # No UI waits under archive_anchor_lease; the picker has neither
            # the anchor FD nor any write/reader helper. The ordinary Pin
            # remains alive and must still revalidate before the C child.
            require(select(anchor, "cancel") is None, "cancel must not produce a directory")
            print("Actual Aqua cancel: no scope", flush=True)

            hint = select(outside, "choose", unrelated)
            with pin.archive_anchor_lease() as (fd, original):
                expected = os.path.join(original, "archives")
                result = run(str(broker), str(fd), hint, leaf, expected, leaf,
                             input=b"n", timeout=8, pass_fds=(fd,), env=panel_env)
                require((result.returncode, result.stdout, result.stderr) == (10, b"", b""),
                        "unrelated actual chooser selection reached archive scope")
            print("Actual unrelated Aqua directory: refused before review", flush=True)

            hint = select(anchor, "choose", selected)
            with pin.archive_anchor_lease() as (fd, original):
                expected = os.path.join(original, "archives")
                result = run(str(broker), str(fd), hint, leaf, expected, leaf,
                             input=b"n", timeout=8, pass_fds=(fd,), env=panel_env)
                # Existing C witness only emits REVIEW after it has acquired
                # the independently checked private APFS directory FD, and
                # verified the scope remains unconfirmed. Explicitly refuse.
                require((result.returncode, result.stdout, result.stderr) == (11, b"REVIEW\n", b""),
                        "expected held directory review followed by refusal")
            require(pin.current(), "original owner Pin did not survive")
            require(db.read_bytes() == b"" and set(anchor.iterdir()) == {db, selected},
                    "fixture anchor changed")
            require(not any(selected.iterdir()) and not any(unrelated.iterdir()) and
                    all(stamp(path) == recorded for path, recorded in initial.items()),
                    "unexpected directory content or custody change")
            print("Actual selected Aqua directory: held APFS scope then refused before confirmation", flush=True)
    print("Directory UI acquisition source witness only; no existing-file FD, archive consent, or installed access.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        # Our _NoGo errors contain only fixed stage messages and a numeric
        # code. Do not echo OS error text or a command line with local labels.
        if type(exc) is _NoGo:
            print("NO-GO: " + str(exc), file=sys.stderr)
        else:
            print("NO-GO: native fixture could not complete", file=sys.stderr)
        sys.exit(1)
