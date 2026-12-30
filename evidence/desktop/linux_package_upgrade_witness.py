"""Ubuntu and Arch package A->B->A evidence for CI's disposable runtime only.

The two version suffixes are strictly test-only; normal package metadata is not
changed. Nothing is installed by this driver. The existing isolated CI package
manager performs the two changes via fixed checkpoints, while this driver runs
as its unprivileged fixture user. No product imports during installed replay.
"""
import argparse
import base64
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import runpy
import select
import sqlite3
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frozen_unix_acceptance as qa
import linux_package_acceptance as package

VERSIONS = {"A": "0.1.0+qa.1", "B": "0.1.0+qa.2"}
BINARY = Path("/opt/dottttt/Dottttt")
FIRST = "合成升级记录：核对交接原件。"
MEMORY = "升级前合成笔记\n保留第二行与空格。"
NEW_MEMORY = "B 版本新增合成笔记\n回退后仍应保留。"
FIXTURES = [
    ("交接.txt", "合成内容\r\n  封签号：UPG-49216  \r\n结束".encode(), "  封签号：UPG-49216  "),
    ("核验.txt", "合成内容\n登记号：TST-036\n结束".encode(), "登记号：TST-036"),
]
PROMPT = "查原文字段：封签号、登记号"


def build(builder, stage, output, slot):
    """Use the existing builder in a fresh process, overriding only QA version."""
    if builder.name == "build_arch.py" and output.name.endswith(".pkg.tar.zst"):
        fn = runpy.run_path(str(builder))["build_arch"]
        scope = fn.__globals__
        qa.require(scope["PKGVER"] == "0.1.0-1", "unexpected production Arch package version")
        scope["PKGVER"] = VERSIONS[slot] + "-1"
        return fn(stage, output)
    qa.require(builder.name == "build_deb.py" and output.name.endswith(".deb"),
               "unexpected QA package builder or output")
    fn = runpy.run_path(str(builder))["build"]
    scope = fn.__globals__
    qa.require(scope["VERSION"] == "0.1.0" and scope["CONTROL"].count(b"Version: 0.1.0\n") == 1,
               "unexpected production package version")
    scope["VERSION"] = VERSIONS[slot]
    scope["CONTROL"] = scope["CONTROL"].replace(b"Version: 0.1.0\n",
                                          f"Version: {VERSIONS[slot]}\n".encode("ascii"))
    return fn(stage, output)


def inspect(artifact, slot, installed=False, *, scratch=None):
    """All existing payload, metadata and installed-file checks still apply."""
    qa.require(package.VERSION == "0.1.0", "unexpected production verifier version")
    try:
        package.VERSION = VERSIONS[slot]
        with TemporaryDirectory(prefix="qa-package-version-", dir=Path.home().resolve() if scratch is None else scratch) as directory:
            metadata, exe = package.inspect(artifact, Path(directory), installed_root="/" if installed else None)
            qa.require(metadata["version"] == VERSIONS[slot] + ("-1" if artifact.name.endswith(".pkg.tar.zst") else ""),
                       "wrong QA package version")
            return metadata | {"executable_sha256": sha256(exe.read_bytes()).hexdigest()}
    finally:
        package.VERSION = "0.1.0"


