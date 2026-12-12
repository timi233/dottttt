"""Optional static UI and one bound view for the isolated enrollment fixture."""
import json
from pathlib import Path

from evidence.mobile.outbound_tls_roundtrip_fixture import PHONE
from mobile_first_party_send_bootstrap import BOOTSTRAP_ROUTE
from mobile_readonly_protocol import MobileWireReply, _DENIED, _reply


UI = "/_enrolled-ui/"
VIEW = UI + "view"
TITLE = "周末安排 · 续聊演练"
_ASSETS = {
    UI: ("index.html", "text/html; charset=utf-8"),
    UI + "style.css": ("style.css", "text/css; charset=utf-8"),
    UI + "flow.mjs": ("flow.mjs", "text/javascript; charset=utf-8"),
}
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
_ROOT = Path(__file__).resolve().parent / "enrolled_ui"


class EnrollmentPresentation:
    def __init__(self, selected):
        self.thread, self.title = selected["id"], selected["title"]
        self.assets = {route: (media, (_ROOT / filename).read_bytes()) for route, (filename, media) in _ASSETS.items()}

    def static(self, path):
        media, data = self.assets[path]
        return MobileWireReply(200, (
            ("Content-Type", media), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
            ("Content-Security-Policy", _CSP), ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
        ), data)

    def view(self, identity, headers, body):
        # The public shell never contains a conversation name, authority or
        # presence. Stock bootstrap verifies the browser owner/device/grant.
        # Then revalidate under the same fixture lock, before returning a
        # read-only projection of this exact relay. No new action credential.
        with identity._lock:
            boot = identity.browser(BOOTSTRAP_ROUTE, headers, body)
            if boot.status != 200:
                return _DENIED
            verified = json.loads(boot.body)
            with identity._live() as relay:
                if relay is None or verified["thread_id"] != identity.thread or identity.thread != self.thread:
                    return _DENIED
                status, view = relay.apply(PHONE + "status", {})
                if status != 200:
                    return _DENIED
                return _reply(200, json.dumps({
                    **verified, **view, "title": self.title, "turn": identity.turn,
                    "generation": identity._authority._generation,
                }, ensure_ascii=False, separators=(",", ":")).encode())
