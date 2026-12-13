"""Hosted iPhone Simulator probe only: real Safari and product assets, deny-only fixture.

No product grants, user data, inference, public endpoint, host keychain changes, or
device credentials. This does not test an iPhone handset, login, or send/reply.
"""
import json
import os
from pathlib import Path
import platform
import re
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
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


def run(*args, timeout=30):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


def sim(*args, **kw):
    return run("xcrun", "simctl", *args, **kw)


class TLSProbeServer(ThreadingHTTPServer):
    # One Safari TLS handshake must not delay the other asset requests.
    def process_request_thread(self, connection, address):
        try:
            connection.settimeout(5)
            secured = self.tls_context.wrap_socket(connection, server_side=True)
        except OSError:
            connection.close()
            return
        return super().process_request_thread(secured, address)


class Probe(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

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

    def trusted_origin(self):
        return (self.client_address[0] == "127.0.0.1"
                and self.headers.get_all("Host") == [self.server.authority])

    def do_GET(self):
        if not self.trusted_origin() or self.path not in ASSETS:
            return self.response(404)
        name, mime = ASSETS[self.path]
        self.server.served.add(self.path)
        return self.response(200, (ROOT / name).read_bytes(), mime)

    def do_POST(self):
        agent = self.headers.get("User-Agent", "")
        if (self.path != BOOT or not self.trusted_origin()
                or self.headers.get_all("X-Dot-Mobile-Chat-Bootstrap") != ["v1"]
                or self.headers.get_all("Origin") != ["https://" + self.server.authority]
                or self.headers.get_all("Content-Length") != ["2"]
                or self.headers.get("Transfer-Encoding") is not None
                or self.rfile.read(2) != b"{}"
                or not all(part in agent for part in ("iPhone", "AppleWebKit/", "Safari/"))):
            self.server.unexpected_post.set()
            return self.response(403, b"{}")
        self.server.boot_count += 1
        self.response(403, b"{}")
        self.server.bootstrap.set()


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
    for name, version in (("iPhone 17", "26.2"), ("iPhone 16e", "18.6")):
        kind = next((d for d in inventory["devicetypes"] if d["name"] == name), None)
        runtime = next((x for x in inventory["runtimes"] if x["isAvailable"]
                        and x["name"] == f"iOS {version}"), None)
        if kind and runtime:
            return kind["identifier"], runtime["identifier"], name, version
    raise RuntimeError("Neither pinned iOS simulator/runtimes pair is available")


def main():
    commit = run("git", "rev-parse", "--verify", "HEAD")
    if (platform.system() != "Darwin" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_EVENT_NAME") != "push"
            or os.environ.get("GITHUB_REF") != "refs/heads/feat/dot-benchmark"
            or os.environ.get("GITHUB_SHA") != commit):
        raise RuntimeError("Only the exact standard hosted feature-branch checkout can run this probe")
    kind, runtime, name, version = select(json.loads(sim("list", "-j", timeout=120)))
    udid = sim("create", "Disposable Personal Agent Probe", kind, runtime, timeout=90)
    if not re.fullmatch(r"[0-9A-Fa-f-]{36}", udid):
        raise RuntimeError("Simulator did not return a device identifier")
    with TemporaryDirectory(prefix="pa-ios-probe-") as tmp:
        folder = Path(tmp)
        try:
            tls = certificates(folder)
            with TLSProbeServer(("127.0.0.1", 0), Probe) as server:
                server.authority = "127.0.0.1:" + str(server.server_port)
                server.bootstrap, server.unexpected_post = Event(), Event()
                server.served, server.boot_count = set(), 0
                server.tls_context = tls
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    sim("boot", udid, timeout=90)
                    sim("bootstatus", udid, "-b", timeout=180)
                    sim("keychain", udid, "add-root-cert", str(folder / "ca.pem"), timeout=40)
                    sim("openurl", udid, "https://" + server.authority + PAGE, timeout=45)
                    if not server.bootstrap.wait(65):
                        raise RuntimeError("Safari bootstrap not observed; assets served: " + ",".join(sorted(server.served)))
                    time.sleep(2)
                    if server.unexpected_post.is_set() or not set(ASSETS) <= server.served:
                        raise RuntimeError("Probe saw an unexpected POST or missed product assets")
                    print(json.dumps({"scope": "deny-only Safari bootstrap, not handset or chat",
                                      "commit": commit, "simulator": name, "ios": version,
                                      "runner_image": os.environ.get("ImageVersion"),
                                      "assets": len(ASSETS), "denied_bootstraps": server.boot_count,
                                      "send_or_reply_attempts": 0}, sort_keys=True), flush=True)
                finally:
                    server.shutdown()
                    worker.join(5)
        finally:
            # Only the fresh UUID this process created, never a preexisting simulator.
            try:
                sim("shutdown", udid, timeout=40)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                pass
            sim("delete", udid, timeout=40)


if __name__ == "__main__":
    main()
