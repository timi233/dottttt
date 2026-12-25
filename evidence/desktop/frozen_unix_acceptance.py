"""Run a packaged Unix executable; no imports from the product checkout.

Usage: python -IB evidence/desktop/frozen_unix_acceptance.py /absolute/path/to/Dottttt
macOS needs an on-screen Aqua session. Linux needs a fresh loopback-only network
namespace (DOT_TEST_PARENT_NETNS names its parent), with a private loopback
X11 fixture (DISPLAY and XAUTHORITY; opt in via DOTTTTT_TEST_PRIVATE_X11=1).
Alternatively, opt in to stock Xvfb with DOTTTTT_TEST_PRIVATE_UNIX_X11=1,
a new mount namespace (DOT_TEST_PARENT_MNTNS names its parent), private
/tmp tmpfs and a local DISPLAY=:N. The fixture must not serve other apps.
Optional managed-Linux DOTTTTT_TEST_FONT_DIR selects an existing trusted
TTF fixture using a private fontconfig file. No real profile used.
"""
import argparse
from collections import deque
from contextlib import closing, contextmanager
import ctypes
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import select
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from xml.sax.saxutils import escape


BASE = "/api/assistant"
TITLE = "合成冻结包验收"
FIRST = "合成记录：本机窗口首次启动。"
SECOND = "Synthetic continuation in the same thread after restart."
WINDOW = "Dottttt"
LISTENER_BODY = {"fixture": "preexisting independent localhost listener"}


def require(value, message):
    if not value:
        raise RuntimeError(message)


def loopback_only_linux():
    parent = os.environ.get("DOT_TEST_PARENT_NETNS", "")
    interfaces = [line.split(":", 1)[0].strip()
                  for line in Path("/proc/self/net/dev").read_text().splitlines()[2:]]
    require(re.fullmatch(r"net:\[\d+\]", parent) and parent != os.readlink("/proc/self/ns/net")
            and interfaces == ["lo"] and not Path("/proc/self/net/route").read_text().splitlines()[1:]
            and all(line.split()[-1] == "lo" for line in Path("/proc/self/net/ipv6_route").read_text().splitlines()),
            "Linux acceptance requires a new loopback-only network namespace")


def run(args, env, *, timeout=8):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=timeout)


def isolated_environment(root):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "__CF_USER_TEXT_ENCODING")
           if key in os.environ}
    env.setdefault("PATH", os.defpath)
    for key, name in (("HOME", "home"), ("TMPDIR", "tmp"), ("XDG_CONFIG_HOME", "config"),
                      ("XDG_DATA_HOME", "data"), ("XDG_CACHE_HOME", "cache"),
                      ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "run")):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    return env


def verified_unix_display(number, env):
    parent = os.environ.get("DOT_TEST_PARENT_MNTNS", "")
    ns = os.readlink("/proc/self/ns/mnt")
    require(re.fullmatch(r"mnt:\[\d+\]", parent) and parent != ns,
            "UNIX-domain X11 requires a fresh private mount namespace")
    # Resolve the actual mount visible for /tmp, not a shadowed mount entry.
    fd = os.open("/tmp", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        match = re.search(r"^mnt_id:\s*(\d+)$", info, re.M)
        require(match, "cannot establish private /tmp mount ownership")
        mounts = [line.partition(" - ") for line in Path("/proc/self/mountinfo").read_text().splitlines()]
        require(any(left.split()[0] == match[1] and left.split()[4] == "/tmp"
                    and right.split()[0] == "tmpfs" for left, sep, right in mounts if sep),
                "UNIX-domain X11 needs a dedicated /tmp tmpfs")
    finally:
        os.close(fd)

    socket_dir = Path("/tmp/.X11-unix")
    socket_path = socket_dir / f"X{number}"
    lock_file = Path(f"/tmp/.X{number}-lock")
    require(stat.S_ISDIR(socket_dir.lstat().st_mode) and stat.S_ISSOCK(socket_path.lstat().st_mode)
            and socket_path.lstat().st_uid == os.geteuid(),
            "Xvfb's expected UNIX socket is not in the private /tmp")
    require({item.name for item in socket_dir.iterdir()} == {socket_path.name},
            "private fixture unexpectedly contains other display sockets")
    metadata = lock_file.lstat()
    require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.geteuid() and metadata.st_size < 32,
            "private Xvfb lock is not an owned regular file")
    value = lock_file.read_text(encoding="ascii").strip()
    require(re.fullmatch(r"[1-9][0-9]{0,8}", value), "invalid private Xvfb lock identity")
    proc = Path("/proc") / value
    require(proc.stat().st_uid == os.geteuid()
            and (proc / "comm").read_text().strip() == "Xvfb"
            and os.readlink(proc / "ns/mnt") == ns
            and os.readlink(proc / "ns/net") == os.readlink("/proc/self/ns/net"),
            "Xvfb must be owned by this fixture and share its private namespaces")
    sockets = Path("/proc/self/net/unix").read_text().splitlines()[1:]
    require(any(row.split()[-1] == str(socket_path) for row in sockets)
            and listeners(int(value), env, allow_empty=True) == [],
            "fixture Xvfb must have the expected UNIX-domain socket and no TCP listener")


