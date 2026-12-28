"""Disposable Edge suites backed by the installed artifact's PYZ and static files.

The regular Windows smoke tests installed Dottttt.exe itself. This test instead
uses a fresh Python worker to load shipped modules from the installed executable
and drive their explicit opt-in loopback test host. No product switch or desktop
launcher path enables the host. Native extensions come from the runner Python.
"""
import argparse
from importlib.abc import Loader, MetaPathFinder
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO
import marshal
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import CodeType
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = "_internal"
INSTALLED_LAUNCHER = "windows_launcher"
SUITES = (
    ("test_openqa_publication.OpenQAPublicationTests", 8),
    ("test_attachment_chronology.TestAttachmentChronology", 15),
    ("test_attachment_numeric_comparison.AttachmentNumericComparison", 6),
    ("test_attachment_version_changes.TestAttachmentVersionChanges", 12),
    ("test_docx_evidence.TestDocxEvidence", 6),
    ("test_xlsx_intake.TestXlsxIntake", 12),
    ("test_xlsx_query.TestXlsxQuery", 6),
    ("evidence.office.test_xlsx_readiness.XlsxReadiness", 3),
    ("test_attachment_mentions.MentionTests", 4),
    ("test_grounded_attachment_answer.GroundedAttachmentAnswer", 6),
    ("test_mobile_first_party_attachment_host_tls.BrowserAttachmentHostTLS", 2),
    ("test_mobile_attachment_panel_browser.PhoneAttachmentPanelBrowser", 5),
    ("test_mobile_attachment_result_browser.SamePairedConversationResult", 4),
)
REQUIRED = frozenset({
    "assistant_store", "attachment_answer_verifier", "attachment_chronology", "attachment_evidence_packet",
    "attachment_mentions", "attachment_numeric_comparison", "attachment_version_changes", "attachment_row_witness",
    "docx_evidence", "inbox", "literal_fields", "openqa_publication", "server",
    "mobile_first_party_host", "mobile_first_party_attachments",
    "mobile_first_party_attachment_protocol",
    "xlsx_intake", "xlsx_query",
})
INSTALL_FLAGS = ["/VERYSILENT", "/SP-", "/SUPPRESSMSGBOXES", "/NORESTART", "/NOICONS"]