def call(port, path, body=None, *, status=200, raw=False):
    headers = {"Content-Type": "application/json",
               "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as c:
        c.request("GET" if body is None else "POST", path, None if body is None else
                  json.dumps(body, ensure_ascii=False).encode(), headers)
        r = c.getresponse()
        data = r.read(1024 * 1024 + 1)
        qa.require(r.status == status and len(data) <= 1024 * 1024,
                   f"synthetic request failed: {path}, HTTP {r.status}")
        return data if raw else json.loads(data)


def seed(port):
    qa.require(call(port, qa.BASE)["threads"] == [], "workspace is not new")
    tid = call(port, qa.BASE + "/threads", {"title": "原生包升级回退合成验收"})["id"]
    route = qa.BASE + "/threads/" + tid
    request_id = uuid4().hex
    manifest = [{"filename": name, "sha256": sha256(raw).hexdigest()} for name, raw, _ in FIXTURES]
    batch = call(port, route + "/attachment-batches",
                 {"request_id": request_id, "instruction": PROMPT, "expected": len(manifest), "files": manifest},
                 status=201)
    task = "/api/tasks/" + batch["batch_id"]
    for i, (name, raw, _) in enumerate(FIXTURES):
        call(port, task + "/files", {"event_id": f"{request_id}:{i}", "filename": name,
                                      "data": base64.b64encode(raw).decode("ascii")})
    def complete():
        row = call(port, task)
        qa.require(row["state"] != "failed", "synthetic attachment task failed")
        return row if row["state"] == "complete" else None
    result = qa.await_condition(complete, "verified attachment report", 5)["result"]
    qa.require(result["mode"] == "literal-fields" and result["files"] == manifest,
               "attachment mode or manifest differs")
    for i, (name, raw, line) in enumerate(FIXTURES, 1):
        start = raw.index(line.encode())
        mark = f"附件 {i} · {name} · 第 2 行 · UTF-8 字节 [{start},{start + len(line.encode())})\n原文：{line}\n"
        qa.require(mark in result["text"] and "SHA-256：" + sha256(raw).hexdigest() in result["text"],
                   "exact attachment source verification failed")
    md = call(port, task + "/result.md", raw=True)
    qa.require(result["text"].encode() in md, "download is not the verified result")
    memory = call(port, qa.BASE + "/memory", {"text": MEMORY})
    qa.require(memory["text"] == MEMORY, "multiline memory differs")
    messages = call(port, route, {"text": FIRST})["messages"]
    qa.require(any(x["role"] == "user" and x["text"] == FIRST for x in messages), "conversation missing")
    return route, messages, task, result, md, memory


def verify(port, witness, extra=None):
    route, messages, task, result, md, memory = witness
    expected = {memory["id"]: memory}
    if extra is not None:
        expected[extra["id"]] = extra
    status = call(port, qa.BASE)
    qa.require(status["model_enabled"] is False and
               {x["id"]: x for x in status["memory"]} == expected, "memory or offline setting differs")
    qa.require(call(port, route)["messages"] == messages, "conversation differs")
    qa.require(call(port, task)["result"] == result and call(port, task + "/result.md", raw=True) == md,
               "verified report or exported bytes differ")


def checkpoint(ready, expected):
    print(ready, flush=True)
    qa.require(select.select([sys.stdin], [], [], 90)[0] and os.read(0, 64) == expected,
               "unexpected package-manager checkpoint")


def replay(a, b, distro="ubuntu"):
    qa.require(sys.platform == "linux" and os.geteuid() != 0 and a != b
               and all(re.fullmatch("[a-f0-9]{64}", x) for x in (a, b)), "invalid QA replay")
    import platform
    release = platform.freedesktop_os_release()
    qa.require(platform.machine() == "x86_64" and release.get("ID") == distro and
               (distro == "arch" or release.get("VERSION_ID") == "24.04"),
               "unexpected native upgrade distro")
    qa.loopback_only_linux()
    def identity(expected):
        qa.require(BINARY.resolve(strict=True) == BINARY and BINARY.is_file()
                   and os.access(BINARY, os.X_OK) and not os.access(BINARY, os.W_OK),
                   "expected immutable installed executable")
        with BINARY.open("rb") as f:
            qa.require(f.read(4) == b"\x7fELF", "not an installed ELF")
        qa.require(sha256(BINARY.read_bytes()).hexdigest() == expected, "installed binary hash differs")
    with TemporaryDirectory(prefix="native-aba-", dir=Path.home().resolve()) as directory:
        root = Path(directory)
        env = qa.display(qa.isolated_environment(root))
        profile = root / "profile"
        profile.mkdir(mode=0o700)
        db = profile / "assistant.sqlite"
        port = qa.free_port()
        identity(a)
        with qa.application(BINARY, root, env, db, port, "A"):
            witness = seed(port)
            verify(port, witness)
        before = qa.snapshot(profile)
        checkpoint("ready-for-upgrade", b"upgraded\n")
        identity(b)
        qa.require(qa.snapshot(profile) == before, "upgrade changed closed workspace")
        with qa.application(BINARY, root, env, db, port, "B"):
            verify(port, witness)
            extra = call(port, qa.BASE + "/memory", {"text": NEW_MEMORY})
            qa.require(extra["text"] == NEW_MEMORY, "new marker not persisted")
        before = qa.snapshot(profile)
        checkpoint("ready-for-rollback", b"rolled-back\n")
        identity(a)
        qa.require(qa.snapshot(profile) == before, "rollback changed closed workspace")
        with qa.application(BINARY, root, env, db, port, "A-rollback"):
            verify(port, witness, extra)
        identity(a)
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            qa.require(conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "workspace integrity failed")
        print(json.dumps({"evidence": f"installed-{distro}-A-B-A", "A": a, "B": b,
                          "report_sha256": sha256(witness[4]).hexdigest(),
                          "conversation": True, "multiline_memory": True, "B_marker_survived": True}), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    builder = sub.add_parser("build")
    builder.add_argument("slot", choices=VERSIONS)
    for name in ("builder", "stage", "output"):
        builder.add_argument(name, type=Path)
    verifier = sub.add_parser("verify")
    verifier.add_argument("slot", choices=VERSIONS)
    verifier.add_argument("artifact", type=Path)
    verifier.add_argument("--installed", action="store_true")
    runner = sub.add_parser("replay")
    runner.add_argument("A")
    runner.add_argument("B")
    runner.add_argument("--distro", choices=("ubuntu", "arch"), default="ubuntu")
    args = parser.parse_args()
    if args.command == "build":
        build(args.builder, args.stage, args.output, args.slot)
    elif args.command == "verify":
        print(json.dumps(inspect(args.artifact, args.slot, args.installed), sort_keys=True))
    else:
        replay(args.A, args.B, args.distro)


if __name__ == "__main__":
    main()