def display(env):
    if sys.platform == "darwin":
        return env
    loopback_only_linux()
    address, auth = os.environ.get("DISPLAY", ""), os.environ.get("XAUTHORITY", "")
    unix_opt_in = os.environ.get("DOTTTTT_TEST_PRIVATE_UNIX_X11") == "1"
    tcp_opt_in = os.environ.get("DOTTTTT_TEST_PRIVATE_X11") == "1"
    match = re.fullmatch(r"(?::|127\.0\.0\.1:)([1-9][0-9]{0,3}|0)", address)
    require(match and unix_opt_in != tcp_opt_in and address.startswith(":") == unix_opt_in
            and Path(auth).is_absolute(), "start an explicitly opted-in private authenticated X11 fixture")
    metadata = Path(auth).lstat()
    require(stat.S_ISREG(metadata.st_mode) and metadata.st_uid == os.geteuid()
            and stat.S_IMODE(metadata.st_mode) == 0o600, "X11 fixture auth must be owner-only")
    if unix_opt_in:
        verified_unix_display(match[1], env)
    display_port = 6000 + int(match[1])
    listeners = []
    for table in ("tcp", "tcp6"):
        for line in Path(f"/proc/self/net/{table}").read_text().splitlines()[1:]:
            cols = line.split()
            listen_host, listen_port = cols[1].split(":")
            if cols[3] == "0A" and int(listen_port, 16) == display_port:
                listeners.append((table, listen_host))
    ipv4 = socket.inet_aton("127.0.0.1")
    ipv6 = socket.inet_pton(socket.AF_INET6, "::1")

    def linux_hex(address):
        return "".join(address[i:i + 4][::(-1 if sys.byteorder == "little" else 1)].hex()
                       for i in range(0, len(address), 4)).upper()

    eligible = {("tcp", linux_hex(ipv4)), ("tcp6", linux_hex(ipv6))}
    if unix_opt_in:
        require(not listeners, "private UNIX-domain Xvfb display may not also listen on TCP")
    else:
        require(("tcp", linux_hex(ipv4)) in listeners and set(listeners) <= eligible,
                "X11 fixture must listen only on loopback")
    current = env | {"DISPLAY": address, "XAUTHORITY": auth}
    if font_dir := os.environ.get("DOTTTTT_TEST_FONT_DIR"):
        fonts = Path(font_dir)
        require(fonts.is_absolute() and fonts.resolve(strict=True) == fonts and fonts.is_dir()
                and any(p.is_file() and p.suffix.lower() in (".ttf", ".ttc", ".otf") for p in fonts.iterdir()),
                "fixture font path must be a real local directory with standard desktop fonts")
        config = Path(env["XDG_CONFIG_HOME"]) / "fixture-fonts.conf"
        config.write_text(f"<fontconfig><dir>{escape(str(fonts))}</dir>"
                          f"<cachedir>{escape(env['XDG_CACHE_HOME'])}</cachedir></fontconfig>", encoding="utf-8")
        config.chmod(0o600)
        current["FONTCONFIG_FILE"] = str(config)
    tree = run(["xwininfo", "-root", "-tree"], current)
    require(tree.returncode == 0 and b'"Dottttt' not in tree.stdout,
            "private fixture display unavailable or already hosting the product")
    return current


