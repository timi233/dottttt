"""Source-only preflight for a separate Windows fresh-first-run QA onedir.

This reserves names and checks synthetic descriptions. It does not locate,
open, parse, create, install or run a candidate. Its inputs are in memory;
the archive listing and source revision are supplied descriptions, not
authenticated observations. A match is never a verified frozen build.
"""
from dataclasses import dataclass
from hashlib import sha256
import re


NAME = "DotttttFreshWindowsQA"
EXE = NAME + ".exe"
ENTRY = "dottttt_fresh_windows_qa"  # reserved; not a runnable source in this change
ROOT = "evidence/desktop/fresh_frozen"
OUT = ROOT + "/_qa_output"
ADAPTERS = (
    "windows_fresh_desktop_supervisor",
    "windows_launcher",  # import for run_gui only; never an outer startup script
    "windows_ordinary_fresh_storage",
    "windows_ordinary_owned_runtime",
)
BOOTSTRAP = "pyiboot01_bootstrap"
REVIEWED_HOOK_NAMES = frozenset((
    "pyi_rth__tkinter", "pyi_rth_inspect",
    "pyi_rth_multiprocessing", "pyi_rth_pkgutil",
))
PYZ = "PYZ.pyz"
DESCRIPTION_ONLY = "description_matches_build_unverified"
_COMPONENT = re.compile(r"[A-Za-z0-9_.-]+")
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_DEVICE = re.compile(r"(?:aux|con|nul|prn|com[0-9]|lpt[0-9])")


@dataclass(frozen=True)
class OnedirPlan:
    name: str
    entry_source: str
    distribution: str
    work: str
    spec: str
    contents_directory: str
    mode: str
    adapters: tuple[str, ...]


PLAN = OnedirPlan(
    NAME, f"{ROOT}/{ENTRY}.py", f"{OUT}/dist", f"{OUT}/work", f"{OUT}/spec",
    "_internal", "onedir", ADAPTERS,
)


@dataclass(frozen=True)
class FileStamp:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ArchiveDescription:
    # The outer CArchive heading must name the inspected candidate PE,
    # not an arbitrary/stock archive. Only the embedded PYZ supplies modules.
    executable_name: str
    executable_sha256: str
    outer_scripts: tuple[str, ...]  # ordered CArchive scripts, not TOC filenames
    pyz_name: str
    pyz_modules: tuple[str, ...]


@dataclass(frozen=True)
class ReviewedDescription:
    source_revision: str
    files: tuple[FileStamp, ...]  # full onedir inventory, not an allowlist subset
    archive: ArchiveDescription


def validate_plan(plan: OnedirPlan) -> None:
    if type(plan) is not OnedirPlan or plan != PLAN:
        raise ValueError("isolated_plan_required")


def _hex(value, length):
    return type(value) is str and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def _valid_path(path):
    if type(path) is not str:
        return False
    parts = path.split("/")
    if any(not _COMPONENT.fullmatch(part) or part.endswith(".")
           or _DEVICE.fullmatch(part.partition(".")[0].casefold()) for part in parts):
        return False
    if path == EXE:
        return True
    # Root contains only the named PE. Do not admit installers, shortcuts,
    # or alternate executables under the runtime tree either.
    return len(parts) > 1 and parts[0] == PLAN.contents_directory and not any(
        part.casefold().endswith((".exe", ".msi", ".lnk", ".iss", ".cmd", ".bat", ".com", ".ps1", ".scr"))
        for part in parts
    )


def _inventory(stamps):
    result, aliases, directories = {}, set(), {}
    for stamp in stamps:
        if (type(stamp) is not FileStamp or not _valid_path(stamp.path)
                or type(stamp.size) is not int or stamp.size < 0
                or not _hex(stamp.sha256, 64)):
            raise ValueError("invalid_file_stamp")
        alias = stamp.path.casefold()
        if alias in aliases:
            raise ValueError("duplicate_file_path")
        parts = stamp.path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            if directories.setdefault(parent.casefold(), parent) != parent:
                raise ValueError("conflicting_directory_spelling")
        aliases.add(alias)
        result[stamp.path] = stamp
    if aliases.intersection(directories):
        raise ValueError("file_directory_collision")
    if EXE not in result or result[EXE].size == 0 or len(result) < 2:
        raise ValueError("incomplete_onedir_inventory")
    return result


def _archive(description, executable):
    if (type(description) is not ArchiveDescription
            or description.executable_name != EXE or description.pyz_name != PYZ):
        raise ValueError("incorrect_archive_name")
    if description.executable_sha256 != executable.sha256:
        raise ValueError("archive_image_mismatch")
    scripts = description.outer_scripts
    if (type(scripts) is not tuple or len(scripts) < 2
            or any(type(script) is not str for script in scripts)
            or scripts[0] != BOOTSTRAP or scripts[-1] != ENTRY
            or len(scripts) != len(set(scripts))
            or not set(scripts[1:-1]).issubset(REVIEWED_HOOK_NAMES)):
        raise ValueError("unreviewed_startup_script")
    modules = description.pyz_modules
    if (type(modules) is not tuple
            or any(type(module) is not str or not _MODULE.fullmatch(module) for module in modules)):
        raise ValueError("invalid_pyz_listing")
    names = {module.casefold() for module in modules}
    if len(names) != len(modules) or ENTRY in names or not set(ADAPTERS).issubset(modules):
        raise ValueError("incorrect_pyz_modules")
    return scripts, frozenset(modules)


def _measure(path, content):
    if type(content) is not bytes:
        raise ValueError("file_bytes_required")
    return FileStamp(path, len(content), sha256(content).hexdigest())


def verify_description(
    plan: OnedirPlan, reference: ReviewedDescription, *,
    source_revision: str, files: tuple[tuple[str, bytes], ...], archive: ArchiveDescription,
) -> str:
    """Reject observations that differ from an independently reviewed reference.

    There is intentionally no verified-build return value. A caller can invent
    the revision and archive listing even when bytes are not an executable.
    A future separate verifier must independently pin the source, enumerate
    the artifact without following links, and read CArchive/PYZ from that same
    pinned file. This helper confers no workspace or release authority.
    """
    validate_plan(plan)
    if (type(reference) is not ReviewedDescription or not _hex(source_revision, 40)
            or reference.source_revision != source_revision):
        raise ValueError("source_identity_mismatch")
    if type(reference.files) is not tuple or type(files) is not tuple or any(
        type(item) is not tuple or len(item) != 2 for item in files
    ):
        raise ValueError("invalid_file_inventory")
    expected = _inventory(reference.files)
    expected_archive = _archive(reference.archive, expected[EXE])
    actual = _inventory(_measure(path, content) for path, content in files)
    if expected.keys() != actual.keys():
        raise ValueError("inventory_mismatch")
    if any(stamp != actual[path] for path, stamp in expected.items()):
        raise ValueError("file_content_mismatch")
    if _archive(archive, actual[EXE]) != expected_archive:
        raise ValueError("archive_listing_mismatch")
    return DESCRIPTION_ONLY
