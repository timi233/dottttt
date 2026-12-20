"""Dormant installed baseline using the genuine disposable Windows Server profile.

Run only in the dedicated GitHub-hosted job documented under evidence/desktop.
Not a Windows client, unprivileged user, private custody, phone or release gate.
"""
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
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
from windows import installer_identity, native_profile_listener_drain as drain, windows_smoke as smoke


_PORT = 8765
# This single reviewed transition exercises the corrected listener drain evidence.
# Older run inputs remain inspectable at their archived commits; do not rerun them.
_JOB = "native_profile_installer_after_drain"
_REPO = "timi233/dottttt"
_REF = "refs/heads/feat/dot-benchmark"
_PARENT = "243b668b70ef7caed5c27d67ef38c6f58ddbcce3"
_WORKFLOW = ".github/workflows/native-profile-drain-once-243b668.yml"
_OPT_IN = "Run native-profile installer after listener drain fix once"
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


# Trace only fixed observations. Never include a path, a native error, process
# identity, shell output, or an HTTP payload in a diagnostic line.
_BASE_PHASES = frozenset(("arguments", "runner_admission", "profile_resolution", "profile_conflicts",
                          "profile_identity", "artifact_check", "preinstall_check", "setup_launch",
                          "setup_identity", "setup_wait", "setup_postcheck", "installed_paths",
                          "installed_registration", "shortcut", "prelaunch_pristine",
                          "reopen_prelaunch_drain", "baseline_complete"))
_CYCLE_PHASES = frozenset(f"{cycle}_{part}" for cycle in ("initial", "reopen")
                          for part in ("launch", "identity", "window", "local_service", "thread", "stop", "drain"))
_TEARDOWNS = frozenset(("setup", "initial", "reopen", "artifact"))
_FAILURE_KINDS = frozenset(("refused", "timeout", "child_command", "os_error", "assertion",
                            "http_error", "runtime_error", "unexpected"))
_DIAGNOSTIC = ContextVar("native_profile_diagnostic", default=None)
_REFUSALS = frozenset((
    "blocked_arguments", "blocked_artifact_digest",
    "blocked_artifact_disk", "blocked_artifact_hold",
    "blocked_artifact_release", "blocked_checkout",
    "blocked_clean_exit", "blocked_dedicated_runner",
    "blocked_default_install", "blocked_default_port",
    "blocked_desktop_identity", "blocked_disk_space",
    "blocked_existing_target", "blocked_host_or_revision",
    "blocked_listener_drain", "blocked_machine_registration",
    "blocked_not_baseline_admin", "blocked_one_time_context",
    "blocked_one_time_diff", "blocked_one_time_event",
    "blocked_one_time_event_file", "blocked_ordinary_offline_state",
    "blocked_original_thread", "blocked_process_identity",
    "blocked_profile_filesystem", "blocked_profile_mismatch",
    "blocked_registration", "blocked_server_image",
    "blocked_session", "blocked_setup_created_data",
    "blocked_setup_exit", "blocked_setup_identity",
    "blocked_shortcut_verification", "blocked_synthetic_thread", "blocked_unexpected_history",
))


class _Diagnostic:
    def __init__(self):
        self.phase = "arguments"
        self.teardown = None

    def mark(self, phase):
        if phase not in _BASE_PHASES and phase not in _CYCLE_PHASES:
            raise AssertionError("unknown native baseline phase")
        if phase in {"setup_launch", "initial_launch", "reopen_launch"}:
            self.teardown = None
        self.phase = phase
        print(json.dumps({"event": "native_baseline_phase", "phase": phase}), flush=True)

    def cleanup(self, owner, status, prior_failure=None):
        if (owner not in _TEARDOWNS or status not in {"attempted", "forced_exit", "failed"}
                or prior_failure is not None and prior_failure not in _FAILURE_KINDS):
            raise AssertionError("unknown native baseline teardown")
        self.teardown = {"scope": owner, "status": status}
        if prior_failure is not None:
            self.teardown["prior_failure_kind"] = prior_failure
        print(json.dumps({"event": "native_baseline_teardown", **self.teardown}), flush=True)

    def listener(self, result):
        if self.phase not in {"initial_drain", "reopen_prelaunch_drain", "reopen_drain"} or type(result) is not drain.Result:
            raise AssertionError("unknown listener drain observation")
        print(json.dumps({"event": "native_baseline_listener_drain", "phase": self.phase, "outcome": result.value}),
              flush=True)

    def reject(self, error):
        result = "blocked_native_baseline"
        if (type(error) is Refusal and len(error.args) == 1 and type(error.args[0]) is str
                and error.args[0] in _REFUSALS):
            result = error.args[0]
        summary = {"result": result, "phase": self.phase, "failure_kind": _failure_kind(error)}
        if self.teardown is not None:
            summary["teardown"] = self.teardown
        print(json.dumps(summary), flush=True)


