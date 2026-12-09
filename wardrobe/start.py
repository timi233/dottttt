"""Serve only this prototype's static app. Clothes never reach this process."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import socket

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
          "img-src 'self' data: blob:; connect-src https://api.open-meteo.com "
          "https://geocoding-api.open-meteo.com; base-uri 'none'; form-action 'none'; "
          "frame-ancestors 'none'; object-src 'none'")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._serve(False)

    def do_HEAD(self):
        self._serve(True)

    def _serve(self, head):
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
        self.send_response(200)
        for key, value in {
          "Content-Type": kind, "Content-Length": str(len(body)),
          "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
          "Referrer-Policy": "no-referrer", "Content-Security-Policy": POLICY,
        }.items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)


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
    parser.add_argument("--lan", action="store_true", help="explicitly expose only prototype assets to the local network")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1–65535")
    if args.lan:
        ip = local_ipv4()
        print(f"Phone on same trusted Wi-Fi: http://{ip or '<computer LAN IP>'}:{args.port}/", flush=True)
    print(f"On this computer: http://127.0.0.1:{args.port}/", flush=True)
    print("Keep this window open while using the wardrobe. To stop: Ctrl+C.", flush=True)
    with ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", args.port), Handler) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