def aqua_visible(pid):
    pointer, long = ctypes.c_void_p, ctypes.c_long
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    def call(module, name, args, result):
        fn = getattr(module, name)
        fn.argtypes, fn.restype = args, result
        return fn

    windows = call(cg, "CGWindowListCopyWindowInfo", (ctypes.c_uint32, ctypes.c_uint32), pointer)
    plist = call(cf, "CFPropertyListCreateData", (pointer, pointer, long, long, pointer), pointer)
    size = call(cf, "CFDataGetLength", (pointer,), long)
    byte_ptr = call(cf, "CFDataGetBytePtr", (pointer,), pointer)
    release = call(cf, "CFRelease", (pointer,), None)
    listed = windows(1, 0)  # on-screen windows only; not pixels or a screenshot
    if not listed:
        return False
    try:
        data = plist(None, listed, 100, 0, None)  # Core Foundation XML plist
        if not data:
            return False
        try:
            rows = plistlib.loads(ctypes.string_at(byte_ptr(data), size(data)))
        finally:
            release(data)
    finally:
        release(listed)
    return any(row.get("kCGWindowOwnerPID") == pid and row.get("kCGWindowLayer") == 0
               and row.get("kCGWindowBounds", {}).get("Width", 0) >= 160
               and row.get("kCGWindowBounds", {}).get("Height", 0) >= 120 for row in rows)


def x11_visible(env, pid):
    tree = run(["xwininfo", "-root", "-tree"], env)
    if tree.returncode:
        return False
    for win in re.findall(rb'^\s+(0x[0-9a-f]+)\s+"Dottttt[^"\r\n]*"', tree.stdout, re.M):
        window = win.decode("ascii")
        info = run(["xwininfo", "-id", window], env)
        if info.returncode or b"Map State: IsViewable" not in info.stdout:
            continue
        owner = run(["xprop", "-id", window, "_NET_WM_PID"], env)
        known_pid = re.search(rb"=\s*(\d+)\s*$", owner.stdout)
        if owner.returncode == 0 and (known_pid is None or int(known_pid[1]) == pid):
            # If Tk did not publish _NET_WM_PID, a single GUI process in our
            # freshly spawned private display still identifies this window.
            return True
    return False