def _failure_kind(error):
    if isinstance(error, Refusal):
        return "refused"
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    if isinstance(error, subprocess.CalledProcessError):
        return "child_command"
    if isinstance(error, OSError):
        return "os_error"
    if isinstance(error, AssertionError):
        return "assertion"
    if isinstance(error, http.client.HTTPException):
        return "http_error"
    if isinstance(error, RuntimeError):
        return "runtime_error"
    return "unexpected"


def _phase(phase):
    trace = _DIAGNOSTIC.get()
    if trace is not None:
        trace.mark(phase)


def _teardown(scope, status, prior_failure=None):
    trace = _DIAGNOSTIC.get()
    if trace is not None and scope in _TEARDOWNS:
        trace.cleanup(scope, status, prior_failure)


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
    _phase("artifact_check")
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
        active = sys.exc_info()[1]
        try:
            if not native.close(handle):
                raise Refusal("blocked_artifact_release")
        except Exception:
            _teardown("artifact", "failed", _failure_kind(active) if active is not None else None)
            raise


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
        trace = _DIAGNOSTIC.get()
        owner = trace.phase.partition("_")[0] if trace is not None else None
        active = sys.exc_info()[1]
        prior_failure = _failure_kind(active) if active is not None else None
        try:
            alive = process.poll() is None
        except Exception:
            _teardown(owner, "failed", prior_failure)
            raise
        if alive:
            _teardown(owner, "attempted", prior_failure)
            try:
                process.terminate()
                process.wait(timeout=15)
            except Exception:
                _teardown(owner, "failed", prior_failure)
                raise
            _teardown(owner, "forced_exit", prior_failure)


def _run_setup(artifact, profile, expected_identity, native, env):
    _phase("setup_launch")
    with _own((artifact, *_FLAGS), env, profile.home) as setup:
        _phase("setup_identity")
        if _identity(setup.pid, native) != expected_identity:
            raise Refusal("blocked_setup_identity")
        _phase("setup_wait")
        if setup.wait(timeout=120) != 0:
            raise Refusal("blocked_setup_exit")
    _phase("setup_postcheck")
    _same_profile(profile, native)
    if preflight.is_present(profile.vendor):
        raise Refusal("blocked_setup_created_data")


def _installed_target(profile, env):
    _phase("installed_paths")
    app = profile.installed / "Dottttt.exe"
    link = profile.group / "Dottttt.lnk"
    for path in (app, link):
        if not stat.S_ISREG(preflight.safe_paths(path).st_mode):
            raise Refusal("blocked_default_install")
    _phase("installed_registration")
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
    _phase("shortcut")
    reader = installer_identity.ROOT / "windows" / "read_default_shortcut.py"
    result = subprocess.run([sys.executable, "-I", "-S", "-B", str(reader)],
                            env=env, cwd=profile.home, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=True, timeout=20)
    if result.returncode != 0:
        raise Refusal("blocked_shortcut_verification")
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


@dataclass(frozen=True, repr=False)
class _ExitedCycle:
    thread: str
    process: subprocess.Popen


def _require_drained(process):
    result = drain.after_exit(process, _PORT)
    trace = _DIAGNOSTIC.get()
    if trace is not None:
        trace.listener(result)
    if result not in drain._REBINDABLE:
        raise Refusal("blocked_listener_drain")


