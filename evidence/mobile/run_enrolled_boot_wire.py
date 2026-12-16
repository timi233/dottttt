"""Independent synthetic localhost wire check of enrolled metadata readiness."""
from contextlib import ExitStack, closing, contextmanager
import json
from pathlib import Path
import socket
import sqlite3
import ssl
from tempfile import TemporaryDirectory
from unittest.mock import patch

from assistant_store import AssistantStore
from evidence.mobile.run_enrolled_joined_egress_race import HANDSET_HOST
from evidence.mobile.run_enrolled_pairing_confirm_wire import ConfirmFixture, check, decode_complete, fixture_certs
from evidence.mobile.test_outbound_owner_process_ipc import _isolated
from mobile_enrolled_conversation_scope import open_enrolled_conversation_owner
from mobile_enrolled_pairing import ENROLLED_BOOTSTRAP_HEADER, ENROLLED_BOOTSTRAP_ROUTE, ENROLLED_COOKIE
from server import Workbench

_TITLE = "合成线程 · 仅原生本地预览"
_SENTINEL = "SYNTHETIC_PRIVATE_HISTORY_NOT_FOR_BOOT"
_OTHER = "SYNTHETIC_OTHER_UNSELECTED_THREAD"
_MODE = "enrolled_boot_wire"


def post_on_fresh_handset(fixture):
    req = ("POST " + ENROLLED_BOOTSTRAP_ROUTE + " HTTP/1.1\r\n"
           f"Host: {HANDSET_HOST}:{fixture.port}\r\nOrigin: {fixture.origin}\r\n"
           "Sec-Fetch-Mode: same-origin\r\nSec-Fetch-Site: same-origin\r\nSec-Fetch-Dest: empty\r\n"
           f"Content-Type: application/json\r\nContent-Length: 2\r\n{ENROLLED_BOOTSTRAP_HEADER}: v1\r\n"
           f"Cookie: {ENROLLED_COOKIE}={fixture.secret}\r\nConnection: close\r\n\r\n{{}}").encode("ascii")
    with socket.create_connection(("127.0.0.1", fixture.port), timeout=2) as raw:
        with fixture.right.wrap_socket(raw, server_hostname=HANDSET_HOST) as conn:
            check(conn.version() == "TLSv1.3" and not conn.session_reused, "expected fresh enrolled handshake")
            conn.sendall(req)
            packet = bytearray()
            while len(packet) < 4096:
                part = conn.recv(1024)
                if not part:
                    break
                packet.extend(part)
            check(0 < len(packet) < 4096, "missing or oversized enrolled readiness response")
            return bytes(packet)


def snapshot(path):
    tables = ("assistant_threads", "assistant_messages", "assistant_turn_operations",
              "assistant_mobile_turn_origins", "workbench_tasks")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        return tuple(tuple(db.execute(f"SELECT * FROM {name} ORDER BY 1")) for name in tables)


def observe(qa, fixture, scope_owner):
    query = {"metadata": 0, "unexpected_read": 0, "app_write": 0}
    boot_writes = []
    actual_tx = fixture.pairing._tx
    original_send = ssl.SSLSocket.send

    @contextmanager
    def tx(*args, **kwargs):
        with actual_tx(*args, **kwargs) as take:
            db, _ = take
            if kwargs.get("app") is scope_owner:
                def audit(action, table, field, database, _source):
                    if database == "app":
                        if action == sqlite3.SQLITE_READ:
                            if table == "assistant_threads" and type(field) is str and field.lower() in {"id", "created_at", "rowid"}:
                                query["metadata"] += 1
                            else:
                                query["unexpected_read"] += 1
                        elif action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
                            query["app_write"] += 1
                    return sqlite3.SQLITE_OK
                db.set_authorizer(audit)
            yield take

    def observe_send(sock, data, *args, **kwargs):
        result = original_send(sock, data, *args, **kwargs)
        if sock.server_side and sock.context is fixture.tls and b'"scope_ready"' in data:
            boot_writes.append((sock, result, len(data)))
        return result

    qa.enter_context(patch.object(fixture.pairing, "_tx", tx))
    qa.enter_context(patch.object(ssl.SSLSocket, "send", observe_send))
    return query, boot_writes


