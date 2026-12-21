"""Dormant, device-free XCTest runner check for one separately reviewed hosted push.

Only the exact, separately reviewed one-shot workflow may call this library.
There is no CLI. The probe does not use a browser, network, TLS, or accounts.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import signal
import stat
import subprocess
from tempfile import TemporaryDirectory


_ROOT = Path(__file__).resolve().parents[2]
_DEV = "/Applications/Xcode_26.4.1.app/Contents/Developer"
_REPO = "timi233/dottttt"
_REF = "refs/heads/feat/dot-benchmark"
_FLOW = ".github/workflows/ios-xctest-foreground-once.yml"
_JOB = "ios_xctest_foreground_once"
_TITLE = "Probe one disposable iOS XCTest foreground fixture"
_APPROVED_PARENT = "0fc73af9a9567bb29d853db1cca1ea4360e83f28"
_ALLOWED_ADDITIONS = frozenset((
    _FLOW,
    "evidence/mobile/ios_xctest_foreground_probe.py",
    "evidence/mobile/test_ios_xctest_foreground_probe.py",
    "evidence/mobile/ios_xctest_foreground/Harness.swift",
    "evidence/mobile/ios_xctest_foreground/README.md",
    "evidence/mobile/ios_xctest_foreground/RunnerUITests.swift",
))
_XCRUN = "/usr/bin/xcrun"
_XCODEBUILD = _DEV + "/usr/bin/xcodebuild"
_SWIFT = _DEV + "/Toolchains/XcodeDefault.xctoolchain/usr/bin/swift"
_SWIFTC = _DEV + "/Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc"
_SIM = (_XCRUN, "simctl")
_KIND = "com.apple.CoreSimulator.SimDeviceType.iPhone-17"
_RUNTIME = "com.apple.CoreSimulator.SimRuntime.iOS-26-4"
_NAME = "Disposable Personal Agent XCTest Foreground"
_SHA = re.compile("[a-f0-9]{40}")
_IMAGE = re.compile(r"[0-9]{8}\.[0-9]{4,6}(?:\.[0-9]{1,4})?")
_SWIFT_VERSION = re.compile(r"\bApple Swift version ([0-9]+\.[0-9]+(?:\.[0-9]+)?)(?:\s|$)")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_BOUND = 1024 * 1024
_TEMPLATES = {
    "project.pbxproj": "300371d9dbdb4140227cae0a3a17929bab3560def46ac98b24bfe27f8808e761",
    "xcshareddata/xcschemes/SafariProbe.xcscheme": "ea54bc43f74b2a85e21e408952e151f48ff5a6b09c00368308faff0db1f82234",
}
_CASE = re.compile(
    r"Test Case '-\[(?:RunnerUITests\.)?RunnerUITests testForegroundFixture\]' "
    r"(started\.|passed \([0-9]{1,6}(?:\.[0-9]{1,6})? seconds?\)\.)"
)
_MARK = "PA_XCTEST_FOREGROUND:"
_EXPECTED = ("entry", "foreground", "visible")


def _call(*args, seconds):
    return subprocess.run(args, cwd=_ROOT, stdin=subprocess.DEVNULL, check=True,
                          capture_output=True, text=True, timeout=seconds).stdout.strip()


def _event(approved_commit, approved_parent):
    folder = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    path = Path(os.environ["GITHUB_EVENT_PATH"]).resolve(strict=True)
    info = path.stat()
    if not path.is_relative_to(folder) or not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= _BOUND:
        raise ValueError("unavailable event")
    with path.open("rb") as event:
        content = event.read(_BOUND + 1)
    if len(content) > _BOUND:
        raise ValueError("event too large")
    body = json.loads(content)
    repo, head, commits = body["repository"], body["head_commit"], body["commits"]
    if (body["ref"] != _REF or body["before"] != approved_parent or body["after"] != approved_commit
            or any(body[key] is not False for key in ("created", "deleted", "forced"))
            or repo["full_name"] != _REPO or repo["private"] is not False
            or repo["default_branch"] != "main"
            or not isinstance(commits, list) or len(commits) != 1):
        raise ValueError("not exact one-time push")
    for item in (head, commits[0]):
        if item["id"] != approved_commit or item["message"] != _TITLE:
            raise ValueError("not explicit one-time title")


def _guard(approved_commit, approved_parent):
    required = {
        "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_REPOSITORY": _REPO, "GITHUB_EVENT_NAME": "push", "GITHUB_REF": _REF,
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_JOB": _JOB, "RUNNER_OS": "macOS",
        "RUNNER_ARCH": "ARM64", "DEVELOPER_DIR": _DEV, "GITHUB_SHA": approved_commit,
        "GITHUB_WORKFLOW_REF": f"{_REPO}/{_FLOW}@{_REF}",
    }
    if (any(type(v) is not str or not _SHA.fullmatch(v) for v in (approved_commit, approved_parent))
            or approved_parent != _APPROVED_PARENT or approved_commit == approved_parent
            or any(os.environ.get(k) != v for k, v in required.items())
            or platform.system() != "Darwin" or platform.machine() != "arm64"
            or not os.environ.get("GITHUB_WORKSPACE")
            or Path(os.environ["GITHUB_WORKSPACE"]).resolve() != _ROOT):
        raise RuntimeError("ineligible hosted run")
    _event(approved_commit, approved_parent)
    raw = _call("git", "cat-file", "commit", "HEAD", seconds=15)
    headers = raw.partition("\n\n")[0].splitlines()
    if (tuple(row for row in headers if row.startswith("parent ")) != ("parent " + approved_parent,)
            or raw.partition("\n\n")[2] != _TITLE
            or _call("git", "rev-parse", "--verify", "HEAD", seconds=15) != approved_commit
            or _call("git", "status", "--porcelain=v1", "--untracked-files=normal", seconds=15)):
        raise RuntimeError("exact checkout not confirmed")
    delta = _call("git", "diff-tree", "--no-commit-id", "--name-status", "--no-renames", "-r",
                  "HEAD", seconds=15).splitlines()
    if len(delta) != len(_ALLOWED_ADDITIONS) or set(delta) != {"A\t" + path for path in _ALLOWED_ADDITIONS}:
        raise ValueError("only the reviewed new files are accepted")


def _inside_bundle(executable):
    root = Path(_DEV).resolve(strict=True)
    actual = Path(executable).resolve(strict=True)
    return actual.is_relative_to(root) and actual.is_file() and os.access(actual, os.X_OK)


def _provenance():
    image = os.environ.get("ImageVersion", "")
    if (not _IMAGE.fullmatch(image)
            or not re.fullmatch(r"26(?:\.[0-9]+)+", _call("/usr/bin/sw_vers", "-productVersion", seconds=15))):
        raise RuntimeError("standard macOS 26 image not confirmed")
    for name, expected in (("xcodebuild", _XCODEBUILD), ("swift", _SWIFT), ("swiftc", _SWIFTC)):
        resolved = _call(_XCRUN, "--find", name, seconds=15)
        if resolved != expected or not _inside_bundle(resolved):
            raise RuntimeError("fixed executable provenance unavailable")
    simctl = _call(_XCRUN, "--find", "simctl", seconds=15)
    if not simctl.startswith(_DEV + "/") or not _inside_bundle(simctl):
        raise RuntimeError("preinstalled simulator control unavailable")
    if (_call(_XCODEBUILD, "-version", seconds=15) != "Xcode 26.4.1\nBuild version 17E202"
            or _call(_XCRUN, "--sdk", "iphonesimulator", "--show-sdk-version", seconds=15) != "26.4"):
        raise RuntimeError("pinned Xcode and SDK not confirmed")
    releases = [_SWIFT_VERSION.search(_call(binary, "--version", seconds=15))
                for binary in (_SWIFT, _SWIFTC)]
    if not releases[0] or not releases[1] or releases[0][1] != releases[1][1]:
        raise RuntimeError("bundled Swift compiler not confirmed")
    # These paths are fixed public image paths, and are included only after
    # checking the exact observed executable locations and local versions.
    return {"image_version": image, "xcodebuild": _XCODEBUILD, "xcode_build": "17E202",
            "sdk": "26.4", "swift": _SWIFT, "swiftc": _SWIFTC, "swift_version": releases[0][1]}


def _devices(inventory, *, precreate):
    if not isinstance(inventory["devices"], dict):
        raise ValueError("invalid inventory")
    result = set()
    for group in inventory["devices"].values():
        if not isinstance(group, list):
            raise ValueError("invalid inventory")
        for row in group:
            value = row["udid"]
            if not _UUID.fullmatch(value) or value.upper() in result or (precreate and row["name"] == _NAME):
                raise ValueError("ambiguous inventory")
            result.add(value.upper())
    return result


def _inventory():
    data = json.loads(_call(*_SIM, "list", "-j", seconds=30))
    kinds = [item for item in data["devicetypes"]
             if (item.get("name"), item.get("identifier")) == ("iPhone 17", _KIND)]
    runtimes = [item for item in data["runtimes"]
                if (item.get("name"), item.get("identifier"), item.get("version")) == ("iOS 26.4", _RUNTIME, "26.4.1")
                and item.get("isAvailable") is True]
    if len(kinds) != 1 or len(runtimes) != 1:
        raise ValueError("required installed runtime not unique")
    return _devices(data, precreate=True)


def _stage_project(folder):
    here = Path(__file__).resolve().parent
    template = here / "ios_safari/SafariProbe.xcodeproj"
    project = folder / "RunnerProbe.xcodeproj"
    for name, pinned in _TEMPLATES.items():
        data = (template / name).read_bytes()
        if sha256(data).hexdigest() != pinned:
            raise ValueError("unexpected project scaffold")
        dest = project / name.replace("SafariProbe", "RunnerProbe")
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Only these two build metadata files are borrowed. The archived
        # browser Swift files and runtime code are never copied or referenced.
        dest.write_bytes(data.replace(b"SafariProbe", b"RunnerProbe")
                         .replace(b"SafariUITests", b"RunnerUITests")
                         .replace(b"org.example.ProbeHarness", b"org.example.RunnerForegroundHarness"))
    for name in ("Harness.swift", "RunnerUITests.swift"):
        (folder / name).write_bytes((here / "ios_xctest_foreground" / name).read_bytes())
    return project


def _case_evidence(text):
    case_started = active = passed = unexpected = False
    marks = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("Test Case "):
            match = _CASE.fullmatch(line)
            if match is not None and match[1] == "started." and not case_started and not unexpected:
                active = case_started = True
            elif match is not None and match[1].startswith("passed ") and active:
                active = False
                passed = True
            else:
                active = False
                unexpected = True
        elif line.startswith("Test Suite ") and active:
            active = False
            unexpected = True
        elif line.startswith(_MARK):
            marker = line[len(_MARK):]
            if not active or len(marks) >= len(_EXPECTED) or marker != _EXPECTED[len(marks)]:
                unexpected = True
            else:
                marks.append(marker)
    return {"case_started": case_started, "entered": bool(marks),
            "foreground": len(marks) >= 2, "visible": len(marks) == 3,
            "case_passed": passed, "scope_valid": not unexpected}


def _xcode(project, owned, *, test):
    if type(owned) is not str or not _UUID.fullmatch(owned) or owned.upper() != owned or project.name != "RunnerProbe.xcodeproj":
        raise ValueError("expected the fixed synthetic project and an explicit owned simulator")
    args = (_XCODEBUILD, "-project", str(project), "-scheme", "RunnerProbe",
            "-destination", "platform=iOS Simulator,id=" + owned,
            "-derivedDataPath", str(project.parent / "DerivedData"),
            "-disableAutomaticPackageResolution", "-skipPackageUpdates", "-parallel-testing-enabled", "NO")
    args += (("-only-testing:RunnerUITests/RunnerUITests/testForegroundFixture", "test-without-building")
             if test else ("build-for-testing",))
    # Xcode stdout can contain identifiers and local file names. Retain it
    # only in scratch and return only counts/booleans from the selected test.
    with TemporaryDirectory(prefix="pa-private-xctest-output-", dir=project.parent) as tmp:
        with (Path(tmp) / "xcode.stdout").open("w+b") as output:
            process = subprocess.Popen(args, cwd=project.parent, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                status = "ok" if process.wait(timeout=120 if test else 180) == 0 else "child_exit"
            except subprocess.TimeoutExpired:
                status = "deadline"
            finally:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=10)
            if not test:
                return {"status": status}
            output.seek(0)
            content = output.read(_BOUND + 1)
    if len(content) > _BOUND:
        return {"status": "evidence_too_large"}
    return {"status": status, **_case_evidence(content.decode("utf-8", errors="replace"))}


def run(approved_commit, approved_parent):
    """No UUID, runtime, URL, test selection or command override is accepted."""
    result = {"stage": "guard", "toolchain": None, "created": False, "build": None, "boot_ready": False,
              "test": None, "shutdown": None, "delete": None, "deleted_absent": None,
              "verified_runner_fixture": False}
    owned = None
    boot_attempted = False
    try:
        _guard(approved_commit, approved_parent)
        result["stage"] = "toolchain"
        result["toolchain"] = _provenance()
        with TemporaryDirectory(prefix="pa-ios-xctest-foreground-") as scratch:
            result["stage"] = "project"
            project = _stage_project(Path(scratch))
            result["stage"] = "inventory"
            existing = _inventory()
            result["stage"] = "create"
            receipt = _call(*_SIM, "create", _NAME, _KIND, _RUNTIME, seconds=60)
            if not _UUID.fullmatch(receipt) or receipt.upper() in existing:
                raise ValueError("no ownership of a new simulator")
            owned = receipt.upper()
            result["created"] = True
            result["stage"] = "build"
            result["build"] = _xcode(project, owned, test=False)["status"]
            if result["build"] != "ok":
                return result
            result["stage"] = "boot"
            boot_attempted = True
            _call(*_SIM, "boot", owned, seconds=60)
            result["stage"] = "bootstatus"
            _call(*_SIM, "bootstatus", owned, "-b", seconds=150)
            result["boot_ready"] = True
            result["stage"] = "test"
            result["test"] = _xcode(project, owned, test=True)
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        return result
    finally:
        if owned is not None:
            try:
                if boot_attempted:
                    _call(*_SIM, "shutdown", owned, seconds=40)
                    result["shutdown"] = True
            except (OSError, subprocess.SubprocessError):
                result["shutdown"] = False
            finally:
                try:
                    _call(*_SIM, "delete", owned, seconds=40)
                    result["delete"] = True
                except (OSError, subprocess.SubprocessError):
                    result["delete"] = False
                if result["delete"] is True:
                    try:
                        remaining = json.loads(_call(*_SIM, "list", "devices", "-j", seconds=20))
                        remaining_ids = _devices(remaining, precreate=False)
                        result["deleted_absent"] = owned not in remaining_ids and existing <= remaining_ids
                    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
                        result["deleted_absent"] = False
    expected = {"status": "ok", "case_started": True, "entered": True, "foreground": True,
                "visible": True, "case_passed": True, "scope_valid": True}
    result["verified_runner_fixture"] = (
        result["build"] == "ok" and result["boot_ready"] is True and result["test"] == expected
        and all(result[name] is True for name in ("shutdown", "delete", "deleted_absent"))
    )
    if result["verified_runner_fixture"]:
        result["stage"] = "verified_runner_fixture_only"
    return result
