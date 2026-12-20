"""Dormant installed baseline using the genuine disposable Windows Server profile.

Run only in the dedicated GitHub-hosted job documented under evidence/desktop.
Not a Windows client, unprivileged user, private custody, phone or release gate.
"""
from contextlib import ExitStack, closing, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
from uuid import uuid4

from evidence.desktop import windows_target_preflight as preflight
from mobile_windows_app_preflight import _AppNative, _reviewed_path
from mobile_windows_private_acl import _INVALID_HANDLE, _local_shape
from mobile_windows_private_workspace import _known_local_data
from windows import installer_identity, windows_smoke as smoke


_PORT = 8765
_JOB = "native_profile_installer_baseline"
_REPO = "timi233/dottttt"
_REF = "refs/heads/feat/dot-benchmark"
_PARENT = "581e2b0367d775a59c0bf69dca5687b08ffe8c20"
_WORKFLOW = ".github/workflows/native-profile-baseline-once-581e2b0.yml"
_OPT_IN = "Run native-profile installer baseline once"
_ALLOWED_DELTA = frozenset((
    _WORKFLOW, "windows/native_profile_installer_baseline.py",
    "windows/test_native_profile_installer_baseline.py",
    "evidence/desktop/ORDINARY_INSTALLER_NATIVE_PROFILE_ADMISSIBILITY.md",
))
_FLAGS = ("/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART")
_INHERITED_OS = (
    "SystemRoot", "WINDIR", "SystemDrive", "PATH", "ComSpec",
    "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN",
    "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "ProgramData", "ALLUSERSPROFILE",
    "PUBLIC", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432",
)


class Refusal(ValueError):
    """Only fixed redacted result codes are shown by main."""


@dataclass(frozen=True, repr=False)
class _Profile:
    local: Path
    programs: Path
    home: Path

    @property
    def vendor(self):
        return self.local / "Dottttt"

    @property
    def installed(self):
        return self.local / "Programs" / "Dottttt"

    @property
    def group(self):
        return self.programs / "Dottttt"


def _matching_push(payload, commit):
    if not isinstance(payload, dict) or not re.fullmatch("[a-f0-9]{40}", commit) or commit == _PARENT:
        return False
    if (payload.get("ref") != _REF or payload.get("before") != _PARENT or payload.get("after") != commit
            or any(payload.get(field) is not False for field in ("created", "deleted", "forced"))):
        return False
    repository, head, commits = (payload.get(key) for key in ("repository", "head_commit", "commits"))
    if (not isinstance(repository, dict) or repository.get("full_name") != _REPO
            or repository.get("default_branch") != "main"
            or not isinstance(head, dict) or head.get("id") != commit
            or not isinstance(commits, list) or len(commits) != 1
            or not isinstance(commits[0], dict) or commits[0].get("id") != commit):
        return False
    message = head.get("message")
    return (isinstance(message, str) and message.splitlines()[:1] == [_OPT_IN]
            and commits[0].get("message") == message)


def _check_opt_in(commit):
    if (os.environ.get("GITHUB_RUN_ATTEMPT") != "1" or os.environ.get("GITHUB_EVENT_NAME") != "push"
            or os.environ.get("GITHUB_WORKFLOW_REF") != f"{_REPO}/{_WORKFLOW}@{_REF}"):
        raise Refusal("blocked_one_time_context")
    path = preflight.fixed_windows_path(os.environ.get("GITHUB_EVENT_PATH", ""))
    runner_temp = preflight.fixed_windows_path(os.environ.get("RUNNER_TEMP", ""))
    if not path.is_relative_to(runner_temp):
        raise Refusal("blocked_one_time_event_file")
    info = preflight.safe_paths(path)
    if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 1024 * 1024:
        raise Refusal("blocked_one_time_event_file")
    if not _matching_push(json.loads(path.read_bytes()), commit):
        raise Refusal("blocked_one_time_event")