def _cycle(app, profile, native, identity, env, title, prior=None):
    cycle = "initial" if prior is None else "reopen"
    _phase("initial_launch" if prior is None else "reopen_prelaunch_drain")
    _same_profile(profile, native)
    if prior is None:
        if preflight.port_collision(_PORT) != "no_overlap_observed":
            raise Refusal("blocked_default_port")
    else:
        _require_drained(prior.process)
        _phase("reopen_launch")
    with _own((app,), env, profile.home) as process:
        _phase(cycle + "_identity")
        if _identity(process.pid, native) != identity:
            raise Refusal("blocked_desktop_identity")
        _phase(cycle + "_window")
        smoke.until(lambda: smoke.window(process.pid, "Dottttt · 个人助手"), "native baseline window")
        _phase(cycle + "_local_service")
        smoke.verify_only_ordinary_listener(process.pid, _PORT)
        state = smoke.api(_PORT)
        if not isinstance(state, dict) or state.get("model_enabled") is not False:
            raise Refusal("blocked_ordinary_offline_state")
        _phase(cycle + "_thread")
        if prior is None:
            if state.get("threads") != []:
                raise Refusal("blocked_unexpected_history")
            thread = _thread(title)
        else:
            thread = prior.thread
            if [r.get("id") for r in state.get("threads", []) if r.get("title") == title] != [thread]:
                raise Refusal("blocked_original_thread")
        _phase(cycle + "_stop")
        smoke.close_owned_window(process.pid, "Dottttt · 个人助手")
        smoke.close_owned_window(process.pid, "Dottttt · 本机服务")
        if process.wait(timeout=25) != 0:
            raise Refusal("blocked_clean_exit")
    _phase(cycle + "_drain")
    _require_drained(process)
    return _ExitedCycle(thread, process)


def _profile_admit(commit):
    _phase("runner_admission")
    _admit(commit)
    _phase("profile_resolution")
    native = _AppNative()
    profile = _actual_profile(native)
    _phase("profile_conflicts")
    _require_unoccupied(profile)
    _phase("profile_identity")
    identity = _identity(os.getpid(), native)
    if not identity[2]:
        raise Refusal("blocked_not_baseline_admin")
    return native, profile, identity


def run(commit, expected):
    native, profile, identity = _profile_admit(commit)
    env = _child_env()
    with _pinned_candidate(commit, expected, native) as (artifact, size):
        _phase("preinstall_check")
        temp = preflight.fixed_windows_path(env["TEMP"])
        if (not native.fixed_ntfs(_local_shape(str(temp))[0]) or not preflight.local_directory(temp)
                or min(shutil.disk_usage(path).free for path in (profile.local, temp))
                    < max(preflight.MIN_FREE, size * 4)):
            raise Refusal("blocked_disk_space")
        _same_profile(profile, native)
        _require_unoccupied(profile)
        _run_setup(artifact, profile, identity, native, env)
    app = _installed_target(profile, env)
    _phase("prelaunch_pristine")
    if preflight.is_present(profile.vendor):
        raise Refusal("blocked_setup_created_data")
    title = "Synthetic native profile baseline " + uuid4().hex
    first = _cycle(app, profile, native, identity, env, title)
    _cycle(app, profile, native, identity, env, title, prior=first)
    _phase("baseline_complete")
    # The job VM's teardown disposes this isolated profile, not this code.
    return "native_profile_installer_baseline"


def main(argv=None):
    parser = preflight.PrivateParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--commit", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expected-sha256")
    mode.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args(argv)
    trace = _Diagnostic()
    token = _DIAGNOSTIC.set(trace)
    try:
        if sys.flags.optimize or (not args.preflight_only
                                  and not re.fullmatch("[a-f0-9]{64}", args.expected_sha256)):
            raise Refusal("blocked_arguments")
        if args.preflight_only:
            _profile_admit(args.commit)
            print('{"result":"native_profile_preflight_only","installed":false}')
            return 0
        result = run(args.commit, args.expected_sha256)
    except Exception as exc:
        trace.reject(exc)
        return 2
    finally:
        _DIAGNOSTIC.reset(token)
    print(json.dumps({"result": result, "standard_user": False, "private_custody": False,
                      "phone": False, "release_ready": False}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
