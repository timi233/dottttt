"""Validate the static Linux application-menu assets without installing anything."""
from configparser import ConfigParser
from pathlib import Path
import shutil
import subprocess
from unittest import TestCase, skipUnless
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "linux/dottttt.desktop"
ICON = ROOT / "linux/dottttt.svg"


class LinuxMenuAssets(TestCase):
    def test_desktop_entry_only_starts_normal_local_gui(self):
        ini = ConfigParser(interpolation=None, delimiters=("=",), strict=True)
        ini.optionxform = str
        ini.read_string(ENTRY.read_text(encoding="utf-8"))
        self.assertEqual(ini.sections(), ["Desktop Entry"])
        entry = ini["Desktop Entry"]
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(entry["Terminal"], "false")
        self.assertEqual(entry["Exec"], "/opt/dottttt/Dottttt")
        self.assertEqual(entry["Icon"], ICON.stem)
        self.assertEqual(entry["Name[zh_CN]"], "小蛙 · 本地助理")
        self.assertIn("Local Assistant", entry["Name"])
        self.assertEqual(entry["Categories"], "Utility;")
        safe_keys = {"Version", "Type", "Name", "Comment", "Exec", "Icon", "Terminal", "Categories", "Keywords"}
        translated = {f"{key}[{locale}]" for key in ("Name", "Comment", "Keywords")
                      for locale in ("zh_CN", "zh_TW")}
        self.assertLessEqual(set(entry), safe_keys | translated)

    def test_icon_is_internal_paths_not_an_external_document(self):
        data = ICON.read_bytes()
        for forbidden in (b"<!doctype", b"<!entity", b"<?xml-stylesheet", b"href", b"url("):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, data.lower())
        svg = ElementTree.fromstring(data)
        ns = "{http://www.w3.org/2000/svg}"
        self.assertEqual(svg.tag, ns + "svg")
        self.assertEqual(svg.get("viewBox"), "0 0 128 128")
        shapes = {ns + kind for kind in ("svg", "title", "rect", "path", "circle")}
        properties = {"width", "height", "viewBox", "x", "y", "rx", "cx", "cy", "r",
                      "d", "fill", "stroke", "stroke-width", "stroke-linecap"}
        for element in svg.iter():
            self.assertIn(element.tag, shapes)
            self.assertLessEqual(set(element.attrib), properties)

    @skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate not installed")
    def test_freedesktop_desktop_file_validator(self):
        process = subprocess.run(["desktop-file-validate", str(ENTRY)], capture_output=True, text=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