def request(port, path, body=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("POST" if body is not None else "GET", path,
                           None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        data = response.read(1024 * 1024 + 1)
        require(response.status == 200 and len(data) <= 1024 * 1024,
                f"synthetic HTTP {path} failed ({response.status})")
        return json.loads(data)


def await_condition(fn, detail, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := fn():
            return result
        time.sleep(.12)
    raise RuntimeError(f"Timed out: {detail}")


def finish(proc):
    try:
        return proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError("fixture child did not exit cleanly")


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as guard:
        guard.bind(("127.0.0.1", 0))
        return guard.getsockname()[1]


def no_listener(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as check:
        check.settimeout(.3)
        return check.connect_ex(("127.0.0.1", port)) != 0


def snapshot(folder):
    return [(p.name, sha256(p.read_bytes()).hexdigest()) for p in sorted(folder.iterdir()) if p.is_file()]


def listeners(pid, env, *, allow_empty=False):
    cmd = shutil.which("lsof") or "/usr/sbin/lsof"
    listed = run([cmd, "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"], env)
    if allow_empty and listed.returncode == 1 and not listed.stdout.strip():
        return []
    require(listed.returncode == 0, "cannot verify the frozen process listener with lsof")
    return [line[1:] for line in listed.stdout.decode("ascii", "replace").splitlines() if line.startswith("n")]


def argv(binary, db, port):
    return [str(binary), "--db", str(db), "--port", str(port)]


@contextmanager
def application(binary, root, env, db, port, stage):
    log = root / f"{stage}.log"
    with log.open("wb") as capture:
        app = subprocess.Popen(argv(binary, db, port), env=env, cwd=root,
                               stdin=subprocess.DEVNULL, stdout=capture, stderr=subprocess.STDOUT)
        expected_ui = "aqua" if sys.platform == "darwin" else "x11"
        try:
            def ready():
                require(app.poll() is None, "frozen app exited before bringing up its window")
                try:
                    status = request(port, BASE)
                except (OSError, HTTPException):
                    return False
                require(status.get("model_enabled") is False, "frozen package was not default-offline")
                require(listeners(app.pid, env) == [f"127.0.0.1:{port}"],
                        "unexpected TCP listener in the frozen executable")
                window = aqua_visible(app.pid) if expected_ui == "aqua" else x11_visible(env, app.pid)
                return window and status

            try:
                await_condition(ready, f"real visible {expected_ui} Tk window with offline HTTP", 42)
            except RuntimeError as exc:
                raise RuntimeError(f"frozen startup failed ({stage}): {exc}; "
                                   f"exit={app.poll()}; captured stdout/stderr: {log.read_text(errors='replace')[-2500:]}") from exc
            # If the bundled launch emits readiness diagnostics, they must
            # agree with actual process-bound network and window observations.
            captured = log.read_bytes()
            if b"Local Desktop:" in captured:
                require(f"Local Desktop: ready ({expected_ui}, Tk ".encode() in captured,
                        "unexpected native toolkit readiness")
            yield app.pid
        finally:
            if app.poll() is None:
                app.terminate()
                code = finish(app)
                require(code in (0, 128 + signal.SIGTERM), f"frozen graceful shutdown failed: {code}")
            await_condition(lambda: no_listener(port), "frozen listener to release", 5)


@contextmanager
def other_listener():
    class OtherApp(BaseHTTPRequestHandler):
        def do_GET(self):
            raw = json.dumps(LISTENER_BODY).encode("ascii")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), OtherApp) as service:
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            worker.join(timeout=5)


def reject_launch(binary, root, env, db, port, reason):
    if sys.platform == "linux":
        try:
            result = subprocess.run(argv(binary, db, port), env=env, cwd=root, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("duplicate or occupied-port launch did not fail closed") from exc
        require(result.returncode > 0 and reason.encode("utf-8") in result.stdout
                and b"Local Desktop: ready" not in result.stdout,
                f"unsafe launch outcome: {result.returncode}, {result.stdout.decode('utf-8', 'replace')[-1500:]}")
        return

    # A windowed Mach-O may have no Python stderr. Verify its own visible
    # refusal window and that the rejected child owns no listener; do not
    # send clicks or keystrokes or require Accessibility privileges.
    with subprocess.Popen(argv(binary, db, port), env=env, cwd=root, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            def refused():
                if child.poll() is not None:
                    output = child.communicate()[0]
                    require(child.returncode > 0 and reason.encode("utf-8") in output
                            and b"Local Desktop: ready" not in output, "no confirmed startup refusal")
                    return True
                if not aqua_visible(child.pid):
                    return False
                require(listeners(child.pid, env, allow_empty=True) == [], "rejected child started a TCP listener")
                return True

            await_condition(refused, "Aqua refusal or correct terminal diagnostic", 20)
        finally:
            if child.poll() is None:
                child.terminate()
                finish(child)


def user_text(port, route):
    return [item["text"] for item in request(port, route)["messages"] if item["role"] == "user"]


def linux_reinstall(binary, root, env, db, port, thread, messages):
    """The unprivileged fixture never invokes a package manager."""
    def checkpoint(ready, expected):
        print(ready, flush=True)
        require(select.select([sys.stdin], [], [], 90)[0] and os.read(0, 64) == expected,
                "missing or unexpected package-manager checkpoint")

    before = snapshot(db.parent)
    original = db.stat()
    digest = sha256(binary.read_bytes()).digest()
    route = BASE + "/threads/" + thread
    third = "Synthetic continuation after a package reinstall."
    with other_listener() as taken:
        def preserved():
            require(request(taken, "/fixture") == LISTENER_BODY and no_listener(port),
                    "independent listener lost or application port taken")
            require(db.is_file() and not db.is_symlink() and os.path.samestat(original, db.stat())
                    and snapshot(db.parent) == before, "closed workspace changed across a package operation")

        preserved()
        checkpoint("ready-to-remove", b"removed\n")
        require(not os.path.lexists(binary), "executable still present after package removal")
        preserved()
        checkpoint("ready-to-reinstall", b"reinstalled\n")
        require(not binary.is_symlink() and sha256(binary.read_bytes()).digest() == digest,
                "different executable after reinstall")
        preserved()
        reject_launch(binary, root, env, db, taken, "本机端口已被占用")
        preserved()
        with application(binary, root, env, db, port, "reinstalled"):
            require([item["id"] for item in request(port, BASE)["threads"]] == [thread]
                    and request(port, route)["messages"] == messages,
                    "reinstalled application failed to recover the original conversation")
            request(port, route, {"text": third})
            require(user_text(port, route) == [FIRST, SECOND, third], "restored conversation not writable")
        require(request(taken, "/fixture") == LISTENER_BODY, "reinstalled app affected the other listener")


def macos_reopen(binary, helper, root, env, db, port, thread, messages, previous):
    """Observe the actual bundle process, not the LaunchServices client."""
    bundle = binary.parents[2]
    require(no_listener(port), "port already occupied before bundle launch")
    with subprocess.Popen([str(helper), str(bundle), str(db), str(port)], env=env, cwd=root,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as client:
        try:
            require(select.select([client.stdout], [], [], 30)[0], "LaunchServices did not report a PID")
            raw = os.read(client.stdout.fileno(), 64)
            require(re.fullmatch(rb"[1-9][0-9]{0,9}\n", raw), "no verified bundle identity")
            pid = int(raw)
            require(pid > 1 and pid not in (*previous, client.pid), "not a new .app process")

            def bound():
                require(client.poll() is None, "LaunchServices client stopped unexpectedly")
                if not aqua_visible(pid):
                    return False
                owned = listeners(pid, env, allow_empty=True)
                if not owned:
                    return False
                require(owned == [f"127.0.0.1:{port}"], "unexpected .app listener")
                opened = run(["/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-Fp", str(db)], env)
                require(opened.returncode == 0 and f"p{pid}".encode() in opened.stdout.splitlines(),
                        "bundle did not reopen the synthetic database")
                return True

            await_condition(bound, "LaunchServices Aqua window and owned local workspace", 42)
            route = BASE + "/threads/" + thread
            status = request(port, BASE)
            require(status.get("model_enabled") is False
                    and [entry["id"] for entry in status["threads"]] == [thread]
                    and request(port, route)["messages"] == messages,
                    "bundle launch failed to resume the same offline conversation")
            third = "Synthetic continuation after launching the macOS application bundle."
            request(port, route, {"text": third})
            require(user_text(port, route) == [FIRST, SECOND, third], "bundle continuation not writable")
        finally:
            client.stdin.close()
            require(finish(client) == 0, "LaunchServices launch or termination failed")
            await_condition(lambda: no_listener(port), "bundle to release local port", 5)


def macos_archive_distribution_boundary(bundle, scripts, modules):
    """Only inspect installed member names; never import source/experimental code."""
    require("unix_frozen_entry" in scripts and
            {"unix_launcher", "ordinary_history_archive", "ordinary_native_text_entry"} <= modules.keys(),
            "expected normal desktop archive/UI modules in the installed frozen application")

    def checked(name):
        # PYZ dotted-module names, CArchive hierarchy, loose helpers/data and
        # case-insensitive APFS: check name components, not just the directory.
        require(not re.search(r"(?:^|[./\\])(?:test_)?macos_archive_", name.casefold()),
                "the hosted-only macOS archive experiment appeared in the installed .app")

    for toc in (scripts, modules):
        for name in toc:
            checked(name)

    # The installed, disposable .app may have relative Frameworks/Resources
    # cross-links and nested framework Versions/Current links (PyInstaller
    # 6.16). A neutral name must not hide an alias outside the reviewed bundle.
    # Inventory only actual entries and their metadata; do not follow symlinks
    # or open file contents. This is a sealed-build QA snapshot, not a live
    # hostile-mutation lock or a detector of arbitrary renamed/copied bytes.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    nodes, links, regular = {(): "directory"}, {}, {}

    def inventory(fd, relative):
        with os.scandir(fd) as entries:
            for entry in entries:
                name = entry.name
                checked(name)
                path = relative + (name,)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    # Read the link's own text, never stat its target.
                    links[path] = os.readlink(name, dir_fd=fd)
                    nodes[path] = "link"
                elif stat.S_ISDIR(info.st_mode):
                    child = os.open(name, flags, dir_fd=fd)
                    try:
                        require(os.path.samestat(info, os.fstat(child)),
                                "bundle directory changed during archive exclusion check")
                        nodes[path] = "directory"
                        inventory(child, path)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode):
                    nodes[path] = "file"
                    key = (info.st_dev, info.st_ino)
                    require(info.st_ino and info.st_nlink > 0, "unproved bundle file identity")
                    # Count every real in-bundle hardlink name. An outside
                    # name for the same inode is not an isolated installed copy.
                    link_count, seen = regular.get(key, (info.st_nlink, 0))
                    require(link_count == info.st_nlink, "bundle link count changed during inventory")
                    regular[key] = (link_count, seen + 1)
                else:
                    raise RuntimeError("nonregular bundle entry in archive exclusion check")

    root = os.open(bundle, flags)
    try:
        inventory(root, ())
    finally:
        os.close(root)
    require(all(count == seen for count, seen in regular.values()),
            "bundle hardlink leaves the installed package")

    def resolve_alias(path):
        # Resolve from the real scanned bundle root, entirely in memory. In
        # particular, link/.. is relative to the resolved directory, not a
        # lexical normalization of the original spelling. No external lstat,
        # realpath, directory scan or file read can be triggered by a target.
        here, todo, hops = (), deque(path), 0
        while todo:
            require(nodes[here] == "directory", "bundle alias traverses a non-directory")
            part = todo.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                require(bool(here), "bundle alias leaves the installed package")
                here = here[:-1]
                continue
            candidate = here + (part,)
            kind = nodes.get(candidate)
            require(kind is not None, "bundle alias points to an absent entry")
            if kind == "link":
                target = links[candidate]
                require(target and not target.startswith("/"),
                        "bundle alias leaves relative package closure")
                hops += 1
                require(hops <= 40, "bundle alias contains a cycle or excessive link depth")
                todo.extendleft(reversed(target.split("/")))
            else:
                here = candidate

    for path in links:
        resolve_alias(path)


def verify_macos_archive_distribution(binary):
    # This reader lives only in the existing routine build QA venv. The app
    # has no PyInstaller or compiler dependency at runtime.
    import PyInstaller
    from PyInstaller.archive.readers import CArchiveReader
    require(PyInstaller.__version__ == "6.16.0", "unexpected hosted build reader")
    archive = CArchiveReader(str(binary))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    macos_archive_distribution_boundary(binary.parents[2], archive.toc, pyz.toc)
    print("PASS: hosted macOS archive experiment absent from installed .app", flush=True)


def hosted_macos_helper(binary, helper):
    require(sys.platform == "darwin" and platform.machine() == "arm64"
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("DOT_RUNNER_KIND") == "github-hosted",
            "bundle launch requires the disposable hosted arm64 Mac")
    scratch = Path(os.environ["DOT_FROZEN_ROOT"]).resolve(strict=True)
    require(scratch.parent == Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
            and scratch.name.startswith("dottttt-macos-frozen.")
            and Path.home().resolve(strict=True) == scratch / "runtime-home"
            and binary == scratch / "Applications/Dottttt.app/Contents/MacOS/Dottttt"
            and sha256(binary.read_bytes()).hexdigest() == os.environ["DOT_INSTALLED_EXECUTABLE_SHA256"]
            and helper.resolve(strict=True) == scratch / "macos-bundle-client"
            and helper.is_file() and os.access(helper, os.X_OK),
            "unexpected hosted bundle, helper or synthetic home")
    # Even if the system discards BOTH argv and HOME, there must not be
    # any fallback workspace to adopt. This metadata check is hosted-only:
    # no account contents are opened or modified. A missing profile requires
    # explicit confirmation; this driver never sends a key, click or approval.
    import pwd
    fallback = Path(pwd.getpwuid(os.geteuid()).pw_dir) / "Library/Application Support/Dottttt"
    try:
        fallback.lstat()
    except FileNotFoundError:
        return
    raise RuntimeError("hosted runner already has a default profile")


def exercise(binary, *, reinstall=False, macos_helper=None):
    with TemporaryDirectory(prefix="dottttt-frozen-unix-", dir=Path.home().resolve(strict=True)) as directory:
        root = Path(directory).resolve(strict=True)
        env = isolated_environment(root)
        profile = root / "profile"
        profile.mkdir(mode=0o700)
        db = profile / "assistant.sqlite"
        require(stat.S_IMODE(profile.stat().st_mode) == 0o700, "test profile is not private")
        env = display(env)
        port = free_port()
        require(no_listener(port), "fixture selected a busy port")
        with application(binary, root, env, db, port, "first") as first_pid:
            require(request(port, BASE)["threads"] == [], "fresh frozen profile did not start empty")
            thread = request(port, BASE + "/threads", {"title": TITLE})["id"]
            route = BASE + "/threads/" + thread
            request(port, route, {"text": FIRST})
            require(user_text(port, route) == [FIRST], "ordinary message was not saved")
            try_port = free_port()
            before = snapshot(profile)
            reject_launch(binary, root, env, db, try_port, "数据库正被另一服务占用")
            require(no_listener(try_port) and snapshot(profile) == before
                    and user_text(port, route) == [FIRST],
                    "duplicate launch affected the owned application or profile")

        before = snapshot(profile)
        with other_listener() as taken_port:
            require(request(taken_port, "/fixture") == LISTENER_BODY, "other app sentinel unavailable")
            reject_launch(binary, root, env, db, taken_port, "本机端口已被占用")
            require(request(taken_port, "/fixture") == LISTENER_BODY and snapshot(profile) == before,
                    "occupied port launch closed the other app or modified the profile")

        with application(binary, root, env, db, port, "reopen") as second_pid:
            require(first_pid != second_pid, "expected a separate frozen process")
            threads = request(port, BASE)["threads"]
            require([entry["id"] for entry in threads] == [thread]
                    and user_text(port, route) == [FIRST], "frozen reopen did not restore the same conversation")
            request(port, route, {"text": SECOND})
            require(user_text(port, route) == [FIRST, SECOND], "second ordinary message was not appended")
            if reinstall or macos_helper:
                messages = request(port, route)["messages"]
        if reinstall:
            linux_reinstall(binary, root, env, db, port, thread, messages)
        if macos_helper:
            macos_reopen(binary, macos_helper, root, env, db, port, thread, messages, (first_pid, second_pid))
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as verify:
            require(verify.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                    "persisted workspace failed the integrity check")
    lifetimes = 3 if reinstall or macos_helper else 2
    return {
        "architecture": platform.machine(),
        "window": "visible Aqua" if sys.platform == "darwin" else "visible private X11",
        "offline_process_lifetimes": lifetimes, "same_conversation_messages": lifetimes,
        **({"launch_services_explicit_workspace": True} if macos_helper else {}),
        **({"remove_preserved_workspace": True, "same_package_reinstall_resumed": True} if reinstall else {}),
        "duplicate_rejected": True, "occupied_port_preserved": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="absolute path to the built Dottttt executable")
    parser.add_argument("--linux-reinstall", action="store_true",
                        help="synchronize with the isolated Linux package manager via stdin/stdout")
    parser.add_argument("--macos-launch-services", type=Path, metavar="HOSTED_CLIENT",
                        help="additional macOS hosted .app URL replay with an explicit synthetic database")
    args = parser.parse_args()
    if args.linux_reinstall:
        require(sys.platform == "linux" and os.geteuid() != 0, "use an unprivileged Linux fixture")
    require(sys.platform in ("darwin", "linux"), "run this evidence on macOS or Linux")
    require(args.executable.is_absolute() and args.executable.name == WINDOW,
            "provide the absolute path to the packaged Dottttt executable")
    binary = args.executable.resolve(strict=True)
    require(binary.is_file() and os.access(binary, os.X_OK), "packaged executable is unavailable")
    with binary.open("rb") as raw:
        require(raw.read(4) in (b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe",
                                b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf"), "not a native packaged executable")
    if args.macos_launch_services:
        hosted_macos_helper(binary, args.macos_launch_services)
        verify_macos_archive_distribution(binary)
    report = exercise(binary, reinstall=args.linux_reinstall, macos_helper=args.macos_launch_services)
    print(json.dumps(report, sort_keys=True), file=sys.stderr if args.linux_reinstall else sys.stdout)


if __name__ == "__main__":
    main()
