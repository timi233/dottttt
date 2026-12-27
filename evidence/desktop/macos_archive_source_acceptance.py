"""CI-only: exact source witnesses, never a product archive entry point."""
import os
from pathlib import Path
import platform
import plistlib
import re
import subprocess
import sys
import unittest


# The raw bridge control distinguishes an OS/helper refusal from a failure of
# the extra owner-consent path. Keep the corresponding no-publication control.
_WRITER = "test_macos_archive_export_handoff.HostedArchiveExportHandoff."
CASES = (
    "test_macos_archive_held_reader.DarwinHeldReader.test_actual_exact_fd_bytes_frame_readonly_and_no_mutation",
    _WRITER + "test_review_then_export_only_exact_canonical_new_file",
    _WRITER + "test_exact_owner_review_intent_then_real_native_candidate_publication",
    _WRITER + "test_cancel_after_both_real_attestations_never_publishes",
)


def _local_apfs(scratch):
    # Only inspect the volume backing the hosted fixtures. Do not log volume
    # metadata or enumerate/mount/modify disks; no user files are inputs.
    try:
        return _apfs_from_disk_info(scratch)
    except (OSError, IndexError, ValueError, plistlib.InvalidFileException, subprocess.SubprocessError):
        return False


def _apfs_from_disk_info(scratch):
    device = subprocess.check_output(
        ["/bin/df", "-P", str(scratch)], stderr=subprocess.DEVNULL, timeout=10,
    ).splitlines()[-1].split()[0]
    if not re.fullmatch(rb"/dev/disk[0-9]+(?:s[0-9]+)*", device):
        return False
    info = subprocess.check_output(
        ["/usr/sbin/diskutil", "info", "-plist", device.decode("ascii")],
        stderr=subprocess.DEVNULL, timeout=10,
    )
    volume = plistlib.loads(info)
    return isinstance(volume, dict) and volume.get("FilesystemType") == "apfs"


def _complete(result, count):
    return (result.wasSuccessful() and result.testsRun == count and not result.skipped
            and not result.expectedFailures and not result.unexpectedSuccesses)


def _suite():
    # Resolve individual method names so an empty discovery or a whole class
    # with an accidentally skipped positive cannot be accepted as evidence.
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(CASES)
    if loader.errors or suite.countTestCases() != len(CASES):
        raise RuntimeError("required native source cases missing")
    return suite


def main():
    if (sys.platform != "darwin" or platform.machine() != "arm64"
            or os.getuid() == 0 or os.getuid() != os.geteuid()
            or not (os.environ.get("GITHUB_ACTIONS") == "true"
                    and os.environ.get("RUNNER_OS") == "macOS"
                    and os.environ.get("DOT_RUNNER_KIND") == "github-hosted"
                    and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted")):
        return "NO-GO: a non-root hosted Apple silicon runner is required"
    workspace = Path(__file__).resolve().parents[2]
    scratch = Path(os.environ.get("RUNNER_TEMP", ""))
    if (not scratch.is_absolute() or not scratch.is_dir()
            or Path(os.environ.get("GITHUB_WORKSPACE", "")).resolve() != workspace
            or not _local_apfs(scratch)):
        return "NO-GO: exact checkout and hosted local APFS scratch are required"
    # -IB discards user Python paths and suppresses bytecode in the checkout.
    # Only load the exact source fixture modules, after rejecting other hosts.
    sys.path.insert(0, str(workspace))
    result = unittest.TextTestRunner(verbosity=2).run(_suite())
    if not _complete(result, len(CASES)):
        return "NO-GO: native source evidence failed, skipped, or incomplete"
    print("Source fixtures only: 1 held-FD read and 3 export controls passed; "
          "no Aqua picker acquisition, installed file I/O, or release signature proved.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
