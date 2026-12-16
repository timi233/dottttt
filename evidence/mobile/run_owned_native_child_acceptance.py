"""Linux black-box checks for the checked bootstrap and exact-child ownership.

Runs in separate PID and loopback-only network namespaces. It uses a fixture
child that executes the real bootstrap API on independently fixture-approved
metadata, not a registered or released native application. Product modules
cannot select an executable or start this child. No startup/default, desktop
UI, physical device, real-model, or release claim is made.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import select
import signal
import socket
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired, run as command
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

from evidence.mobile import launch_os_proof_support as qa
from evidence.mobile.run_standalone_coordinator_acceptance import DEPLOYMENT, DESKTOP, HOST, WORKSPACE
from evidence.mobile.test_outbound_transport_acceptance import _certificates, _der
from mobile_coordinator_device_proof import DesktopCertificatePin, enroll_desktop_certificate
from mobile_coordinator_inherited_review import open_inherited_operation_review
from mobile_coordinator_proposals import open_quarantined_operations
from mobile_coordinator_phone import open_coordinator_phone_adapter
from mobile_coordinator_operator import _anchor_pairing_wal
from mobile_sessions import MobileSessionStore
from mobile_coordinator_service import open_loopback_coordinator
from mobile_native_child_bootstrap import (NativeChildBootstrap, consume_native_child_bootstrap,
                                           seal_native_child_bootstrap)
from mobile_native_child_supervisor import own_prelaunched_native_child, prepare_native_child_channels
from mobile_native_operation_authority import open_native_operation_authority

need = qa.need


def read_profile(path):
    """QA-only separately approved source (created before BOOT, never read from it)."""
    need(path.is_absolute() and path.is_file() and not path.is_symlink(), "fixture profile not locally pinned")
    need(path.stat().st_uid == os.geteuid() and (path.stat().st_mode & 0o777) == 0o400,
         "fixture profile is not owner-read-only")
    doc = path.read_bytes()
    need(len(doc) <= 1024, "fixture profile exceeds bound")
    return NativeChildBootstrap(**json.loads(doc))


def before_boot_record(directory, assets, *, port=12345, device=None):
    profile = NativeChildBootstrap(DEPLOYMENT, DESKTOP, device or uuid4().hex, uuid4().hex, WORKSPACE, uuid4().hex,
                   f"https://{HOST}:{port}", sha256(_der(assets / "primary.pem")).hexdigest(),
                   sha256(_der(assets / "desktop.pem")).hexdigest(), float(monotonic() + 45))
    path = directory / "trusted-fixture-source.json"
    path.write_text(json.dumps(asdict(profile), separators=(",", ":")), encoding="utf-8")
    path.chmod(0o400)
    return path, read_profile(path)


def open_fd(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


def fixture_child(case, profile_path, boot, generation, operation):
    need(qa.confined(), "bootstrap test subprocess not in sealed namespaces")
    record = read_profile(Path(profile_path))
    enabled = True
    expected = record
    if case == "disabled":
        enabled = False
    elif case == "wrong_scope":
        expected = replace(record, thread_id=uuid4().hex)
    elif case == "role_swap":
        generation, operation = operation, generation
    elif case == "role_alias":
        operation = generation
    before, before_fds, before_listeners = qa.children(), qa.descriptors(os.getpid()), qa.listeners()
    found = consume_native_child_bootstrap(enabled=enabled, confirmed=True, expected=expected,
                                             bootstrap_fd=boot, generation_fd=generation, operation_fd=operation)
    summary = dict(accepted=found is not None, bootstrap_released=not open_fd(boot),
                   generation_remains=open_fd(generation), operation_remains=open_fd(operation),
                   extra_children=len(qa.children() - before),
                   added_fds=len(set(qa.descriptors(os.getpid())) - set(before_fds)),
                   added_listeners=len(qa.listeners() - before_listeners))
    print(json.dumps(summary, sort_keys=True), flush=True)
    if case in ("hold", "hold_and_exit"):
        message = sys.stdin.buffer.readline(8)
        if case == "hold_and_exit" and message == b"exit\n":
            raise SystemExit(7)
        if message == b"":
            raise SystemExit(0)
        raise SystemExit(2)


def _receive(child):
    need(bool(select.select((child.stdout,), (), (), 5)[0]), "test child did not report bounded bootstrap outcome")
    line = child.stdout.readline(1024)
    need(bool(line) and len(line) < 1024, "invalid child observation framing")
    return json.loads(line)


@contextmanager
def spawn_fixture(case, profile, boot, endpoints, marker_identity):
    # Positive check for actual close_fds; an unrelated inheritable marker is
    # OPEN in this process while the fixed QA subprocess is started.
    roles = (boot, *(endpoint.fileno() for endpoint in endpoints))
    proc = Popen(["/usr/bin/python3", "-B", __file__, "--fixture-child", case, str(profile),
                   *(str(fd) for fd in roles)], pass_fds=roles, stdin=PIPE, stdout=PIPE,
                 stderr=DEVNULL, close_fds=True, cwd=profile.parent)
    with closing(proc.stdin), closing(proc.stdout):
        held = {"transferred": False}
        try:
            result = _receive(proc)
            need(marker_identity not in qa.descriptors(proc.pid).values(), "unrelated inheritable FD leaked")
            yield proc, result, held
        finally:
            if not held["transferred"] and proc.poll() is None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=2)
                except TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)


@contextmanager
def bare_controls():
    with ExitStack() as stack:
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        second, other = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        for item in parent, child, second, other:
            stack.enter_context(item)
        yield (child, other)


def seal(record, endpoints):
    fd = seal_native_child_bootstrap(enabled=True, confirmed=True, expected=record,
                 generation_fd=endpoints[0].fileno(), operation_fd=endpoints[1].fileno())
    need(type(fd) is int and not os.get_inheritable(fd), "owner BOOT seal was not private/non-inheritable")
    return fd


def check(summary, *, allowed, boot_closed):
    need(summary == dict(accepted=allowed, bootstrap_released=boot_closed,
                         generation_remains=True, operation_remains=True, extra_children=0,
                         added_fds=0, added_listeners=0),
         "exact bootstrap acceptance, use or refusal did not match contract")


def bootstrap_cases(directory, assets, sentinel, marker_identity):
    profile, record = before_boot_record(directory, assets)
    start = qa.tree_fingerprint(directory)
    counted = 0
    for case in ("disabled", "wrong_scope", "role_swap", "role_alias", "unrecognized_fd", "unsealed", "shared_offset_replay"):
        with bare_controls() as endpoints, ExitStack() as owned:
            marker = None
            if case == "unrecognized_fd":
                marker = owned.enter_context(closing(profile.open("rb")))
                fd = marker.fileno()
            elif case == "unsealed":
                fd = os.memfd_create("dot-native-child-bootstrap-v1", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
                owned.callback(os.close, fd)
            else:
                fd = seal(record, endpoints)
                owned.callback(os.close, fd)
            if case == "shared_offset_replay":
                with spawn_fixture("hold", profile, fd, endpoints, marker_identity) as (proc, result, _held):
                    check(result, allowed=True, boot_closed=True)
                    need(open_fd(fd), "child closed producer's owned BOOT descriptor")
                    proc.stdin.close()
                    need(proc.wait(timeout=3) == 0, "fresh child could not leave")
            with spawn_fixture(case, profile, fd, endpoints, marker_identity) as (proc, result, _held):
                check(result, allowed=False, boot_closed=case not in {"disabled", "unrecognized_fd"})
                need(proc.wait(timeout=3) == 0, "invalid BOOT did not fail inertly")
                need(open_fd(fd) and all(endpoint.fileno() >= 3 for endpoint in endpoints),
                     "child invalid path took parent resource ownership")
            sentinel.unchanged()
            need(qa.tree_fingerprint(directory) == start, "invalid bootstrap touched fixture files")
            counted += 1
    return counted


def own_without_review(directory, assets, marker_identity, sentinel):
    profile, record = before_boot_record(directory, assets)
    with bare_controls() as endpoints, ExitStack() as cleanup:
        fd = seal(record, endpoints)
        cleanup.callback(os.close, fd)
        roles = {qa.fd_identity(item.fileno()) for item in endpoints}
        boot_identity = qa.fd_identity(fd)
        with spawn_fixture("hold", profile, fd, endpoints, marker_identity) as (process, result, held):
            check(result, allowed=True, boot_closed=True)
            child = qa.identity(process.pid)
            need(child is not None and child[0] == os.getpid() and process.pid != sentinel.proc.pid,
                 "fixture handle is not the exact waitable native child")
            fds = qa.descriptors(process.pid).values()
            need(roles.issubset(fds) and boot_identity not in fds, "BOOT/GEN/OP process fd disposition differs")
            need(own_prelaunched_native_child(enabled=False, confirmed=True, process=process,
                                             child_endpoints=endpoints) is None
                 and own_prelaunched_native_child(enabled=True, confirmed=True, process=process,
                                                child_endpoints=(endpoints[0], endpoints[0])) is None
                 and qa.identity(process.pid) == child and all(item.fileno() >= 3 for item in endpoints),
                 "disabled or malformed transfer altered live child/endpoints")
            owner = own_prelaunched_native_child(enabled=True, confirmed=True, process=process, child_endpoints=endpoints)
            need(owner is not None and owner.pid == process.pid, "product did not take exact child ownership")
            held["transferred"] = True
            with owner:
                need(all(item.fileno() == -1 for item in endpoints) and open_fd(fd),
                     "transfer did not close exactly the parent GEN/OP copies")
                with bare_controls() as second:
                    need(own_prelaunched_native_child(enabled=True, confirmed=True, process=process,
                                                     child_endpoints=second) is None
                         and all(item.fileno() >= 3 for item in second),
                         "same owned process admitted a second transfer")
                sentinel.unchanged()
                receipt = owner.close()
                need(receipt.operation_drain == "not_attached"
                     and receipt.process == "terminated_owned" and receipt.returncode == -signal.SIGTERM,
                     "precise ordinary child teardown had unexpected classification")
                need(owner.close() is receipt and qa.identity(owner.pid) is None,
                     "exact receipt not idempotent or child was not reaped")
            sentinel.unchanged()


@contextmanager
def actual_unarmed_reviewer(directory, assets):
    cert = DesktopCertificatePin(DEPLOYMENT, DESKTOP, WORKSPACE, sha256(_der(assets / "desktop.pem")).hexdigest())
    registry = directory / "registry"
    registry.mkdir(mode=0o700)
    need(enroll_desktop_certificate(enabled=True, confirmed=True, directory=registry, expected=cert),
         "fixture desktop cert was not locally enrolled")
    with ExitStack() as stack:
        path = directory / "test-phone-pair.sqlite"
        sessions = MobileSessionStore(path, WORKSPACE)
        stack.enter_context(closing(_anchor_pairing_wal(path)))
        stack.callback(sessions.revoke_all)
        coordinator = stack.enter_context(open_loopback_coordinator(enabled=True, confirmed=True, desktop_pin=cert,
            enrollment_directory=registry, server_name=HOST, certfile=assets / "primary.pem", keyfile=assets / "primary.key",
            client_ca_pem=(assets / "client.pem").read_text(), port=0))
        authority = open_native_operation_authority(enabled=True)
        gate = open_quarantined_operations(enabled=True, resolve=coordinator.resolve, operator=authority)
        need(coordinator.open_phone(confirmed=True, certfile=assets / "phone.pem", keyfile=assets / "phone.key",
             make_adapters=lambda endpoint, _resolve: open_coordinator_phone_adapter(
                 enabled=True, endpoint=endpoint, sessions=sessions, resolve=gate.resolve)),
             "disposable phone leg for trusted pairing did not start")
        claim = sessions.claim_invite(sessions.new_invite())
        pending = sessions.pending_pair()
        need(claim is not None and pending is not None and sessions.approve_pair(pending.pair_id, claim.comparison_code),
             "fixed synthetic device not paired explicitly")
        device = sessions.redeem_claim(claim.claim_secret)
        need(device is not None, "approved synthetic fixture pairing not redeemed")
        profile_dir = directory / "profile"
        profile_dir.mkdir(mode=0o700)
        path, record = before_boot_record(profile_dir, assets, port=coordinator.port, device=device.device_id)
        trusted = {key: getattr(record, key) for key in ("deployment", "desktop", "workspace", "device", "session", "thread_id")}
        stage = coordinator.stage_scope(trusted, expires=record.expires, derive_authorize=gate.derive_authorize, confirmed=True)
        need(stage is not None, "actual unarmed stage did not begin")
        channels = stack.enter_context(prepare_native_child_channels(enabled=True, confirmed=True, stage=stage))
        reviewer = open_inherited_operation_review(enabled=True, confirmed=True, quarantine=gate,
                       authority=authority, control=channels.operation_control, origin=coordinator.desktop_origin)
        need(reviewer is not None, "actual inherited native reviewer not available")
        yield path, record, reviewer, channels


def unknown_drain(directory, assets, marker_identity, sentinel):
    # Do not substitute a callback reporting True/False. The real typed
    # reviewer has its own GEN/OP sockets but this idle child emits no DRAINED.
    with actual_unarmed_reviewer(directory, assets) as (profile, record, reviewer, channels), ExitStack() as cleanup:
        endpoints = channels.child_endpoints
        # A same-parent real child can hold two valid, but unrelated, roles.
        # It cannot be mistaken for the reviewer-bound child by fd number.
        with bare_controls() as decoys, ExitStack() as decoy_resources:
            wrong_fd = seal(record, decoys)
            decoy_resources.callback(os.close, wrong_fd)
            with spawn_fixture("hold", profile, wrong_fd, decoys, marker_identity) as (wrong, result, _):
                check(result, allowed=True, boot_closed=True)
                need(own_prelaunched_native_child(enabled=True, confirmed=True, process=wrong,
                       channels=channels, inherited_review=reviewer) is None
                     and qa.identity(wrong.pid) is not None and all(item.fileno() >= 3 for item in endpoints),
                     "reviewer custody bound to wrong actual inherited descriptor identities")
        fd = seal(record, endpoints)
        cleanup.callback(os.close, fd)
        with spawn_fixture("hold_and_exit", profile, fd, endpoints, marker_identity) as (process, result, held):
            check(result, allowed=True, boot_closed=True)
            owner = own_prelaunched_native_child(enabled=True, confirmed=True, process=process,
                                                  channels=channels, inherited_review=reviewer)
            need(owner is not None, "ownership with actual typed reviewer was refused")
            held["transferred"] = True
            with owner:
                need(all(item.fileno() == -1 for item in endpoints), "GEN/OP parent duplicates still open")
                # Child independently exits on its ordinary QA read; do not
                # use the transferred Popen's wait/signal path to fake reaping.
                process.stdin.write(b"exit\n")
                process.stdin.flush()
                def exited_without_reaping():
                    try:
                        return Path(f"/proc/{owner.pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
                    except OSError:
                        return False
                qa.wait_for(exited_without_reaping, "fixed child did not actually exit")
                receipt = owner.close()
                need(receipt.operation_drain == "unconfirmed" and receipt.process == "exited"
                     and receipt.returncode == 7 and qa.identity(owner.pid) is None,
                     "owned exit incorrectly claimed matching operation DRAINED")
                need(owner.close() is receipt, "DRAINED status was not stable after repeated close")
            sentinel.unchanged()


def run():
    need(qa.confined(), "fresh PID and loopback-only network namespaces required")
    with TemporaryDirectory(prefix="dot-native-launch-os-qa-") as root:
        base = Path(root)
        assets = base / "assets"
        assets.mkdir(mode=0o700)
        _certificates(assets)
        command(["openssl", "req", "-new", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                 "-nodes", "-days", "1", "-subj", "/CN=Test disposable phone", "-addext", "subjectAltName=IP:127.0.0.1",
                 "-out", str(assets / "phone.pem"), "-keyout", str(assets / "phone.key")],
                stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, check=True, timeout=8)
        for key in assets.glob("*.key"):
            key.chmod(0o600)
        with qa.unrelated_sentinel() as sentinel, qa.ephemeral_fd_probe(base) as (_fd, marker_identity):
            original = qa.children()
            cases = []
            for name in ("codec", "owned", "unknown"):
                directory = base / name
                directory.mkdir(mode=0o700)
                cases.append(directory)
            refused = bootstrap_cases(cases[0], assets, sentinel, marker_identity)
            own_without_review(cases[1], assets, marker_identity, sentinel)
            unknown_drain(cases[2], assets, marker_identity, sentinel)
            sentinel.unchanged()
            need(qa.children() == original, "owned test children were not reaped exactly")
    print(json.dumps(dict(bootstrap_negative_cases=refused, exact_memfd_consumed=True,
                          owned_pidfd_terminated_and_reaped=True, transferred_endpoints_closed=True,
                          unconfirmed_drain_after_real_exit=True, wrong_child_role_inodes_refused=True,
                          unrelated_pid_listener_fd_unchanged=True,
                          fixed_application_entry_verified=False, physical_phone_verified=False,
                          invalid_bootstrap_created_no_fds_listeners_workers_or_workspace_files=True,
                          release_approved=False), sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--fixture-child":
        fixture_child(sys.argv[2], sys.argv[3], *(int(fd) for fd in sys.argv[4:]))
    else:
        run()
