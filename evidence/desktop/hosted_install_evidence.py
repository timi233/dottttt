"""Check an exported hosted-install evidence packet, not release readiness.

This is an offline consistency check. Export runs from an exact-commit push
query and independently confirm checkout and install facts in the raw logs.
The packet is not a signature, a fetch from GitHub, or proof of anything done
on a target machine. No subprocess, network request or installer is launched.
"""
import argparse
import json
from pathlib import Path
import re
import sys


REPO = "timi233/dottttt"
REV = re.compile(r"[a-f0-9]{40}\Z")
PACKAGES = "Inspect, install and replay the exact native package in a second private container"
ROLE_STEPS = {
    "Windows local assistant regression": {
        "verify": ("Run regression tests", "Run real HTTP smoke", "Initialize native Tk"),
        "installed_app": (
            "Build the per-user installer (bundled Tcl/Tk, no Python prerequisite)",
            "Stage only the versioned Windows test installer (no upload)",
            "Verify install, native window, Web handoff, restart and uninstall",
            "Verify Web memory, durable task notices and keyboard focus with Edge",
            "Verify installed phone readiness stays local and closes cleanly",
            "Recheck the exact staged installer and manifest after all installation tests",
        ),
    },
    "macOS, Ubuntu and Arch local assistant regression": {
        "ubuntu": ("Run real local HTTP and Tk on Ubuntu",),
        "macOS native runner (Apple silicon)": ("Run real local HTTP and native Aqua Tk on macOS",),
        "Arch Linux userland (x86_64 container)": ("Run real local HTTP and Tk inside Arch Linux userland",),
    },
    "macOS Apple silicon frozen desktop acceptance": {
        "Build and exercise the native arm64 .app": (
            "Verify the exact Apple silicon checkout and isolate build dependencies",
            "Require installed no-source runtime replay on native Aqua Tk",
        ),
    },
    "Native Ubuntu and Arch Linux package acceptance": {
        "Ubuntu 24.04 amd64 .deb": (PACKAGES,),
        "Arch Linux x86_64 .pkg.tar.zst": (PACKAGES,),
    },
}
OUTSIDE_THIS_CHECK = (
    "authorized_target_installation",
    "real_phone_same_conversation_and_model",
    "general_attachment_question_answering",
    "signed_redistributable_artifacts",
)


def _positive_int(value):
    return type(value) is int and value > 0


def _objects(items, limit):
    if type(items) is not list or len(items) > limit or any(type(item) is not dict for item in items):
        raise ValueError("invalid record collection")
    return items


def _name_index(items, limit):
    indexed = {}
    for item in _objects(items, limit):
        name = item.get("name")
        if type(name) is not str or not 1 <= len(name) <= 256 or name in indexed:
            raise ValueError("missing or repeated record name")
        indexed[name] = item
    return indexed


def _passed(item):
    return item is not None and item.get("status") == "completed" and item.get("conclusion") == "success"


def assess(packet, *, expected_commit, expected_tree):
    if not all(type(value) is str and REV.fullmatch(value) for value in (expected_commit, expected_tree)):
        raise ValueError("expected an exact commit and tree")
    if (type(packet) is not dict or type(packet.get("version")) is not int or packet["version"] != 1
            or packet.get("repository") != REPO or packet.get("event") != "push"
            or packet.get("commit") != expected_commit or packet.get("tree") != expected_tree):
        raise ValueError("packet is not bound to the expected hosted checkout")

    runs = _name_index(packet.get("workflows"), len(ROLE_STEPS))
    if runs.keys() - ROLE_STEPS.keys():
        raise ValueError("unrecognized workflow")
    all_runs, all_jobs, reports = set(), set(), {}
    for name, wanted in ROLE_STEPS.items():
        run = runs.get(name)
        if run is None:
            reports[name] = {"hosted_check_passed": False, "jobs": {}}
            continue
        run_id = run.get("id")
        if (not _positive_int(run_id) or run_id in all_runs
                or run.get("queried_commit") != expected_commit):
            raise ValueError("wrong or duplicate run")
        all_runs.add(run_id)
        jobs = _name_index(run.get("jobs"), len(wanted))
        if jobs.keys() - wanted.keys():
            raise ValueError("unrecognized hosted job")
        received = {}
        for job_name, required in wanted.items():
            job = jobs.get(job_name)
            if job is None:
                received[job_name] = {"hosted_check_passed": False, "unverified_steps": list(required)}
                continue
            job_id = job.get("id")
            if (not _positive_int(job_id) or job_id in all_jobs or not _positive_int(job.get("run_id"))
                    or job["run_id"] != run_id
                    or job.get("checkout_commit") != expected_commit):
                raise ValueError("wrong or duplicate job")
            all_jobs.add(job_id)
            steps = _name_index(job.get("steps"), 80)
            missing = [step for step in required if not _passed(steps.get(step))]
            received[job_name] = {"job_id": job_id, "hosted_check_passed": _passed(job) and not missing,
                                  "unverified_steps": missing}
        reports[name] = {"run_id": run_id, "hosted_check_passed": _passed(run)
                         and all(job["hosted_check_passed"] for job in received.values()), "jobs": received}
    return {
        "commit": expected_commit, "tree": expected_tree, "checks": reports,
        "scope": "offline_hosted_record_consistency_only",
        "hosted_checks_passed": all(run["hosted_check_passed"] for run in reports.values()),
        "release_ready": False, "not_certified": list(OUTSIDE_THIS_CHECK),
    }


def _unique_pairs(pairs):
    value = {}
    for key, entry in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = entry
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    args = parser.parse_args(argv)
    try:
        with args.packet.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("oversized packet")
        report = assess(json.loads(raw, object_pairs_hook=_unique_pairs), expected_commit=args.expected_commit,
                        expected_tree=args.expected_tree)
    except (OSError, ValueError, RecursionError):
        print("无效的托管记录；不能据此验收。", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["hosted_checks_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
