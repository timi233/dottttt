"""Disposable Linux comparison runner; not imported by the product."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import struct
import subprocess
import sys

import qwen3_4b_grounding_gate as qwen
import three_file_bilingual_gate as prior


MODEL_SHA = "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5"
MODEL_BYTES = 2497280256
RUNTIME_SHA = "bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea"
RUNTIME_BYTES = 28701820
CONTRACT_SHA = "3bf37818e79408e2d335c0c37a173942b43f24d70d56bd36d3c6407aac77acf7"
WORKBENCH_PINS = {
    "observatory": "d70491fa2696032eac2cf9250892342d68805b86450ceacbc5038ef88b25fb12",
    "market": "7b0f5c1461adddafa51e1ffd18dfcf1cfc26e2ba5a7f8535785e028fd62efd7d",
}
STATES = ("unsaved_baseline", "saved", "edited_after_restart", "deleted_after_restart")
PHASES = ("initial", "edited_after_restart", "deleted_after_restart")
LANGS, LABELS = ("zh", "en"), ("SALUTE", "LAYOUT", "BEVERAGE")
FIXTURE_KEYS = tuple(f"{state}-{lang}" for state in STATES for lang in LANGS)
MEMORY_VERIFICATION_FILES = (
    "fixed-plan.json", "memory-gate-results.jsonl", "memory-gate-summary.json",
    *(key + ".json" for key in FIXTURE_KEYS),
    *(phase + "-checkpoint.json" for phase in PHASES),
    *(f"{phase}-{process}-exit.json" for phase in PHASES for process in ("app", "model")),
)


def ensure(ok, error):
    if not ok:
        raise ValueError(error)


def canonical(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()


def read(path, maximum=2 * 1024 * 1024):
    ensure(path.is_file() and not path.is_symlink(), f"evidence file missing or linked: {path.name}")
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    ensure(len(raw) <= maximum, f"evidence file exceeds bound: {path.name}")
    return raw


def document(path):
    return json.loads(read(path))


def save(path, value):
    qwen.atomic_write_once(path, canonical(value))


def frozen():
    raw = read(Path(__file__).with_name("qwen_memory_contract.json"), 16 * 1024)
    ensure(qwen.digest(raw) == CONTRACT_SHA, "memory contract differs")
    contract = json.loads(raw)
    ensure(set(contract["request_sha256"]) == set(FIXTURE_KEYS), "missing frozen memory request")
    a = {packet["id"]: (packet, requests["A"]) for packet, _, _, requests in prior.fixtures()}
    ensure({key: qwen.digest(row[1]) for key, row in a.items()} == WORKBENCH_PINS, "Workbench wire changed")
    return contract, a


def plan(mode):
    ensure(mode in ("real", "synthetic"), "unknown comparison evidence mode")
    return {"version": 1, "mode": mode, "model_sha256": MODEL_SHA, "model_bytes": MODEL_BYTES,
            "runtime_sha256": RUNTIME_SHA, "runtime_bytes": RUNTIME_BYTES,
            "workbench_request_sha256": WORKBENCH_PINS, "memory_contract_sha256": CONTRACT_SHA,
            "parameters": {"cpu_threads": 4, "context": 4096, "temperature": 0, "seed": 7, "thinking": False}}


def source_proof(root, contract):
    ensure(root.is_dir() and root.resolve(strict=True) == root and not root.is_symlink(),
           "memory source must be its exact canonical export")
    digest, count = hashlib.sha256(), 0
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        ensure(not path.is_symlink(), "memory source cannot contain links")
        if path.is_dir():
            continue
        name = path.relative_to(root).as_posix().encode()
        digest.update(name + b"\0" + hashlib.sha256(read(path)).digest())
        count += 1
    ensure(count == contract["source_files"] and digest.hexdigest() == contract["source_export_sha256"],
           "memory source export changed")


def companion_proof(path, contract):
    raw = read(path, 256 * 1024)
    ensure(qwen.digest(raw) == contract["harness_sha256"], "memory harness differs from audited bytes")
    return raw


def private_loopback_namespace():
    parent = os.environ.get("DOT_TEST_PARENT_NETNS", "")
    try:
        current = os.readlink("/proc/self/ns/net")
        ensure(re.fullmatch(r"net:\[\d+\]", parent) and re.fullmatch(r"net:\[\d+\]", current)
               and parent != current, "blocked: requires a distinct Linux network namespace")
        interfaces = [row.split(":", 1)[0].strip()
                      for row in Path("/proc/net/dev").read_text().splitlines()[2:]]
        ipv4 = Path("/proc/net/route").read_text().splitlines()
        ipv6 = [row.split() for row in Path("/proc/net/ipv6_route").read_text().splitlines()]
    except OSError as exc:
        raise ValueError("blocked: cannot inspect isolated namespace interfaces and routes") from exc
    # Some managed kernels return zero lines before lo is enabled;
    # either representation must contain no route data at all.
    no_ipv4_routes = not ipv4 or (len(ipv4) == 1 and ipv4[0].split()[:4] ==
                                  ["Iface", "Destination", "Gateway", "Flags"])
    ensure(interfaces == ["lo"] and no_ipv4_routes and all(row and row[-1] == "lo" for row in ipv6),
           "blocked: namespace must have only loopback and no external routes")


def verify_loopback(*, prepare=False):
    """Never set flags unless explicitly preparing an already sealed namespace."""
    private_loopback_namespace()
    if prepare:
        try:
            qwen.configure_loopback()  # Existing bounded Linux ioctl, hard-coded interface lo.
        except OSError as exc:
            raise ValueError("blocked: cannot enable lo inside this isolated namespace") from exc
    private_loopback_namespace()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
            flags, = struct.unpack_from("H", fcntl.ioctl(conn, 0x8913, struct.pack("16sH14s", b"lo", 0, b"")), 16)
            ensure(flags & 1, "blocked: lo is down; prepare it inside the same isolated namespace first")
            conn.bind(("127.0.0.1", 0))
            host, port = conn.getsockname()
            ensure(host == "127.0.0.1" and 1 <= port <= 65535,
                   "blocked: cannot bind exact local endpoint in this namespace")
    except OSError as exc:
        raise ValueError("blocked: cannot bind exact local endpoint in this namespace") from exc


def verified_assets(path):
    ensure(path.is_dir() and not path.is_symlink() and path.resolve(strict=True) == path,
           "pinned assets require a canonical directory")
    ensure((path / "runner.tgz").stat().st_size == RUNTIME_BYTES, "wrong runner archive size")
    ensure(qwen.RUNNER_SHA == RUNTIME_SHA, "runner digest drift")
    prior.MODEL_SHA, prior.MODEL_BYTES = MODEL_SHA, MODEL_BYTES
    prior.verify_runtime(path)  # Hash both archives and verify each executable/lib against the pinned tar.
    ensure(qwen.MODEL_SHA == MODEL_SHA and qwen.MODEL_BYTES == MODEL_BYTES, "wrong model asset selected")


@contextmanager
def locked_output(root, published_plan, resume):
    root.mkdir(mode=0o700, exist_ok=resume)
    ensure(root.is_dir() and root.resolve(strict=True) == root and not root.is_symlink(),
           "result directory must be local canonical evidence path")
    ensure(root.stat().st_uid == os.geteuid() and root.stat().st_mode & 0o077 == 0,
           "evidence directory must be private")
    fd = os.open(root / "comparison.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        initial = root / "plan.json"
        if initial.exists() or initial.is_symlink():
            ensure(resume and read(initial) == canonical(published_plan), "resume plan differs")
        else:
            # Never adopt existing orphan evidence without its complete plan.
            ensure({path.name for path in root.iterdir()} == {"comparison.lock"}, "untracked evidence exists")
            save(initial, published_plan)
        yield fd
    finally:
        os.close(fd)


def attach_result(key, packet, raw, run_id):
    ensure(raw["request_sha256"] == WORKBENCH_PINS[key], "Workbench response bound to a different input")
    ensure(raw["startup_thinking_disabled"] is True, "unexpected thinking configuration")
    strict = prior.score(prior.usable(raw), packet)
    return {"version": 1, "run": run_id, "case": key, "raw": raw, "score": strict}


def do_workbench(root, run_id, fixtures, runner):
    scores = {}
    for key, (packet, request) in fixtures.items():
        path = root / f"workbench-A-{key}.json"
        if path.exists() or path.is_symlink():
            row = document(path)
            ensure(row == attach_result(key, packet, row["raw"], run_id), "saved Workbench result failed verification")
        else:
            row = attach_result(key, packet, runner(key, request), run_id)
            save(path, row)
        scores[key] = row["score"]
    return scores


def verify_memory(attempt, contract):
    """Recheck one complete attempt; never aggregate turns from other paths."""
    data = attempt / "evidence"
    retained = document(data / "fixed-plan.json")
    for key in ("questions", "states"):
        ensure(retained[key] == contract[key], "memory fixture changed")
    ensure(retained.get("revision") == contract["memory_revision"] and retained.get("tree") == contract["memory_tree"]
           and retained.get("model_sha256") == MODEL_SHA and retained.get("model_bytes") == MODEL_BYTES
           and retained.get("runner_archive_sha256") == RUNTIME_SHA
           and retained.get("model_alias") == "dot-offline-granite-memory-fixture"
           and retained.get("max_planned_model_calls") == 8
           and retained.get("isolation") == {"distinct_namespace": True, "external_routes": 0, "interfaces": ["lo"]}
           and retained.get("runtime_parameters") == {"threads": 4, "GPU_layers": 0, "context": 4096,
                                                     "temperature": 0, "seed": 7, "thinking": False},
           "memory model/runtime/state identity changed")
    ensure(not (data / "gate-failure.json").exists(), "memory attempt has runtime failure")
    summary = document(data / "memory-gate-summary.json")
    ensure(summary.get("recorded_answers") == 8 and summary.get("all_planned") is True
           and summary.get("revision") == contract["memory_revision"] and summary.get("tree") == contract["memory_tree"],
           "memory attempt incomplete")
    checks = summary["checkpoints"]
    ensure([row["phase"] for row in checks] == list(PHASES), "memory restart phases incomplete")
    for process in ("app", "model"):
        ensure(len({row[process + "_pid"] for row in checks}) == 3, "memory processes were reused")
    for row in checks:
        phase = row["phase"]
        ensure(document(data / (phase + "-checkpoint.json")) == row and row.get("same_db") is True
               and row.get("app_port_closed") is True and row.get("model_port_closed") is True
               and row.get("unclaimed_model_calls") == 0, "memory restart proof differs")
        for process in ("app", "model"):
            stopped = document(data / f"{phase}-{process}-exit.json")
            ensure(stopped.get("exit_code") == 0 and stopped.get("forced_kill") is False, "memory process did not exit cleanly")
    rows = [document(data / (key + ".json")) for key in FIXTURE_KEYS]
    bundled = [json.loads(line) for line in read(data / "memory-gate-results.jsonl").splitlines()]
    ensure(rows == bundled, "memory aggregate differs from individual turns")
    correct = data_ok = 0
    for key, row in zip(FIXTURE_KEYS, rows, strict=True):
        state, lang = key.rsplit("-", 1)
        notes, gold = contract["states"][state]
        ensure(row["stage"] == state and row["language"] == lang and row["expected"] == gold
               and row["expected_memory"] == notes and row["question"] == contract["questions"][lang],
               "memory turn fixture differs")
        ensure(row["model_calls_for_turn"] == 1 and len(row["wire_records"]) == 1,
               "memory turn lacks one actual response witness")
        (wire,) = row["wire_records"]
        request = qwen.digest(wire["request_json_exact"].encode())
        ensure(request == wire["request_sha256"] == contract["request_sha256"][key], "memory request bytes changed")
        response = wire["response_json_exact"]
        ensure(qwen.digest(response.encode()) == wire["response_sha256"], "memory response digest changed")
        reply, = json.loads(response)["choices"]
        literal = reply["message"]["content"]
        gate_ok = (wire["status"] == 200 and reply["finish_reason"] == "stop" and type(literal) is str
                   and not reply["message"].get("reasoning_content") and not row["app_errors"]
                   and row["app_turn"]["state"] == "complete" and row.get("reply") == literal == row["app_reply"]
                   and sorted(note["text"] for note in row["visible_memory"]) == sorted(notes))
        raw_answer = "\n".join(f"{label}: {gold[label]}" for label in LABELS)
        good = gate_ok and literal.splitlines() == raw_answer.splitlines()
        ensure(row["eligible"] is good, "saved memory score differs")
        data_ok += int(gate_ok)
        correct += int(good)
    ensure(correct == summary["strict_passes"], "memory summary score differs")
    db = attempt / "home" / "memory-fixture.sqlite"
    ensure(db.is_file() and not db.is_symlink(), "isolated memory database missing")
    from contextlib import closing
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as sql:
        ensure(sql.execute("SELECT text FROM assistant_memory").fetchall()
               == [(contract["states"]["deleted_after_restart"][0][0],)], "memory deletion not reflected on disk")
        ensure(sql.execute("SELECT count(*) FROM assistant_turn_operations WHERE state='complete'").fetchone()
               == (8,), "memory database has wrong completed turn count")
    hashes = {name: qwen.digest(read(data / name)) for name in MEMORY_VERIFICATION_FILES}
    return {"data_path": data_ok, "strict_answers": correct, "sha256": hashes}


def do_memory(root, run_id, contract, runner, verifier=verify_memory):
    attempts = sorted(root.glob("memory-*"))
    for idx, path in enumerate(attempts, 1):
        ensure(path.name == f"memory-{idx:03d}" and path.is_dir() and not path.is_symlink(),
               "unexpected memory attempt path")
        started = path / "started.json"
        if not started.exists() and not started.is_symlink():
            ensure(not any(path.iterdir()), "untracked memory attempt data")
            continue  # Interruption between directory creation and atomic reservation.
        ensure(document(started) == {"run": run_id, "attempt": idx}, "memory attempt identity differs")
        done = path / "sealed.json"
        if done.exists() or done.is_symlink():
            ensure(idx == len(attempts), "cannot select across different memory attempts")
            item = document(done)
            ensure(item == {"run": run_id, "attempt": idx, "result": verifier(path, contract)},
                   "sealed memory evidence changed")
            return item["result"]
        # No per-turn record, DB or aggregate from an incomplete prior
        # lifetime is shared with the next attempt, even if all eight files
        # happen to exist but the final audit did not seal them.
    idx = len(attempts) + 1
    ensure(idx <= 16, "too many incomplete memory attempts")
    attempt = root / f"memory-{idx:03d}"
    attempt.mkdir(mode=0o700)
    save(attempt / "started.json", {"run": run_id, "attempt": idx})
    runner(attempt)
    result = verifier(attempt, contract)
    save(attempt / "sealed.json", {"run": run_id, "attempt": idx, "result": result})
    return result


def compare(root, mode, resume, attachment_runner, memory_runner, memory_verifier=verify_memory):
    contract, a = frozen()
    declared = plan(mode)
    run_id = qwen.digest(canonical(declared))
    with locked_output(root, declared, resume) as lock:
        completed = root / "summary.json"
        if completed.exists() or completed.is_symlink():
            attempts = sorted(root.glob("memory-*"))
            ensure(attempts and (attempts[-1] / "sealed.json").is_file()
                   and all((root / f"workbench-A-{key}.json").is_file() for key in a),
                   "completed comparison lacks original evidence")
        result = do_workbench(root, run_id, a, attachment_runner)
        memory = do_memory(root, run_id, contract, lambda attempt: memory_runner(attempt, lock), memory_verifier)
        a_pass = all(row["well_formed"] and row["facts_joint"] == row["facts_total"] == 5
                     and row["absent_correct"] and row["ambiguous_correct"] and row["wrong_fact_assertions"] == 0
                     for row in result.values())
        passed = a_pass and memory["data_path"] == memory["strict_answers"] == 8
        report = {"run": run_id, "mode": mode, "workbench": result, "memory": memory,
                  "candidate_met_fixture_threshold": passed if mode == "real" else False}
        if completed.exists() or completed.is_symlink():
            ensure(document(completed) == report, "comparison summary changed")
        else:
            save(completed, report)
        return report


# Run the exact existing audited memory harness in a new interpreter, so its
# imports come from its own pinned historic application tree, not the newer
# Workbench process. The raw bytes are checked again before Python runs them.
_MEMORY_CHILD = r"""
import hashlib, os, pathlib, sys
attempt, path, assets, harness_sha, model_sha, model_bytes = sys.argv[1:]
attempt = pathlib.Path(attempt)
with open(path, "rb") as original:
    source = original.read(262145)