def _checkout_state(commit):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=installer_identity.ROOT,
                                       text=True, stderr=subprocess.DEVNULL, timeout=15)

    if (git("rev-list", "--parents", "-n", "1", "HEAD").split() != [commit, _PARENT]
            or git("show", "-s", "--format=%s", "HEAD").splitlines() != [_OPT_IN]):
        raise Refusal("blocked_checkout")
    delta = git("diff", "--name-only", "--no-renames", _PARENT, commit).splitlines()
    if len(delta) != len(_ALLOWED_DELTA) or set(delta) != _ALLOWED_DELTA:
        raise Refusal("blocked_one_time_diff")
    if git("status", "--porcelain=v1", "--untracked-files=normal"):
        raise Refusal("blocked_checkout")


def _admit(commit):
    if (sys.flags.optimize or os.name != "nt" or platform.machine().lower() not in ("amd64", "x86_64")
            or not re.fullmatch("[a-f0-9]{40}", commit)):
        raise Refusal("blocked_host_or_revision")
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", "GITHUB_JOB": _JOB,
                "GITHUB_REPOSITORY": _REPO, "GITHUB_REF": _REF, "GITHUB_SHA": commit,
                "GITHUB_EVENT_NAME": "push"}
    if any(os.environ.get(k) != v for k, v in required.items()):
        raise Refusal("blocked_dedicated_runner")
    version = sys.getwindowsversion()
    if version.product_type != 3 or version.build != 26100:
        raise Refusal("blocked_server_image")
    if Path(os.environ.get("GITHUB_WORKSPACE", "")) != installer_identity.ROOT:
        raise Refusal("blocked_checkout")
    _check_opt_in(commit)
    _checkout_state(commit)


def _actual_profile(native):
    known = _known_local_data()
    if known != os.environ.get("LOCALAPPDATA"):
        raise Refusal("blocked_profile_mismatch")
    local = preflight.fixed_windows_path(known)
    programs = preflight.known_folder(preflight.PROGRAMS_ID)
    home = preflight.fixed_windows_path(os.environ.get("USERPROFILE", ""))
    if not local.is_relative_to(home) or not programs.is_relative_to(home):
        raise Refusal("blocked_profile_mismatch")
    for path in (home, local, programs):
        drive, _ = _local_shape(str(path))
        if not native.fixed_ntfs(drive) or not preflight.local_directory(path):
            raise Refusal("blocked_profile_filesystem")
    return _Profile(local, programs, home)


def _require_unoccupied(profile):
    for path in (profile.vendor, profile.installed, profile.group):
        if preflight.is_present(path):
            raise Refusal("blocked_existing_target")
    if preflight.any_registration():
        raise Refusal("blocked_existing_target")
    if preflight.port_collision(_PORT) != "no_overlap_observed":
        raise Refusal("blocked_default_port")


def _same_profile(profile, native):
    if _actual_profile(native) != profile:
        raise Refusal("blocked_profile_mismatch")


def _child_env():
    # Preserve the genuine profile/environment. Do not inherit CI secrets,
    # provider keys, application opt-ins, PYTHONPATH or repository tokens.
    env = {name: os.environ[name] for name in _INHERITED_OS if name in os.environ}
    env["PATH"] = str(preflight.fixed_windows_path(env["SystemRoot"]) / "System32")
    return env


def _identity(pid, native):
    """Only own processes are passed in; never print SID or session ID."""
    w = wintypes
    bind = preflight._api
    close = bind("kernel32", "CloseHandle", w.BOOL, w.HANDLE)
    open_proc = bind("kernel32", "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    get_session = bind("kernel32", "ProcessIdToSessionId", w.BOOL, w.DWORD, ctypes.POINTER(w.DWORD))
    open_token = bind("advapi32", "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    get_token = bind("advapi32", "GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int,
                     ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD))
    session = w.DWORD()
    if not get_session(pid, ctypes.byref(session)) or not session.value:
        raise Refusal("blocked_session")
    process = open_proc(0x1000, False, pid)  # Query limited information, not write/control.
    if not process:
        raise Refusal("blocked_process_identity")
    with ExitStack() as handles:
        handles.callback(close, process)
        token = w.HANDLE()
        if not open_token(process, 8, ctypes.byref(token)):
            raise Refusal("blocked_process_identity")
        handles.callback(close, token)
        needed = w.DWORD()
        get_token(token, 1, None, 0, ctypes.byref(needed))  # TokenUser
        if not ctypes.sizeof(ctypes.c_void_p) <= needed.value <= 4096:
            raise Refusal("blocked_process_identity")
        user = ctypes.create_string_buffer(needed.value)
        if not get_token(token, 1, user, len(user), ctypes.byref(needed)):
            raise Refusal("blocked_process_identity")
        sid = native._canonical_sid(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0])
        elevated = w.DWORD()
        if not get_token(token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(needed)):
            raise Refusal("blocked_process_identity")
        return sid, session.value, bool(elevated.value)