def verify():
    check(_isolated(), "sealed Linux private namespace required before synthetic keys or sockets")
    with TemporaryDirectory(prefix="dot-enrolled-boot-wire-") as directory, ExitStack() as qa:
        root = Path(directory)
        assets = root / "certs"
        assets.mkdir(mode=0o700)
        fixture_certs(assets)
        app_db = root / "synthetic-workspace.sqlite"
        app_db.touch(mode=0o600, exist_ok=False)
        model_probe = qa.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        model_probe.bind(("127.0.0.1", 0))
        model_probe.listen(2)
        model_probe.setblocking(False)
        app = qa.enter_context(closing(AssistantStore(app_db)))
        work = qa.enter_context(closing(Workbench(app_db, model="synthetic-inert",
                                                  model_port=model_probe.getsockname()[1])))
        selected = app.new_thread(_TITLE)["id"]
        other = app.new_thread(_OTHER)["id"]
        app.append(selected, "user", _SENTINEL)
        app.append(other, "assistant", _OTHER)
        before = snapshot(app_db)
        f = ConfirmFixture(qa, assets, root, _MODE)
        owner = open_enrolled_conversation_owner(enabled=True, confirmed=True,
                   listener=f.handle, assistant=app, workbench=work)
        check(owner is not None, "native owner did not bind the actual private workspace")
        qa.callback(owner.close)
        f.prepare_confirm()
        check(owner.phone() is None, "native target eligibility preceded actual enrolled confirmation")
        f.paired(f.confirm())
        f.latest(handoff="complete", committed=True)
        activated = f.active_exact()
        phone = owner.phone()
        check(phone is not None and phone.device_id == f.candidate[1], "confirmed exact handset not selectable")
        shown = owner.review(phone, selected)
        check(shown is not None and shown.thread == selected and shown.title == _TITLE,
              "native exact thread and title not shown")
        grant = owner.grant(shown, confirmed=True, duration=45)
        check(grant is not None and grant.thread == selected,
              "native explicit approval did not retain exact existing conversation")
        with ExitStack() as observations:
            sql, writes = observe(observations, f, owner)
            first = post_on_fresh_handset(f)
            second = post_on_fresh_handset(f)  # First real connection fully closed before reconnect.
            expected = {"state": "scope_ready", "thread_id": selected, "expires_at": grant.expires}
            for raw in (first, second):
                result = decode_complete(raw)
                check(result is not None and result[:2] == (200, expected) and b"set-cookie" not in result[2]
                      and other.encode("ascii") not in raw and _SENTINEL.encode("ascii") not in raw,
                      "readiness exposed other data or changed target")
            check(len(writes) == 2 and writes[0][0] is not writes[1][0]
                  and all(size == total > 0 for _, size, total in writes),
                  "readiness was not emitted on two different genuine TLS sockets")
        receipt = f.handle.latest()
        check(receipt is not None and receipt.target == ENROLLED_BOOTSTRAP_ROUTE
              and receipt.handoff == "complete" and not receipt.candidate_committed and not receipt.pairing_committed,
              "native readiness receipt was reported as a new pairing or was not written")
        check(sql["metadata"] > 0 and sql["unexpected_read"] == sql["app_write"] == 0
              and snapshot(app_db) == before and f.active_rows() == activated,
              "readiness read content, modified a conversation or renewed pairing")
        try:
            conn, _ = model_probe.accept()
        except BlockingIOError:
            pass
        else:
            conn.close()
            check(False, "readiness tried a configured synthetic model endpoint")
        check(owner.revoke(grant, confirmed=True) is True, "native exact scope was not cleanly revoked")
        check(f.handle.close() is True, "owned readiness/pairing listener did not close")
    print(json.dumps(dict(
        real_kernel_mutual_tls=True, committed_pairing_before_owner_thread_choice=True,
        exact_original_thread_metadata_after_disconnect=True, two_new_enrolled_tls_sockets=True,
        model_endpoint_connections=0, app_nonmetadata_reads=0, app_writes=0,
        chat_send_read_granted=False, browser_ui_verified=False, physical_phone_verified=False,
        release_approved=False,
    ), sort_keys=True), flush=True)


if __name__ == "__main__":
    verify()