if len(source) > 262144 or hashlib.sha256(source).hexdigest() != harness_sha:
    raise SystemExit("audited companion mismatch")
if os.readlink("/proc/self/ns/net") == os.environ["DOT_TEST_PARENT_NETNS"]:
    raise SystemExit("expected isolated namespace")
os.umask(0o077)
virtual = str(attempt / "run_memory_gate.py")
sys.argv = [virtual, assets]
settings = {"__file__": virtual, "__name__": "_first_party_model_memory_replay"}
exec(compile(source, virtual, "exec"), settings)
settings["MODEL_SHA"] = model_sha
settings["MODEL_BYTES"] = int(model_bytes)
settings["run"]()
"""


def real_memory_runner(attempt, lock, *, assets, memory_driver, memory_source, contract):
    source_proof(memory_source, contract)
    companion_proof(memory_driver, contract)
    shutil.copytree(memory_source, attempt / "src")
    source_proof(attempt / "src", contract)
    (attempt / "home").mkdir(mode=0o700)
    (attempt / "evidence").mkdir(mode=0o700)
    qwen.atomic_write_once(attempt / "verified-tree.txt", (contract["memory_tree"] + "\n").encode())
    env = {"PATH": "/usr/bin:/bin", "HOME": str(attempt / "home"), "LANG": "C.UTF-8",
           "DOT_TEST_PARENT_NETNS": os.environ["DOT_TEST_PARENT_NETNS"]}
    with (attempt / "worker.log").open("xb") as log:
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", _MEMORY_CHILD, str(attempt), str(memory_driver),
                                  str(assets), contract["harness_sha256"], MODEL_SHA, str(MODEL_BYTES)],
                                 env=env, cwd=attempt, stdout=log, stderr=subprocess.STDOUT,
                                 pass_fds=(lock,), start_new_session=True)
        try:
            ensure(child.wait(timeout=1200) == 0, "memory worker did not finish cleanly")
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-loopback", action="store_true",
                        help="enable only lo in a verified fresh namespace and stop before reading assets")
    parser.add_argument("--run", action="store_true", help="authorized real run only, not the default")
    parser.add_argument("--confirm-isolated-qwen-comparison", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--memory-driver", type=Path,
                        default=Path(__file__).with_name("qwen_audited_memory_gate.py"))
    parser.add_argument("--memory-source", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions required in companion harnesses")
    os.umask(0o077)
    if args.prepare_loopback:
        if args.run or args.resume or args.confirm_isolated_qwen_comparison or any((args.assets, args.out, args.memory_source)):
            parser.error("loopback preparation does not accept inference or output inputs")
        try:
            verify_loopback(prepare=True)
        except ValueError as exc:
            parser.error(str(exc))
        print("isolated namespace verified; lo up; exact local bind and close confirmed; no inference")
        return
    contract, a = frozen()
    if not args.run:
        if args.resume or args.assets is not None or args.out is not None:
            parser.error("freeze mode does not accept runtime inputs")
        if args.memory_driver is not None:
            companion_proof(args.memory_driver, contract)
        if args.memory_source is not None:
            source_proof(args.memory_source, contract)
        print(canonical({"plan": plan("real"), "memory_requests": contract["request_sha256"],
                         "validated_a_cases": list(a), "inference": "not run"}).decode(), end="")
        return
    if not args.confirm_isolated_qwen_comparison or not all((args.assets, args.out, args.memory_driver,
                                                              args.memory_source)):
        parser.error("real run requires explicit confirmation, verified inputs and a durable isolated directory")
    try:
        verify_loopback()
    except ValueError as exc:
        parser.error(str(exc))  # No ambient network, privilege or route fallback.
    home = Path(os.environ["HOME"]).resolve(strict=True)
    ensure(home.is_dir() and not any(home.iterdir()), "a dedicated empty HOME is required")
    companion_proof(args.memory_driver, contract)
    source_proof(args.memory_source, contract)
    verified_assets(args.assets)
    ensure(args.out.is_absolute() and args.out == args.out.resolve()
           and args.assets not in args.out.parents and args.out != args.assets, "use a separate canonical output")
    # Model process inherits only this isolated experiment environment.
    keep = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
            "DOT_TEST_PARENT_NETNS": os.environ["DOT_TEST_PARENT_NETNS"]}
    os.environ.clear()
    os.environ.update(keep)
    print(canonical(compare(args.out, "real", args.resume,
                            lambda key, request: qwen.run("workbench-A-" + key, request, args.out),
                            lambda attempt, lock: real_memory_runner(
                                attempt, lock, assets=args.assets, memory_driver=args.memory_driver,
                                memory_source=args.memory_source, contract=contract))).decode(), end="")


if __name__ == "__main__":
    main()