@contextmanager
def _pinned_candidate(commit, expected, native):
    root = installer_identity.ROOT
    installer_identity.candidate(root, commit, expected=expected)
    artifact = root / "windows-output" / ("qa-" + commit) / installer_identity.EXE
    # Do not hash/execute through a redirected ancestry. Win32 read-sharing
    # pins the exact staged object through the outer installer process exit.
    preflight.safe_paths(artifact)
    drive, _ = _local_shape(str(artifact))
    if not native.fixed_ntfs(drive):
        raise Refusal("blocked_artifact_disk")
    handle = native._open(str(artifact), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle in (None, _INVALID_HANDLE):
        raise Refusal("blocked_artifact_hold")
    try:
        _reviewed_path(native, handle, str(artifact), directory=False)
        match, size = preflight.installer_digest_status(artifact, expected)
        if match != "match":
            raise Refusal("blocked_artifact_digest")
        yield artifact, size
    finally:
        if not native.close(handle):
            raise Refusal("blocked_artifact_release")


@contextmanager
def _own(argv, env, cwd):
    # No shell or target selection. Cleanup only the process returned by
    # this launch, never a name, existing service, profile or descendant tree.
    process = subprocess.Popen([str(item) for item in argv], env=env, cwd=cwd,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, close_fds=True)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=15)


def _run_setup(artifact, profile, expected_identity, native, env):
    with _own((artifact, *_FLAGS), env, profile.home) as setup:
        if _identity(setup.pid, native) != expected_identity:
            raise Refusal("blocked_setup_identity")
        if setup.wait(timeout=120) != 0:
            raise Refusal("blocked_setup_exit")
    _same_profile(profile, native)
    if preflight.is_present(profile.vendor):
        raise Refusal("blocked_setup_created_data")


def _installed_target(profile, env):
    app = profile.installed / "Dottttt.exe"
    link = profile.group / "Dottttt.lnk"
    for path in (app, link):
        if not stat.S_ISREG(preflight.safe_paths(path).st_mode):
            raise Refusal("blocked_default_install")
    import winreg
    # No target-specific per-machine uninstall entry may be created.
    user_registered = False
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        for hive, blocked in ((winreg.HKEY_LOCAL_MACHINE, True), (winreg.HKEY_CURRENT_USER, False)):
            try:
                with winreg.OpenKey(hive, preflight.UNINSTALL_KEY, access=winreg.KEY_READ | view):
                    if blocked:
                        raise Refusal("blocked_machine_registration")
                    user_registered = True
            except FileNotFoundError:
                pass
    if not user_registered:
        raise Refusal("blocked_registration")
    # Inspect the default shortcut without saving/altering it. Launch its
    # exact verified no-argument target directly below to own the process.
    powershell = Path(env["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    check = (
        "$ErrorActionPreference='Stop'; "
        "$l=(New-Object -ComObject WScript.Shell).CreateShortcut($env:DOT_QA_LINK); "
        "if ($l.TargetPath -cne $env:DOT_QA_TARGET -or $l.Arguments -ne '') { exit 1 }; exit 0"
    )
    subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", check],
                   env={**env, "DOT_QA_LINK": str(link), "DOT_QA_TARGET": str(app)},
                   cwd=profile.home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True, timeout=20)
    return app