class FrozenProduct(MetaPathFinder, Loader):
    """Fail closed for root product imports; only evidence/tests use source."""
    def __init__(self, executable, *, required=REQUIRED, installed_launcher=False):
        from PyInstaller import __version__
        from PyInstaller.archive.readers import CArchiveReader, PKG_ITEM_PYSOURCE

        if __version__ != "6.16.0":
            raise RuntimeError("installed evidence must use the pinned PyInstaller reader")
        archive = CArchiveReader(str(executable))
        self.pyz = archive.open_embedded_archive("PYZ.pyz")
        self.launcher = None
        if installed_launcher:
            # This one named top-level script is in CArchive, not PYZ. Do not
            # execute a bootloader hook or fall back to checkout source.
            entry = archive.toc.get(INSTALLED_LAUNCHER)
            if (entry is None or INSTALLED_LAUNCHER in self.pyz.toc or entry[-1] != PKG_ITEM_PYSOURCE
                    or not 1 <= entry[1] <= 256 * 1024 or not 1 <= entry[2] <= 256 * 1024):
                raise RuntimeError("missing or unexpected installed desktop CArchive entry")
            raw = archive.extract(INSTALLED_LAUNCHER)
            if len(raw) != entry[2]:
                raise RuntimeError("installed launcher archive length mismatch")
            stream = BytesIO(raw)
            self.launcher = marshal.load(stream)
            if (not isinstance(self.launcher, CodeType) or stream.read(1)
                    or self.launcher.co_filename != INSTALLED_LAUNCHER + ".py"):
                raise RuntimeError("installed launcher entry is not frozen code")
        self.runtime = executable.parent / RUNTIME
        self.product = {file.stem for file in ROOT.glob("*.py") if not file.stem.startswith("test_")}
        self.loaded = set()
        frozen = self.pyz.toc.keys() | ({INSTALLED_LAUNCHER} if self.launcher is not None else set())
        if not self.runtime.is_dir() or not required <= frozen:
            raise RuntimeError("the installed executable is missing its runtime directory or required modules: "
                               + ", ".join(sorted(required - frozen)))
        if self.product & sys.modules.keys():
            raise RuntimeError("checkout product modules already loaded before installed proof")

    def find_spec(self, fullname, path=None, target=None):
        if fullname not in self.product:
            return None
        if fullname not in self.pyz.toc and not (fullname == INSTALLED_LAUNCHER and self.launcher is not None):
            raise ImportError("product module missing in installed archive: " + fullname)
        # Match PyInstaller onedir's __file__ parent for runtime static assets.
        return spec_from_file_location(fullname, self.runtime / (fullname + ".py"), loader=self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        code = (self.launcher if module.__name__ == INSTALLED_LAUNCHER and self.launcher is not None
                else self.pyz.extract(module.__name__))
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


def exercise_installed_owner(executable):
    if os.name != "nt" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("frozen native owner evidence is reserved for disposable Windows CI")
    runner = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    temp = executable.parent.parent
    fixtures = temp / "TLS fixtures"
    if (executable != executable.resolve(strict=True) or temp.parent != runner
            or not temp.name.startswith("dot-installed-attachment-")
            or executable.parent.name != "Program Files fixture" or executable.name != "Dottttt.exe"
            or Path(os.environ["TEMP"]) != fixtures or Path(os.environ["TMP"]) != fixtures):
        raise RuntimeError("native owner evidence requires the current disposable installer artifact")
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    for path, is_expected in ((temp, stat.S_ISDIR), (executable.parent, stat.S_ISDIR),
                              (executable, stat.S_ISREG), (fixtures, stat.S_ISDIR)):
        info = path.lstat()
        if not is_expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & reparse:
            raise RuntimeError("native owner fixture must use a plain installed executable and directories")
    required = REQUIRED | {INSTALLED_LAUNCHER, "assistant_desktop", "mobile_pairing_dialog",
                          "mobile_native_thread_access", "mobile_model_consent_dialog"}
    mount = FrozenProduct(executable, required=required, installed_launcher=True)
    sys.meta_path.insert(0, mount)
    # The child starts from the disposable installer directory with no
    # PYTHONPATH. Find checkout test helpers only after freezing product imports.
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "evidence" / "mobile"))
    # Load this exact evidence file, not an ambient "windows" namespace.
    spec = spec_from_file_location("_dot_installed_mobile_owner_evidence",
                                   ROOT / "windows" / "installed_mobile_owner.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("unable to locate the installed owner evidence")
    evidence = module_from_spec(spec)
    spec.loader.exec_module(evidence)
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(evidence.InstalledOwnerBrowser))
    if not result.wasSuccessful() or result.skipped or result.testsRun != 1:
        return 1
    if not required <= mount.loaded or any(
            getattr(sys.modules[name], "__loader__", None) is not mount
            for name in mount.product & sys.modules.keys()):
        raise RuntimeError("installed launcher/owner gate did not execute exact packaged code")
    print("Frozen launcher and owner controls verified in the isolated driver, not the EXE startup.")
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
            subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                            "--installed-owner-executable", str(executable)],
                           cwd=temp, env=evidence_env, check=True, timeout=120)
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
    mode.add_argument("--installed-owner-executable", type=Path, help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.installer:
        installed_test(args.installer.resolve(strict=True))
    elif args.installed_owner_executable:
        raise SystemExit(exercise_installed_owner(args.installed_owner_executable))
    else:
        raise SystemExit(exercise_frozen(args.frozen_executable.resolve(strict=True)))
