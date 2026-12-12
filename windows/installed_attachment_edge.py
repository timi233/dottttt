"""Disposable Edge suites backed by the installed artifact's PYZ and static files.

The regular Windows smoke tests installed Dottttt.exe itself. This test instead
uses a fresh Python worker to load shipped modules from the installed executable
and drive their explicit opt-in loopback test host. No product switch or desktop
launcher path enables the host. Native extensions come from the runner Python.
"""
import argparse
from importlib.abc import Loader, MetaPathFinder
from importlib.util import spec_from_file_location
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import CodeType
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = "_internal"
SUITES = (
    ("test_mobile_first_party_attachment_host_tls.BrowserAttachmentHostTLS", 2),
    ("test_mobile_attachment_panel_browser.PhoneAttachmentPanelBrowser", 5),
    ("test_mobile_attachment_result_browser.SamePairedConversationResult", 4),
)
REQUIRED = frozenset({
    "assistant_store", "inbox", "literal_fields", "server",
    "mobile_first_party_host", "mobile_first_party_attachments",
    "mobile_first_party_attachment_protocol",
})
INSTALL_FLAGS = ["/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS"]


class FrozenProduct(MetaPathFinder, Loader):
    """Fail closed for root product imports; only evidence/tests use source."""
    def __init__(self, executable, *, required=REQUIRED):
        from PyInstaller import __version__
        from PyInstaller.archive.readers import CArchiveReader

        if __version__ != "6.16.0":
            raise RuntimeError("installed evidence must use the pinned PyInstaller reader")
        self.pyz = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
        self.runtime = executable.parent / RUNTIME
        self.product = {file.stem for file in ROOT.glob("*.py") if not file.stem.startswith("test_")}
        self.loaded = set()
        if not self.runtime.is_dir() or not required <= self.pyz.toc.keys():
            raise RuntimeError("the installed executable is missing its runtime directory or required modules: "
                               + ", ".join(sorted(required - self.pyz.toc.keys())))
        if self.product & sys.modules.keys():
            raise RuntimeError("checkout product modules already loaded before installed proof")

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.product:
            return None
        if fullname not in self.pyz.toc:
            raise ImportError("product module missing in installed archive: " + fullname)
        # Match PyInstaller onedir's __file__ parent for runtime static assets.
        return spec_from_file_location(fullname, self.runtime / (fullname + ".py"), loader=self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        code = self.pyz.extract(module.__name__)
        if not isinstance(code, CodeType):
            raise ImportError("non-code entry in installed product module archive")
        exec(code, module.__dict__)
        self.loaded.add(module.__name__)


def exercise_frozen(executable):
    mount = FrozenProduct(executable)
    sys.meta_path.insert(0, mount)
    # Keep the existing fixture scripts and per-request assertions unchanged.
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "evidence" / "mobile"))
    for label, minimum in SUITES:
        suite = unittest.defaultTestLoader.loadTestsFromName(label)
        if suite.countTestCases() < minimum:
            raise RuntimeError("missing installed attachment evidence cases: " + label)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful() or result.skipped:
            return 1
    if not REQUIRED <= mount.loaded:
        raise RuntimeError("required installed modules did not execute")
    if any(getattr(sys.modules[name], "__loader__", None) is not mount
           for name in mount.product & sys.modules.keys()):
        raise RuntimeError("a product module escaped the installed artifact loader")
    print("Installed PYZ modules and runtime assets exercised via disposable attachment host; "
          "the ordinary installed executable is not started by this gate.")
    return 0


def installed_test(setup):
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("installer evidence is reserved for the disposable Windows CI runner")
    if not Path(os.environ.get("CHROME", "")).is_file():
        raise RuntimeError("CHROME must be the runner's verified Edge")
    sys.path.insert(0, str(ROOT))
    from windows.mobile_bundle import verify_phone_package

    runner_temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    with TemporaryDirectory(prefix="dot-installed-attachment-", dir=runner_temp) as raw:
        temp = Path(raw).resolve(strict=True)
        appdir = temp / "Program Files fixture"
        profile = temp / "Local profile"
        fixtures = temp / "TLS fixtures"
        profile.mkdir()
        fixtures.mkdir()
        # Inno's uninstall helper briefly outlives the uninstaller process.
        # Keep its normal runner-managed TEMP/TMP outside our TLS fixture tree.
        installer_env = {**os.environ, "LOCALAPPDATA": str(profile)}
        evidence_env = {**installer_env, "TMPDIR": str(fixtures), "TMP": str(fixtures),
                        "TEMP": str(fixtures), "PYTHONUTF8": "1"}
        evidence_env.pop("DOT_ATTACHMENT_EVIDENCE_DIR", None)
        evidence_env.pop("DOT_ATTACHMENT_RESULT_IMAGES", None)
        evidence_env.pop("PYTHONPATH", None)
        executable = appdir / "Dottttt.exe"
        subprocess.run([str(setup), *INSTALL_FLAGS, "/DIR=" + str(appdir)],
                       cwd=temp, env=installer_env, check=True, timeout=120)
        try:
            # Retain the original independent bytes/manifest/PYZ gate.
            verify_phone_package(executable)
            subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                            "--frozen-executable", str(executable)],
                           cwd=temp, env=evidence_env, check=True, timeout=240)
        finally:
            uninstaller, = appdir.glob("unins*.exe")
            subprocess.run([str(uninstaller), *INSTALL_FLAGS], cwd=temp, env=installer_env, check=True, timeout=90)
            if executable.exists():
                raise RuntimeError("the disposable attachment install did not uninstall")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--installer", type=Path)
    mode.add_argument("--frozen-executable", type=Path, help="test the named onedir build; does not install")
    args = cli.parse_args()
    if args.installer:
        installed_test(args.installer.resolve(strict=True))
    else:
        raise SystemExit(exercise_frozen(args.frozen_executable.resolve(strict=True)))
