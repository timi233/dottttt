"""Library only: one hosted disposable HTTP resource probe, not a phone/UI gate.

A separately reviewed one-shot workflow must pin approved_commit independently of
the event, and call this trusted lifecycle. No CLI, device ID input or discovery
fallback. Cleanup cannot be asserted if create never returned an owned UUID.
"""
import asyncio
import json
import os
import platform
import re
import subprocess

from .ios_safari_boot_probe import select
from .ios_system_link_probe import created_uuid, probe

DEV = "/Applications/Xcode_26.4.1.app/Contents/Developer"
SIM = ("xcrun", "simctl")
NAME = "Disposable Personal Agent Probe"


def _call(*argv, seconds):
    # No shell, inherited TTY, uploads, argument logging or package installs.
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, check=True, timeout=seconds)


def _guard(approved_commit):
    required = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_REPOSITORY": "timi233/dottttt", "GITHUB_EVENT_NAME": "push",
                "GITHUB_REF": "refs/heads/feat/dot-benchmark", "GITHUB_RUN_ATTEMPT": "1",
                "RUNNER_OS": "macOS", "RUNNER_ARCH": "ARM64", "DEVELOPER_DIR": DEV}
    if (not isinstance(approved_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", approved_commit)
            or os.environ.get("GITHUB_SHA") != approved_commit
            or any(os.environ.get(k) != v for k, v in required.items())
            or platform.system() != "Darwin" or platform.machine() != "arm64"):
        raise RuntimeError("ineligible hosted run")
    def output(*args):
        return _call(*args, seconds=15).stdout.strip()
    if (output("git", "rev-parse", "--verify", "HEAD") != approved_commit
            or not re.fullmatch(r"26(?:\.[0-9]+)+", output("sw_vers", "-productVersion"))
            or output("xcodebuild", "-version") != "Xcode 26.4.1\nBuild version 17E202"
            or output("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version") != "26.4"):
        raise RuntimeError("pinned environment not verified")


def _existing(inventory):
    # Never operate on a UUID found in the pre-create inventory. A malformed
    # inventory fails before create; never infer ownership from a display name.
    seen = set()
    if not isinstance(inventory.get("devices"), dict):
        raise ValueError("invalid device inventory")
    for group in inventory["devices"].values():
        if not isinstance(group, list):
            raise ValueError("invalid device inventory")
        for row in group:
            value = row["udid"]
            if (not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value)
                    or row.get("name") == NAME):
                raise ValueError("ambiguous device inventory")
            seen.add(value.upper())
    return seen


def run(approved_commit):
    """No external receipt, device selector, URL or command parameter is accepted.

    Scope this call to an ephemeral VM. On ambiguous create: never infer a UUID
    or issue global cleanup. A fresh positive receipt is the sole ownership key.
    """
    result = {"stage": "guard", "created": False, "shutdown": None, "deleted": None,
              "http": None, "verified_resource_pair": False}
    owned = None
    try:
        _guard(approved_commit)
        result["stage"] = "inventory"
        inventory = json.loads(_call(*SIM, "list", "-j", seconds=120).stdout)
        kind, runtime, _, _ = select(inventory)
        existing = _existing(inventory)
        result["stage"] = "capability"
        help_receipt = _call(*SIM, "help", "openurl", seconds=15)
        result["stage"] = "create"
        create = _call(*SIM, "create", NAME, kind, runtime, seconds=60)
        ident = created_uuid(create)
        if ident in existing:
            raise ValueError("returned UUID was already present")
        owned = ident
        result["created"] = True
        result["stage"] = "boot"
        _call(*SIM, "boot", owned, seconds=60)
        result["stage"] = "bootstatus"
        _call(*SIM, "bootstatus", owned, "-b", seconds=150)
        result["stage"] = "dispatch"
        result["http"] = asyncio.run(probe(create, help_receipt, seconds=120))
        result["stage"] = "observed"
    except (KeyError, TypeError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        pass  # Return sanitized stage only. A transport or cleanup failure is never a pass.
    finally:
        if owned is not None:
            try:
                _call(*SIM, "shutdown", owned, seconds=40)
                result["shutdown"] = True
            except (OSError, subprocess.SubprocessError):
                result["shutdown"] = False
            finally:
                try:
                    _call(*SIM, "delete", owned, seconds=40)
                    result["deleted"] = True
                except (OSError, subprocess.SubprocessError):
                    result["deleted"] = False
    h = result["http"]
    writes = h.get("host_write_completed") if isinstance(h, dict) else None
    result["verified_resource_pair"] = bool(
        isinstance(writes, dict) and set(writes) == {"html", "css"}
        and writes["html"] is True and writes["css"] is True
        and h.get("dispatch") == "exited" and h.get("exit_code") == 0
        and h.get("receipt") == "ordered_pair" and h.get("outcome") == "ordered_pair"
        and result["shutdown"] is True and result["deleted"] is True)
    return result
