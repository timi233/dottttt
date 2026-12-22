"""Build a private Apple-silicon .app or Linux onedir verification analog.

Requires already installed, pinned PyInstaller 6.16.0 and Tk. Does not launch
the app, install dependencies, notarize, upload, or touch a personal profile.
"""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import platform
import plistlib
import runpy
import stat
import subprocess
import sys


PIN = "6.16.0"
APP = "Dottttt"
BUNDLE_ID = "com.dottttt.local"
ENTRY = "unix_frozen_entry"
LINUX_ENTRY = "unix_frozen_linux_entry"
FROZEN_ONLY = ("unix_frozen_dialogs",)
ROOT = Path(__file__).resolve().parents[1]
ASSET_EXTENSIONS = {".html", ".css", ".mjs"}


def fresh_output(path):
    path = Path(path).expanduser()
    if path.name in {"", ".", ".."} or ".." in path.parts:
        raise ValueError("choose a fresh build directory beneath an existing parent")
    # Resolve the platform's temp-directory aliases, not the final name:
    # mkdir must refuse an existing entry, including a dangling symlink.
    output = path.parent.resolve(strict=True) / path.name
    output.mkdir(mode=0o700)
    return output


def entry_name(target):
    if target not in {"linux", "darwin"}:
        raise ValueError("unsupported frozen platform")
    return LINUX_ENTRY if target == "linux" else ENTRY


def take_sources(root, *, target):
    spec = runpy.run_path(str(root / "unix" / "install.py"))
    _, manager, contents, _ = spec["payload"](root, core_only=True)
    entry = entry_name(target)
    extras = FROZEN_ONLY
    if target == "linux":
        # Reuse the source installer's reviewed, Linux-only closure. The old
        # desktop entry becomes an importable module, never a second main.
        extras = tuple(spec["RECOVERY_MODULES"])
        if not {ENTRY, *FROZEN_ONLY, "linux_recover_chat"} <= set(extras):
            raise ValueError("Linux recovery inputs unavailable on this build host")
    assets, modules = tuple(spec["ASSETS"]), tuple(spec["MODULES"])
    names = (entry, *modules, *extras)
    if (len(set(assets)) != len(assets) or len(set(names)) != len(names)
            or set(contents) != set(assets) | {name + ".py" for name in modules}):
        raise ValueError("source and frozen product allowlists differ")
    with spec["directory"](root) as source:
        added = {name + ".py": spec["file_bytes"](source, name + ".py") for name in (entry, *extras)}
    files = contents | added
    manifest = spec["encoded"]({name: sha256(value).hexdigest() for name, value in files.items()})
    return files, assets, modules + extras, sha256(manager + manifest).hexdigest()


def build_command(python, stage, output, assets, modules, *, target):
    argv = [
        python, "-IB", "-m", "PyInstaller", "--onedir", "--name", APP,
        "--distpath", str(output / "bundle"), "--workpath", str(output / "work"),
        "--specpath", str(output), "--paths", str(stage), "--noupx",
    ]
    if target == "darwin":
        argv += ["--windowed", "--target-architecture", "arm64", "--osx-bundle-identifier", BUNDLE_ID]
    elif target == "linux":
        argv += ["--contents-directory", "_internal"]
    else:
        raise ValueError("frozen builder supports Apple-silicon macOS and Linux only")
    for name in assets:
        # Stage contains only inspected, copied allowlist files. A colon in
        # stage would be ambiguous inside PyInstaller's source:dest argument.
        argv += ["--add-data", f"{stage / name}:."]
    for name in modules:
        argv += ["--hidden-import", name]
    return argv + [str(stage / (entry_name(target) + ".py"))]


def plain(path, kind):
    info = path.lstat()
    if not kind(info.st_mode):
        raise ValueError(f"unexpected bundle entry: {path.name}")
    return info


def asset_names(folder):
    return {item.name for item in folder.iterdir() if item.suffix.casefold() in ASSET_EXTENSIONS}


def verify_assets(bundle, expected, *, target):
    """Verify real resources and the paths the frozen Python code will read."""
    expected_names = set(expected)
    plain(bundle, stat.S_ISDIR)
    if target == "darwin":
        contents = bundle / "Contents"
        plain(contents, stat.S_ISDIR)
        resources, runtime = contents / "Resources", contents / "Frameworks"
        executables = contents / "MacOS"
        plain(executables, stat.S_ISDIR)
    elif target == "linux":
        resources = runtime = bundle / "_internal"
        executables = bundle
    else:
        raise ValueError("unrecognized bundle platform")
    for folder in (resources, runtime):
        plain(folder, stat.S_ISDIR)
        if asset_names(folder) != expected_names:
            raise ValueError(f"wrong static asset set in {folder.name}")
    if asset_names(executables):
        raise ValueError("static resources were misplaced beside the executable")
    for name, original in expected.items():
        real = resources / name
        info = plain(real, stat.S_ISREG)
        if info.st_nlink != 1 or info.st_size != len(original) or real.read_bytes() != original:
            raise ValueError(f"resource SHA-256 differs: {name}")
        if target == "darwin":
            # PyInstaller 6.16 onedir deliberately cross-links each top-level
            # resource from Frameworks (_MEIPASS). No absolute/external links.
            alias = runtime / name
            if (not alias.is_symlink() or os.readlink(alias) != f"../Resources/{name}"
                    or alias.resolve(strict=True) != real.resolve(strict=True)):
                raise ValueError(f"invalid in-bundle runtime resource link: {name}")
    exe = executables / APP
    if not plain(exe, stat.S_ISREG).st_mode & stat.S_IXUSR:
        raise ValueError("bundle executable is not executable")
    return exe, runtime


