"""Build and check the Windows onedir payload without running the phone host."""
import argparse
from hashlib import sha256
from pathlib import Path
import stat
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
# PyInstaller's onedir content root is the parent of top-level frozen modules'
# __file__. mobile_first_party_host looks beside its __file__, not beside the exe.
CONTENTS_DIRECTORY = "_internal"
PHONE_ASSETS = (
    "mobile_first_party_pair.html",
    "mobile_first_party_pair.css",
    "mobile_first_party_pair.mjs",
    "mobile_first_party_phone.html",
    "mobile_first_party_phone.css",
    "mobile_first_party_phone.mjs",
    "mobile_conversation_composer.css",
    "mobile_conversation_composer.mjs",
)
# Only first-party native entry points, not a package scan or a startup hook.
# These are available to opt-in flows; adding them never starts a listener.
TRUSTED_MODULES = (
    "mobile_first_party_host",
    "mobile_first_party_host_cli",
    "mobile_first_party_history_dialog",
    "mobile_native_thread_access",
    "mobile_pairing_dialog",
    "mobile_attachment_owner_dialog",
    "mobile_model_consent_dialog",
    "mobile_outbound_client",
    "mobile_outbound_desktop_controls",
    "mobile_outbound_https",
    "mobile_outbound_identity",
    "mobile_outbound_owner",
    "mobile_outbound_owner_dialog",
    "mobile_outbound_runtime",
    "mobile_outbound_workspace",
    "mobile_outbound_turn",
    "mobile_private_phone_preflight",
    "mobile_windows_private_acl",
)
# Ordinary installed desktop, not the opt-in phone listener.
LOCAL_MODEL_MODULES = ("desktop_local_model_settings", "desktop_local_model_dialog", "desktop_local_model_probe")
ATTACHMENT_MODULES = ("attachment_answer_verifier", "attachment_chronology", "attachment_evidence_packet",
                      "attachment_mentions", "attachment_numeric_comparison", "attachment_version_changes", "attachment_row_witness", "literal_fields",
                      "docx_evidence", "openqa_publication", "paired_docx", "record_word_pair",
                      "result_export", "xlsx_intake", "xlsx_query")
WEB_ASSETS = ("web.html", "assistant_web.html")
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_ENROLLED_EXPERIMENT_PREFIXES = ("mobile_enrolled_", "mobile_native_enrolled_")


def _no_enrolled_experiments(entries):
    extras = {name.replace("\\", "/").rsplit("/", 1)[-1] for name in entries}
    if any(name.casefold().startswith(_ENROLLED_EXPERIMENT_PREFIXES) for name in extras):
        raise RuntimeError("Experimental enrolled mobile code/assets must not ship in the Windows bundle")


def _checked_stat(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT:
        raise RuntimeError(f"Unexpected package layout at {path.name}: expected a plain entry")
    return info


def _phone_asset_names(directory):
    return {
        p.name for p in directory.iterdir()
        if p.name.casefold().startswith("mobile_")
        and p.suffix.casefold() in (".html", ".css", ".mjs")
    }


def verify_static_phone_assets(application_directory, source_root=ROOT):
    """Check the exact allowlist, frozen runtime paths, and checkout bytes."""
    from mobile_first_party_host import _ASSETS, _MAX_ASSET

    expected = set(PHONE_ASSETS)
    if expected != {name for name, _ in _ASSETS.values()}:
        raise RuntimeError("Windows phone assets differ from the trusted host asset registry")
    contents = application_directory / CONTENTS_DIRECTORY
    _checked_stat(contents, stat.S_ISDIR)
    _no_enrolled_experiments(
        entry.name for directory in (application_directory, contents) for entry in directory.iterdir())
    misplaced = _phone_asset_names(application_directory)
    if misplaced:
        raise RuntimeError("Phone assets next to executable, not frozen modules: " + ", ".join(sorted(misplaced)))
    actual = _phone_asset_names(contents)
    if actual != expected:
        raise RuntimeError(
            "Wrong frozen phone asset set: missing=" + ", ".join(sorted(expected - actual))
            + "; extra=" + ", ".join(sorted(actual - expected))
        )
    for name in PHONE_ASSETS:
        source, bundled = source_root / name, contents / name
        source_info = _checked_stat(source, stat.S_ISREG)
        bundle_info = _checked_stat(bundled, stat.S_ISREG)
        if not 1 <= source_info.st_size == bundle_info.st_size <= _MAX_ASSET:
            raise RuntimeError(f"Wrong frozen phone asset size: {name}")
        if sha256(source.read_bytes()).digest() != sha256(bundled.read_bytes()).digest():
            raise RuntimeError(f"Wrong frozen phone asset SHA-256: {name}")


def verify_frozen_module_listing(listing):
    """Check real PYZ entries, not filenames in the outer CArchive or on PYTHONPATH."""
    in_archive = in_pyz = False
    names, archived = set(), set()
    for line in listing.splitlines():
        # PyInstaller 6.16 archive_viewer --recursive --brief: a heading for
        # each archive followed by entries with one leading space.
        if line.startswith("Contents of "):
            in_archive = True
            in_pyz = line.endswith(" (PYZ):")
        elif in_archive and line.startswith(" "):
            entry = line.strip()
            archived.add(entry)
            if in_pyz:
                names.add(entry)
    _no_enrolled_experiments(archived)
    for purpose, modules in (("phone", TRUSTED_MODULES), ("model setting", LOCAL_MODEL_MODULES),
                             ("attachment", ATTACHMENT_MODULES)):
        missing = set(modules) - names
        if missing:
            raise RuntimeError(f"Missing frozen native {purpose} modules: " + ", ".join(sorted(missing)))


def verify_phone_package(executable):
    """Read-only artifact check; never launches the installed executable."""
    verify_static_phone_assets(executable.parent)
    _checked_stat(executable, stat.S_ISREG)
    # The documented viewer lists modules without running the app or extracting
    # files. Use the same interpreter/tool version that built the executable.
    listing = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "PyInstaller.utils.cliutils.archive_viewer",
         "--recursive", "--brief", str(executable)],
        check=True, timeout=30, capture_output=True, encoding="utf-8",
    )
    verify_frozen_module_listing(listing.stdout)
    print(f"Phone package payload verified: {len(PHONE_ASSETS)} byte-identical runtime assets; "
          f"{len(TRUSTED_MODULES)} frozen native modules. Phone service not started.")
    print("Experimental enrolled mobile code/assets absent from the Windows archive and runtime roots.")
    print(f"Installed desktop model settings payload verified: {len(LOCAL_MODEL_MODULES)} frozen modules.")
    print(f"Installed desktop attachment payload verified: {len(ATTACHMENT_MODULES)} frozen modules.")


def build_onedir(output):
    args = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", "Dottttt", "--distpath", str(output / "bundle"),
        "--workpath", str(output / "work"), "--specpath", str(output), "--paths", str(ROOT),
        "--contents-directory", CONTENTS_DIRECTORY,
    ]
    for name in (*WEB_ASSETS, *PHONE_ASSETS):
        args.extend(("--add-data", f"{ROOT / name}:."))
    for module in (*TRUSTED_MODULES, *LOCAL_MODEL_MODULES, *ATTACHMENT_MODULES):
        args.extend(("--hidden-import", module))
    subprocess.run([*args, str(ROOT / "windows_launcher.py")], cwd=ROOT, check=True)
    # Check before compiling the installer and again after actual installation.
    exe = "Dottttt.exe" if sys.platform == "win32" else "Dottttt"
    verify_phone_package(output / "bundle" / "Dottttt" / exe)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build_onedir(parser.parse_args().output.resolve())
