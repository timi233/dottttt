"""Actual pre-feature BLE-free loopback control on the frozen BOOT source."""
from contextlib import ExitStack
import json
from pathlib import Path
import socket
import ssl
from tempfile import TemporaryDirectory

from evidence.mobile.run_enrolled_joined_egress_race import HANDSET_HOST
from evidence.mobile.run_enrolled_pairing_confirm_wire import ConfirmFixture, check, decode_complete, fixture_certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, ENROLLED_COOKIE
from mobile_enrolled_phone_request import PhoneRequestAction as Action

from evidence.mobile.enrolled_text_evidence_fixture import (
    CURRENT_MOBILE_OPERATION, CURRENT_TEXT, seeded_desktop, unchanged,
)


def fresh_request(fixture, route, fields, *, header=None, cookie=None, client=None):
    """One ordinary HTTPS request from the previously paired synthetic phone."""
    body = json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    envelope = (f"POST {route} HTTP/1.1\r\nHost: {HANDSET_HOST}:{fixture.port}\r\nOrigin: {fixture.origin}\r\n"
                "Sec-Fetch-Site: same-origin\r\nSec-Fetch-Mode: same-origin\r\nSec-Fetch-Dest: empty\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n")
    if header is not None:
        envelope += f"{header[0]}: {header[1]}\r\n"
    if cookie is not None:
        envelope += f"Cookie: {ENROLLED_COOKIE}={cookie}\r\n"
    with socket.create_connection(("127.0.0.1", fixture.port), timeout=3) as raw:
        with (client or fixture.right).wrap_socket(raw, server_hostname=HANDSET_HOST) as tls:
            check(tls.version() == "TLSv1.3" and not tls.session_reused, "not a fresh isolated TLS request")
            tls.sendall((envelope + "\r\n").encode("ascii") + body)
            output = bytearray()
            while len(output) < 8192:
                try:
                    part = tls.recv(1024)
                except (ssl.SSLEOFError, ConnectionResetError):
                    break
                if not part:
                    break
                output.extend(part)
            check(len(output) < 8192, "unexpected response bound")
            return bytes(output)


def verify():
    check(_isolated(), "sealed offline namespace required before generating keys or binding sockets")
    with TemporaryDirectory(prefix="dot-enrolled-unsent-control-") as temp, ExitStack() as stack:
        root = Path(temp)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        paired = ConfirmFixture(stack, assets, root, "pre_send_control")
        app, work, witness = stack.enter_context(seeded_desktop(root / "native.sqlite"))
        owner = open_enrolled_conversation_owner(enabled=True, confirmed=True,
                    listener=paired.handle, assistant=app, workbench=work)
        check(owner is not None, "actual native BOOT scope owner unavailable")
        stack.callback(owner.close)
        paired.prepare_confirm()

        def control(stage):
            for tag in (Action.SEND.value, "/api/mobile/enrolled/chat/send"):
                out = fresh_request(paired, tag, {"operation_id": CURRENT_MOBILE_OPERATION, "text": CURRENT_TEXT},
                                    header=(ENROLLED_BOOTSTRAP_HEADER, "v1"), cookie=paired.secret)
                check(out == b"", f"{stage}: pre-feature SEND unexpectedly routed")
            check(unchanged(witness), f"{stage}: pre-feature SEND affected original desktop or a second thread")

        control("provisional")
        paired.paired(paired.confirm())
        control("confirmed_pair_only")
        review = owner.review(owner.phone(), witness.selected)
        scope = owner.grant(review, confirmed=True, duration=60)
        check(scope is not None, "native share source control not established")
        ready = decode_complete(fresh_request(paired, ENROLLED_BOOTSTRAP_ROUTE, {},
                                header=(ENROLLED_BOOTSTRAP_HEADER, "v1"), cookie=paired.secret))
        check(ready is not None and ready[:2] == (200, {"state": "scope_ready",
              "thread_id": witness.selected, "expires_at": scope.expires}), "positive BOOT control unavailable")
        control("with_explicit_boot_share")
        check(owner.revoke(scope, confirmed=True) and paired.handle.close() and unchanged(witness),
              "closing source control affected desktop history/work")
    print(json.dumps({"paired_then_shared_control": True, "pre_feature_send_attempts": 6,
                      "app_changed": False, "mobile_send_delivered": False, "model_run": False}),
          flush=True)


if __name__ == "__main__":
    verify()
