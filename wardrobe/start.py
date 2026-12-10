"""Serve the local wardrobe and optional, operator-configured model endpoints."""
import argparse
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import socket

from model_transport import ModelError, ModelTransport
from model_contract import ContractError, intent_messages, parse_intent, vision_messages, parse_vision

ROOT = Path(__file__).resolve().parent
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/studio.css": ("studio.css", "text/css; charset=utf-8"),
    **{f"/assets/demo-{i}.webp": (f"assets/demo-{i}.webp", "image/webp") for i in range(1, 13)},
    **{f"/{p}.js": (f"{p}.js", "text/javascript; charset=utf-8")
       for p in ("app", "engine", "photo", "weather", "weather-flow", "stylist", "cutout")},
}
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
          "img-src 'self' data: blob:; connect-src 'self' https://api.open-meteo.com "
          "https://geocoding-api.open-meteo.com; base-uri 'none'; form-action 'none'; "
          "frame-ancestors 'none'; object-src 'none'")


MODEL_PATHS = {
    "/api/model/intent": ("text", intent_messages, parse_intent, 12 * 1024),
    "/api/model/vision": ("vision", vision_messages, parse_vision, 380 * 1024),
}
LAN_NETWORKS = tuple(ipaddress.ip_network(v) for v in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
CLIENT_HEADER = "wardrobe-v1"


def local_http_origin(authority, port):
    """Return the exact trusted direct origin. Do not accept domains/proxy headers."""
    if not authority or len(authority) > 72 or any(c in authority for c in "/?#@\\ "):
        return None
    if any(ord(c) <= 32 or ord(c) >= 127 for c in authority):
        return None
    try:
        parts = urlsplit("http://" + authority)
        if (parts.port or 80) != port:
            return None
    except ValueError:
        return None
    host = parts.hostname
    if host == "localhost":
        return "http://" + authority
    try:
        address = ipaddress.IPv4Address(host)
    except (ValueError, TypeError):
        return None
    if address.is_loopback or any(address in n for n in LAN_NETWORKS):
        return "http://" + authority
    return None


def distinct_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def invalid_number(_):
    raise ValueError("Invalid JSON number")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        # Request targets, headers, bodies and provider outputs are never logged.
        pass

    def do_GET(self):
        self._serve(False)

    def do_HEAD(self):
        self._serve(True)

    def _send(self, status, body, kind, head=False):
        self.send_response(status)
        for key, value in {
          "Content-Type": kind, "Content-Length": str(len(body)),
          "Cache-Control": "no-store" if kind.startswith("application/json") else "no-cache",
          "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
          "Content-Security-Policy": POLICY,
        }.items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                pass

    def _json(self, status, data, head=False):
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", head)

    def _serve(self, head):
        if self.path == "/api/model/capabilities":
            m = self.server.models
            self._json(200, {"text": bool(m and m.enabled("text")),
                             "vision": bool(m and m.enabled("vision"))}, head)
            return
        item = ASSETS.get(urlsplit(self.path).path)
        if not item:
            self.send_error(404)
            return
        name, kind = item
        try:
            body = (ROOT / name).read_bytes()
        except OSError:
            self.send_error(404)
            return
        self._send(200, body, kind, head)

    def do_POST(self):
        route = MODEL_PATHS.get(self.path)
        if route is None:
            self._json(404, {"error": "找不到模型操作。"})
            return
        hosts = self.headers.get_all("Host") or []
        origins = self.headers.get_all("Origin") or []
        origin = local_http_origin(hosts[0], self.server.server_port) if len(hosts) == 1 else None
        if (not origin or origins != [origin] or
                self.headers.get_all("X-Wardrobe-Client") != [CLIENT_HEADER] or
                self.headers.get("Sec-Fetch-Site") not in (None, "same-origin")):
            self._json(403, {"error": "请从本机衣橱页面使用模型。"})
            return
        kind, builder, parser, limit = route
        if kind == "vision" and self.headers.get_all("X-Wardrobe-Photo-Consent") != ["this-photo"]:
            self._json(403, {"error": "请先在当前照片上明确同意识别。"})
            return
        models = self.server.models
        if models is None or not models.enabled(kind):
            self._json(503, {"error": "这类模型未配置。"})
            return
        sizes = self.headers.get_all("Content-Length") or []
        if (self.headers.get("Transfer-Encoding") is not None or len(sizes) != 1 or
                len(sizes[0]) > 8 or not sizes[0].isascii() or not sizes[0].isdigit() or
                self.headers.get_content_type() != "application/json"):
            self._json(400, {"error": "模型请求格式无效。"})
            return
        size = int(sizes[0])
        if not 0 < size <= limit:
            self._json(413, {"error": "这次模型请求太大。"})
            return
        try:
            self.connection.settimeout(10)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("Incomplete body")
            payload = json.loads(raw.decode("utf-8"), object_pairs_hook=distinct_json,
                                 parse_constant=invalid_number)
            messages = builder(payload)
        except (ValueError, UnicodeError, RecursionError, TypeError, TimeoutError):
            self._json(400, {"error": "模型输入不完整或超出支持范围。"})
            return
        try:
            result = parser(models.complete(kind, messages))
        except (ModelError, ContractError, ValueError, UnicodeError, RecursionError):
            self._json(502, {"error": "模型暂时未返回可用结果。"})
            return
        self._json(200, {"result": result})


def local_ipv4():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # Routing lookup only: connect() on a UDP socket sends no packet.
            sock.connect(("192.0.2.1", 9))
            return sock.getsockname()[0]
    except OSError:
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--lan", action="store_true", help="serve the app and configured model routes on a trusted LAN")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1–65535")
    models = ModelTransport.from_env(strict=False)
    if models.invalid_profiles:
        print("Invalid model profile(s): " + ", ".join(models.invalid_profiles) +
              ". Only those profiles were disabled; see MODELS.md.", flush=True)
    for kind in ("text", "vision"):
        print(f"Optional {kind} model: {'configured' if models and models.enabled(kind) else 'off'}", flush=True)
    if args.lan:
        ip = local_ipv4()
        print(f"Phone on same trusted Wi-Fi: http://{ip or '<computer LAN IP>'}:{args.port}/", flush=True)
    print(f"On this computer: http://127.0.0.1:{args.port}/", flush=True)
    print("Keep this window open while using the wardrobe. To stop: Ctrl+C.", flush=True)
    with ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", args.port), Handler) as server:
        server.models = models
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