def verify_archive(exe, bundle, runtime, modules, *, target):
    from PyInstaller.archive.readers import CArchiveReader, PKG_ITEM_PYSOURCE

    archive = CArchiveReader(str(exe))
    pyz = archive.open_embedded_archive("PYZ.pyz")
    script = entry_name(target)
    entry = archive.toc.get(script)
    if (entry is None or entry[-1] != PKG_ITEM_PYSOURCE or script in pyz.toc
            or not 1 <= entry[2] <= 256 * 1024):
        raise ValueError("expected one bounded frozen Unix entry in CArchive")
    if not (set(modules) | {"tkinter", "tkinter.ttk"}) <= pyz.toc.keys():
        raise ValueError("runtime allowlist/Tk module missing from PYZ")
    # The pinned Tk hook includes a compiled extension and data directories.
    bundle = bundle.resolve(strict=True)
    # Check only the known layouts: some pinned Python distributions put
    # their extension below pythonX.Y/lib-dynload. BUNDLE can expose that
    # directory via an internal alias; verify containment before globbing.
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    ext = set()
    for candidate in (runtime, runtime / version / "lib-dynload"):
        try:
            folder = candidate.resolve(strict=True)
        except FileNotFoundError:
            continue
        if not folder.is_relative_to(bundle) or not folder.is_dir():
            raise ValueError("compiled Tk lookup leaves the package")
        ext.update(folder.glob("_tkinter*.so"))
    tcl = (runtime / "_tcl_data" / "init.tcl", runtime / "_tk_data" / "tk.tcl")
    if (not ext or not all(path.resolve(strict=False).is_relative_to(bundle) and path.is_file()
                          for path in (*ext, *tcl))
            or len({path.resolve(strict=True) for path in ext}) != 1):
        raise ValueError("bundled Tcl/Tk runtime incomplete")


def verify_macos(exe, bundle):
    plist = bundle / "Contents" / "Info.plist"
    plain(plist, stat.S_ISREG)
    info = plistlib.loads(plist.read_bytes())
    if (info.get("CFBundleExecutable"), info.get("CFBundlePackageType"), info.get("CFBundleIdentifier")) != (
            APP, "APPL", BUNDLE_ID):
        raise ValueError("incorrect app bundle declaration")
    # Require the thin Apple-silicon executable, not a universal or Intel binary.
    # Mach-O header: 64-bit little endian, ARM64 CPU type.
    with exe.open("rb") as stream:
        if stream.read(8) != bytes.fromhex("cffaedfe0c000001"):
            raise ValueError("expected a thin Apple-silicon Mach-O executable")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
                   check=True, timeout=45)
    report = subprocess.run(["/usr/bin/codesign", "--display", "--verbose=4", str(bundle)],
                            check=True, timeout=20, capture_output=True, text=True)
    if "Signature=adhoc" not in (report.stdout + report.stderr).splitlines():
        raise ValueError("expected the local ad-hoc seal, not a developer signature")


def build(destination):
    import PyInstaller

    if PyInstaller.__version__ != PIN:
        raise ValueError(f"use the already installed PyInstaller {PIN}")
    target = sys.platform
    if target not in {"darwin", "linux"} or (target == "darwin" and platform.machine() != "arm64"):
        raise ValueError("build on Apple-silicon macOS or build a Linux analog on Linux")
    files, assets, modules, source_sha = take_sources(ROOT, target=target)
    output = fresh_output(destination)
    stage = output / "source"
    if ":" in str(stage):
        raise ValueError("build path must not contain a colon")
    stage.mkdir(mode=0o700)
    for name, content in files.items():
        (stage / name).write_bytes(content)
    # Do not import checkout, model configuration, or a preconfigured cache.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("PYINSTALLER_", "PYTHON"))}
    env["PYINSTALLER_CONFIG_DIR"] = str(output / "cache")
    env["PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR"] = "1"
    subprocess.run(build_command(sys.executable, stage, output, assets, modules, target=target),
                   cwd=stage, env=env, check=True, timeout=240)
    bundle = output / "bundle" / (f"{APP}.app" if target == "darwin" else APP)
    exe, runtime = verify_assets(bundle, {name: files[name] for name in assets}, target=target)
    verify_archive(exe, bundle, runtime, modules, target=target)
    if target == "darwin":
        verify_macos(exe, bundle)
    print(f"Verified {len(assets)} byte-identical assets and {len(modules)} archived product modules.")
    print(f"Frozen source SHA-256: {source_sha}")
    print(f"Verified executable: {exe}")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("fresh_output", type=Path, help="new, nonexistent build directory")
    args = cli.parse_args()
    try:
        build(args.fresh_output)
    except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
        cli.exit(1, f"Frozen build refused or failed: {exc}\n")


if __name__ == "__main__":
    main()