def _thread(title):
    with closing(http.client.HTTPConnection("127.0.0.1", _PORT, timeout=3)) as conn:
        body = json.dumps({"title": title})
        conn.request("POST", "/api/assistant/threads", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        item = json.loads(response.read(65537))
        if not (response.status in (200, 201) and item.get("title") == title
                and re.fullmatch("[a-f0-9]{32}", item.get("id", ""))):
            raise Refusal("blocked_synthetic_thread")
        return item["id"]


def _cycle(app, profile, native, identity, env, title, prior=None):
    _same_profile(profile, native)
    if preflight.port_collision(_PORT) != "no_overlap_observed":
        raise Refusal("blocked_default_port")
    with _own((app,), env, profile.home) as process:
        if _identity(process.pid, native) != identity:
            raise Refusal("blocked_desktop_identity")
        smoke.until(lambda: smoke.window(process.pid, "Dottttt · 个人助手"), "native baseline window")
        smoke.verify_only_ordinary_listener(process.pid, _PORT)
        state = smoke.api(_PORT)
        if not isinstance(state, dict) or state.get("model_enabled") is not False:
            raise Refusal("blocked_ordinary_offline_state")
        if prior is None:
            if state.get("threads") != []:
                raise Refusal("blocked_unexpected_history")
            prior = _thread(title)
        elif [r.get("id") for r in state.get("threads", []) if r.get("title") == title] != [prior]:
            raise Refusal("blocked_original_thread")
        smoke.close_owned_window(process.pid, "Dottttt · 个人助手")
        smoke.close_owned_window(process.pid, "Dottttt · 本机服务")
        if process.wait(timeout=25) != 0:
            raise Refusal("blocked_clean_exit")
    if preflight.port_collision(_PORT) != "no_overlap_observed":
        raise Refusal("blocked_listener_drain")
    return prior


def _profile_admit(commit):
    _admit(commit)
    native = _AppNative()
    profile = _actual_profile(native)
    _require_unoccupied(profile)
    identity = _identity(os.getpid(), native)
    if not identity[2]:
        raise Refusal("blocked_not_baseline_admin")
    return native, profile, identity


def run(commit, expected):
    native, profile, identity = _profile_admit(commit)
    env = _child_env()
    with _pinned_candidate(commit, expected, native) as (artifact, size):
        temp = preflight.fixed_windows_path(env["TEMP"])
        if (not native.fixed_ntfs(_local_shape(str(temp))[0]) or not preflight.local_directory(temp)
                or min(shutil.disk_usage(path).free for path in (profile.local, temp))
                    < max(preflight.MIN_FREE, size * 4)):
            raise Refusal("blocked_disk_space")
        _same_profile(profile, native)
        _require_unoccupied(profile)
        _run_setup(artifact, profile, identity, native, env)
    app = _installed_target(profile, env)
    if preflight.is_present(profile.vendor):
        raise Refusal("blocked_setup_created_data")
    title = "Synthetic native profile baseline " + uuid4().hex
    first = _cycle(app, profile, native, identity, env, title)
    _cycle(app, profile, native, identity, env, title, prior=first)
    # The job VM's teardown disposes this isolated profile, not this code.
    return "native_profile_installer_baseline"


def main(argv=None):
    parser = preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expected-sha256")
    mode.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if sys.flags.optimize or (not args.preflight_only
                                  and not re.fullmatch("[a-f0-9]{64}", args.expected_sha256)):
            raise Refusal("blocked_arguments")
        if args.preflight_only:
            _profile_admit(args.commit)
            print('{"result":"native_profile_preflight_only","installed":false}')
            return 0
        result = run(args.commit, args.expected_sha256)
    except Refusal as exc:
        print(json.dumps({"result": str(exc)}))
        return 2
    except Exception:
        # Keep raw paths, registry data, native errors and argv out of CI logs.
        print('{"result":"blocked_native_baseline"}')
        return 2
    print(json.dumps({"result": result, "standard_user": False, "private_custody": False,
                      "phone": False, "release_ready": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
