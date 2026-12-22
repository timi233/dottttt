"""Hosted iPhone Simulator probe only: real Safari and product assets, deny-only fixture.

No product grants, user data, inference, public endpoint, host keychain changes, or
device credentials. This does not test an iPhone handset, login, or send/reply.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[2]
PAGE = "/mobile/chat/"
BOOT = "/api/mobile/chat/bootstrap"
ASSETS = {
    PAGE: ("mobile_first_party_phone.html", "text/html; charset=utf-8"),
    **{PAGE + name: (name, kind) for name, kind in [
        ("mobile_first_party_phone.mjs", "text/javascript"),
        ("mobile_conversation_composer.mjs", "text/javascript"),
        ("mobile_first_party_phone.css", "text/css"),
        ("mobile_conversation_composer.css", "text/css"),
    ]},
}
CSP = "default-src 'none'; base-uri 'none'; form-action 'none'; connect-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'"


UI_NAVIGATION = ["entry", "safariinit", "launch", "foreground", "address", "entered", "submitted"]
UI_PREFLIGHT = [*UI_NAVIGATION, "preflight"]
UI_PHASES = [*UI_NAVIGATION, "http", "https", "denied"]
HOST_PHASES = ["http_preflight", "http_marker", "https_marker", "product", "denied_bootstrap"]
START = time.monotonic()


def log(stage, **fields):
    print(json.dumps({"phase": stage, "elapsed_s": round(time.monotonic() - START, 3),
                      **fields}, sort_keys=True), flush=True)


class XcodeExitError(RuntimeError):
    """A nonzero Xcode status distinct from a failed evidence assertion."""


def failure_kind(exc):
    # Never echo subprocess argv, stdout/stderr, simulator IDs or temp paths.
    if isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)):
        return "deadline"
    if isinstance(exc, (subprocess.CalledProcessError, XcodeExitError)):
        return "child-exit"
    if isinstance(exc, OSError):
        return "os-error"
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted"
    if isinstance(exc, (RuntimeError, ValueError, AssertionError)):
        return "invariant"
    return "unexpected"


@contextmanager
def step(name):
    start = time.monotonic()
    log(name, status="start")
    try:
        yield
    except BaseException as exc:
        log(name, status="failed", error=failure_kind(exc),
            duration_s=round(time.monotonic() - start, 3))
        raise
    log(name, status="ok", duration_s=round(time.monotonic() - start, 3))


def run(*args, timeout=30):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def sim(*args, **kw):
    return run("xcrun", "simctl", *args, **kw)


class Observations:
    def __init__(self):
        self.lock = Lock()
        self.host = []
        self.assets = set()
        self.bad = False
        self.tls = False
        self.previous = time.monotonic()

    def observe(self, phase):
        with self.lock:
            if phase == "tls" and not self.tls:
                self.tls = True
                log("fixture.tls_handshake")
            elif phase == "unexpected":
                self.bad = True
                log("fixture.unexpected_request")
            elif phase in ASSETS:
                self.assets.add(phase)
            elif phase in HOST_PHASES:
                self.host.append(phase)
                now = time.monotonic()
                log("fixture." + phase, since_previous_s=round(now - self.previous, 3))
                self.previous = now

    @staticmethod
    def _verify(scope, checks):
        first = next((name for name, passed in checks if not passed), None)
        if first is not None:
            # The name describes a failed assertion, not a guessed root cause.
            log("fixture.verify", scope=scope, first_failure=first)
            raise RuntimeError("Missing, out-of-order or unexpected Safari evidence")

    def verify_preflight(self, ui):
        with self.lock:
            self._verify("http-preflight", (
                ("safari-ui", ui == UI_PREFLIGHT),
                ("unexpected-request", not self.bad),
                ("https-must-be-closed", not self.tls and not self.assets),
                ("host-sequence", self.host == ["http_preflight"]),
            ))

    def verify(self, ui):
        with self.lock:
            self._verify("https-denial", (
                ("safari-ui", ui == UI_PHASES),
                ("unexpected-request", not self.bad),
                ("tls", self.tls),
                ("host-sequence", self.host == HOST_PHASES),
                ("asset-set", self.assets == set(ASSETS)),
            ))


class TLSProbeServer(ThreadingHTTPServer):
    # One Safari TLS handshake must not delay the other asset requests.
    def process_request_thread(self, connection, address):
        try:
            connection.settimeout(5)
            secured = self.tls_context.wrap_socket(connection, server_side=True)
        except OSError:
            connection.close()
            return
        self.observations.observe("tls")
        return super().process_request_thread(secured, address)


class Probe(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    timeout = 5

    def log_message(self, *_):
        pass

    def response(self, code, body=b"", mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def expected_client(self):
        agent = self.headers.get("User-Agent", "")
        return (self.client_address[0] == "127.0.0.1"
                and self.headers.get_all("Host") == [self.server.authority]
                and "Authorization" not in self.headers and "Cookie" not in self.headers
                and all(part in agent for part in ("iPhone", "AppleWebKit/", "Safari/")))

    def do_GET(self):
        evidence = self.server.observations
        if not self.expected_client():
            evidence.observe("unexpected")
            return self.response(404)
        secure = isinstance(self.connection, ssl.SSLSocket)
        if not secure and self.path == "/preflight":
            if not self.server.preflight_open:
                return self.response(404)
            body = (b'<!doctype html><meta name="viewport" content="width=device-width">'
                    b'<p>Probe HTTP preflight ready</p>')
            evidence.observe("http_preflight")
            return self.response(200, body, "text/html; charset=utf-8")
        if self.path == self.server.marker_path and self.server.next_url is not None:
            label = "Probe HTTPS ready" if secure else "Probe HTTP ready"
            body = ('<!doctype html><meta name="viewport" content="width=device-width">'
                    f'<p><a href="{self.server.next_url}">{label}</a></p>').encode()
            evidence.observe("https_marker" if secure else "http_marker")
            return self.response(200, body, "text/html; charset=utf-8")
        if not isinstance(self.connection, ssl.SSLSocket) or self.path not in ASSETS:
            if self.path.startswith(("/api/", "/mobile/")):
                evidence.observe("unexpected")
            return self.response(404)
        name, mime = ASSETS[self.path]
        if self.path == PAGE:
            evidence.observe("product")
        evidence.observe(self.path)
        return self.response(200, (ROOT / name).read_bytes(), mime)

    def do_POST(self):
        evidence = self.server.observations
        if (not isinstance(self.connection, ssl.SSLSocket) or self.path != BOOT
                or not self.expected_client()
                or self.headers.get_all("X-Dot-Mobile-Chat-Bootstrap") != ["v1"]
                or self.headers.get_all("Origin") != ["https://" + self.server.authority]
                or self.headers.get_all("Content-Type") != ["application/json"]
                or self.headers.get_all("Content-Length") != ["2"]
                or self.headers.get("Transfer-Encoding") is not None
                or self.rfile.read(2) != b"{}"):
            evidence.observe("unexpected")
            return self.response(403, b"{}")
        self.response(403, b"{}")
        evidence.observe("denied_bootstrap")


@contextmanager
def listening(server):
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield
    finally:
        server.shutdown()
        worker.join(5)


@contextmanager
def http_fixture(*, preflight_open=True):
    with ThreadingHTTPServer(("127.0.0.1", 0), Probe) as http:
        http.authority = "127.0.0.1:" + str(http.server_port)
        http.observations = Observations()
        http.marker_path, http.next_url, http.preflight_open = "/", None, preflight_open
        with listening(http):
            yield http


@contextmanager
def trusted_fixture(http, tls):
    with TLSProbeServer(("127.0.0.1", 0), Probe) as https:
        https.authority = "127.0.0.1:" + str(https.server_port)
        https.observations = http.observations
        https.tls_context, https.marker_path = tls, "/fixture"
        https.next_url = "https://" + https.authority + PAGE
        with listening(https):
            http.next_url = "https://" + https.authority + https.marker_path
            yield https


def certificates(folder):
    # Only the newly created simulator will trust this CA. The private files are
    # temporary and never logged or uploaded.
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", folder / "ca.key", "-out", folder / "ca.pem", "-days", "1",
        "-subj", "/CN=Disposable Personal Agent Simulator CA",
        "-addext", "basicConstraints=critical,CA:true,pathlen:0",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", folder / "leaf.key",
        "-out", folder / "leaf.csr", "-subj", "/CN=127.0.0.1")
    extensions = folder / "extensions.cnf"
    extensions.write_text("basicConstraints=critical,CA:false\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n")
    run("openssl", "x509", "-req", "-in", folder / "leaf.csr", "-CA", folder / "ca.pem",
        "-CAkey", folder / "ca.key", "-set_serial", "1", "-out", folder / "leaf.pem",
        "-days", "1", "-sha256", "-extfile", extensions)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(folder / "leaf.pem", folder / "leaf.key")
    return context


def select(inventory):
    # The stock image advertises “iOS 26.4” (26.4.1). Never fall back to
    # an earlier runtime, a simulator of another type, or an existing device.
    name, runtime_name = "iPhone 17", "iOS 26.4"
    kind_id = "com.apple.CoreSimulator.SimDeviceType.iPhone-17"
    runtime_id = "com.apple.CoreSimulator.SimRuntime.iOS-26-4"
    kinds = [d for d in inventory["devicetypes"]
             if (d.get("name"), d.get("identifier")) == (name, kind_id)]
    runtimes = [r for r in inventory["runtimes"]
                if r.get("isAvailable") is True and r.get("name") == runtime_name
                and r.get("identifier") == runtime_id and r.get("version") == "26.4.1"]
    if len(kinds) != 1 or len(runtimes) != 1:
        raise RuntimeError("The pinned iPhone 17 and iOS 26.4.1 runtime are not uniquely available")
    return kind_id, runtime_id, name, runtimes[0]["version"]


def project(folder, port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Only an ephemeral loopback port can be substituted")
    path = shutil.copytree(Path(__file__).with_name("ios_safari"), folder / "probe")
    source = path / "SafariUITests.swift"
    template = source.read_text()
    if template.count("__HTTP_PORT__") != 1:
        raise RuntimeError("Expected one Safari address placeholder")
    source.write_text(template.replace("__HTTP_PORT__", str(port)))
    return path / "SafariProbe.xcodeproj"


_SAFARI_ACTIVITY = re.compile(r"^[ \t]*t[ \t]*=[ \t]*[0-9]{1,5}(?:\.[0-9]{1,4})?s[ \t]+"
                              r"(?:Open|Launch) com\.apple\.mobilesafari[ \t]*$")
_SWIFT_MARK = re.compile(r"PA_SAFARI_UI:([a-z]+):([0-9]{1,12}\.[0-9]{1,18})")
_UI_MARK_NAMES = frozenset(UI_PREFLIGHT + UI_PHASES)


def _case_names(selected_test):
    if selected_test not in ("testHTTPPreflight", "testDeniedBootstrap"):
        return ()
    return tuple(f"Test Case '-[{suite} {selected_test}]'"
                 for suite in ("SafariUITests", "SafariUITests.SafariUITests"))


def _completed_selected_case(output, selected_test):
    # Keep partial Swift/UI receipts for timeout diagnostics, but never use
    # a successful xcodebuild exit as the selected test's own result.
    starts = {name + " started.": name for name in _case_names(selected_test)}
    active, passed = None, False
    for line in output.splitlines():
        if line.startswith("Test Suite ") and active is not None:
            return False  # case result cannot cross a suite boundary
        if not line.startswith("Test Case "):
            continue
        if active is None and not passed and line in starts:
            active = starts[line]
        elif active is not None and re.fullmatch(
                re.escape(active) + r" passed \([0-9]{1,6}(?:\.[0-9]{1,6})? seconds?\)\.", line):
            active, passed = None, True
        else:
            return False  # wrong, skipped, failed, duplicate or another case
    return passed


def _selected_records(output, selected_test):
    """Xcode serial test stream; any other case or suite closes local ownership."""
    case_prefixes = tuple(name + " started." for name in _case_names(selected_test))
    if not case_prefixes:
        return
    active = False
    for line in output.splitlines():
        if line.startswith("Test Suite "):
            active = False
            if line.startswith("Test Suite 'SafariUITests.xctest' started at "):
                yield "bundle-start", None
        elif line.startswith("Test Case '"):
            active = line in case_prefixes
            if active:
                yield "case-start", None
        elif active:
            yield "case-line", line


def ui_evidence(output, selected_test):
    # Never stitch one UI sequence out of distinct tests or retries. A partial
    # sequence may still be useful when the child exits before the case ends.
    marks = []
    started = False
    for event, line in _selected_records(output, selected_test):
        if event == "case-start":
            if started:
                log("xcode.test.ui_scope", selection=selected_test, reason="repeated-case")
                return []
            started = True
        elif event == "case-line" and line.startswith("PA_SAFARI_UI:"):
            mark = _SWIFT_MARK.fullmatch(line)
            if not mark or mark[1] not in _UI_MARK_NAMES:
                log("xcode.test.ui_scope", selection=selected_test, reason="invalid-marker")
                return []
            marks.append((mark[1], float(mark[2])))
    phases = []
    first = previous = None
    for name, current in marks:
        if previous is not None and current < previous:
            raise RuntimeError("Non-monotonic UI phase evidence")
        if first is None:
            first = current
            previous = first
        log("xcui." + name, ui_elapsed_s=round(current - first, 3),
            since_previous_s=round(current - previous, 3))
        previous = current
        phases.append(name)
    return phases


def xcode_controller_evidence(output, selected_test):
    """Optional Xcode progress, never a substitute for Swift and network receipts."""
    stages = []
    for event, line in _selected_records(output, selected_test):
        if event == "case-line":
            if not _SAFARI_ACTIVITY.fullmatch(line):
                continue
            event = "safari-activity"
        if event not in stages:
            stages.append(event)
    return stages


def xcode(folder, target, udid, action, timeout, *, test=None):
    args = ["xcodebuild", "-project", str(target), "-scheme", "SafariProbe",
            "-destination", "platform=iOS Simulator,id=" + udid,
            "-derivedDataPath", str(folder / "DerivedData"),
            "-disableAutomaticPackageResolution", "-skipPackageUpdates",
            "-parallel-testing-enabled", "NO"]
    if test is not None:
        args += ["-only-testing:SafariUITests/SafariUITests/" + test]
    args += [action]
    # No raw device logs, attachments, test bundles, keys or screenshots are exported.
    with step(test or action), (folder / "xcode.log").open("w+", encoding="utf-8", errors="replace") as output:
        proc = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT,
                                start_new_session=True, cwd=target.parent)
        if test is not None:
            log("xcode.test.spawned", selection=test)
        forced_stop = False
        try:
            proc.wait(timeout=timeout)
        finally:
            if proc.poll() is None:
                forced_stop = True
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
            output.seek(0)
            contents = output.read()
            if test is not None:
                log("xcode.test.controller", selection=test, forced_stop=forced_stop,
                    observed=xcode_controller_evidence(contents, test))
            phases = ui_evidence(contents, test) if test is not None else []
            if proc.returncode != 0:
                # Show only reviewed build/test diagnostics, never the runner's environment.
                if action == "build-for-testing":
                    stages = re.findall(
                        r"^[ \t]*(ComputeTargetDependencyGraph|CreateBuildDescription|SwiftDriver|"
                        r"SwiftCompile|SwiftEmitModule|Ld|CodeSign)(?=[ \t]|$)", contents, re.M)
                    if stages:
                        log("xcode.build.last_stage", marker=stages[-1])
                for message in ("No visible Safari address control", "No editable Safari address field",
                                "Safari did not retain the literal URL", "Unable to find a destination",
                                "Failed to launch", "Testing failed", "SwiftCompile", "BUILD FAILED"):
                    if message in contents:
                        log("xcode.diagnostic", found=message)
        if proc.returncode != 0:
            raise XcodeExitError(f"{action} exited {proc.returncode}")
        if test is not None and not _completed_selected_case(contents, test):
            raise RuntimeError("No unique passing result for the selected XCTest")
        return phases


def main():
    with step("eligibility"):
        commit = run("git", "rev-parse", "--verify", "HEAD")
        if (platform.system() != "Darwin" or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
                or os.environ.get("GITHUB_REPOSITORY") != "timi233/dottttt"
                or os.environ.get("GITHUB_EVENT_NAME") != "push"
                or os.environ.get("GITHUB_REF") != "refs/heads/feat/dot-benchmark"
                or os.environ.get("GITHUB_SHA") != commit):
            raise RuntimeError("Only the exact standard hosted feature-branch checkout can run this probe")
    with step("inventory"):
        kind, runtime, name, version = select(json.loads(sim("list", "-j", timeout=120)))
        log("selected", commit=commit, simulator=name, ios=version,
            runner_image=os.environ.get("ImageVersion"))
    with TemporaryDirectory(prefix="pa-ios-probe-") as tmp:
        folder = Path(tmp)
        with step("create"):
            udid = sim("create", "Disposable Personal Agent Probe", kind, runtime, timeout=60)
            if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", udid, re.I):
                raise RuntimeError("Simulator did not return a device identifier")
        try:
            with http_fixture(preflight_open=False) as http:
                # Freeze the same literal port, simulator destination and private build
                # directory once. Do not cold-build alongside a booted simulator.
                target = project(folder, http.server_port)
                evidence = http.observations
                try:
                    xcode(folder, target, udid, "build-for-testing", 180)
                    with step("boot"):
                        sim("boot", udid, timeout=60)
                    with step("bootstatus"):
                        sim("bootstatus", udid, "-b", timeout=150)
                    http.preflight_open = True
                    preflight = xcode(folder, target, udid, "test-without-building", 120,
                                      test="testHTTPPreflight")
                    with step("verify-http-preflight"):
                        evidence.verify_preflight(preflight)
                    http.preflight_open = False
                    log("http_preflight_observed",
                        scope="Simulator Safari HTTP only; HTTPS and product not yet tested")
                    with step("certificates"):
                        tls = certificates(folder)
                    with step("simulator_trust"):
                        sim("keychain", udid, "add-root-cert", str(folder / "ca.pem"), timeout=40)
                    with trusted_fixture(http, tls):
                        ui = xcode(folder, target, udid, "test-without-building", 220,
                                   test="testDeniedBootstrap")
                    with step("verify-https-denial"):
                        evidence.verify(ui)
                finally:
                    log("fixture.summary", host=evidence.host, tls=evidence.tls,
                        unexpected=evidence.bad, assets=len(evidence.assets))
        finally:
            # Only the fresh UUID this process created, never a preexisting simulator.
            try:
                with step("shutdown"):
                    sim("shutdown", udid, timeout=40)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                pass
            with step("delete"):
                sim("delete", udid, timeout=40)
    log("verified", scope="deny-only Simulator Safari bootstrap, not handset or chat",
        commit=commit, simulator=name, ios=version, assets=len(ASSETS),
        denied_bootstraps=evidence.host.count("denied_bootstrap"))


def cli():
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        log("probe.failed", reason=failure_kind(exc))
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
