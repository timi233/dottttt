"""Offline input contracts; never execute stock packaging or a QA entry."""
import ast
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from evidence.desktop import fresh_frozen_inputs as inputs
from evidence.desktop import fresh_frozen_plan as artifact


def _stock_entry(source):
    """Check the current named stock builder's *static* PyInstaller call site."""
    module = ast.parse(source)
    (fn,) = [node for node in module.body
             if isinstance(node, ast.FunctionDef) and node.name == "build_onedir"]
    (run,) = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and
              isinstance(n.func, ast.Attribute) and n.func.attr == "run" and
              isinstance(n.func.value, ast.Name) and n.func.value.id == "subprocess"]
    # No importing or calling the builder. Require its precise final .py
    # operand, not merely a stock filename in an unrelated string/comment.
    pattern = ast.parse('[*args, str(ROOT / "windows_launcher.py")]', mode="eval").body
    return len(run.args) == 1 and ast.dump(run.args[0]) == ast.dump(pattern)


class BuildInputsTests(TestCase):
    def setUp(self):
        self.modules = artifact.ADAPTERS
        # Tiny reviewed references for the same four named adapters. Keep this
        # regression usable when product source moves; such drift must block
        # this *opt-in review*, not the normal package's test suite.
        self.blobs = tuple((module + ".py", (module + "\n").encode()) for module in self.modules)
        self.refs = tuple(inputs.AdapterSource(module, len(data), sha256(data).hexdigest())
                          for module, (_, data) in zip(self.modules, self.blobs))

    def check_fixture(self, blobs):
        with patch.object(inputs, "_DIRECT", self.refs):
            return inputs.check_direct_sources(blobs)

    def test_options_are_inert_and_match_the_existing_separate_artifact_plan(self):
        desc = inputs.describe_inputs()
        self.assertEqual(desc.mode_options, ("--onedir", "--windowed"))
        self.assertEqual(desc.reserved_entry, artifact.PLAN.entry_source)
        self.assertEqual(desc.path_and_name_options, (
            ("--name", "DotttttFreshWindowsQA"),
            ("--distpath", "evidence/desktop/fresh_frozen/_qa_output/dist"),
            ("--workpath", "evidence/desktop/fresh_frozen/_qa_output/work"),
            ("--specpath", "evidence/desktop/fresh_frozen/_qa_output/spec"),
            ("--paths", "."), ("--contents-directory", "_internal"),
        ))
        self.assertEqual(desc.hidden_imports, tuple(("--hidden-import", name) for name in self.modules))
        self.assertEqual(tuple(row.path for row in desc.direct_sources), tuple(p for p, _ in self.blobs))
        self.assertNotIn("windows_launcher.py", desc.reserved_entry)
        self.assertTrue(all(len(row.sha256) == 64 and row.size > 0 for row in desc.direct_sources))

    def test_matching_bytes_in_different_order_never_authorize_a_build(self):
        self.assertEqual(self.check_fixture(tuple(reversed(self.blobs))),
                         "direct_adapter_bytes_match_entry_not_reviewed")

    def test_changed_equal_length_or_line_ending_is_not_the_same_source(self):
        path, data = self.blobs[0]
        for different in (b"X" + data[1:], data.replace(b"\n", b"\r\n")):
            with self.subTest(different=different), self.assertRaisesRegex(ValueError, "direct_source_changed"):
                self.check_fixture(((path, different), *self.blobs[1:]))

    def test_reserved_entry_source_is_never_auto_approved(self):
        for value in (b"", b"# inert", self.blobs[1][1]):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "entry_source_not_reviewed"):
                self.check_fixture((*self.blobs, (artifact.PLAN.entry_source, value)))

    def test_extra_missing_or_duplicate_source_requires_separate_review(self):
        path, data = self.blobs[0]
        for files in (self.blobs[1:], (*self.blobs, self.blobs[0]), (*self.blobs, ("unexpected.py", b"")),
                      ((path.upper(), data), *self.blobs[1:]), (("../" + path, data), *self.blobs[1:])):
            with self.subTest(files=files), self.assertRaisesRegex(ValueError, "input_set_mismatch"):
                self.check_fixture(files)

    def test_source_file_bytes_must_be_fixed(self):
        for files in (list(self.blobs), ((self.blobs[0][0], bytearray(b"data")), *self.blobs[1:])):
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.check_fixture(files)

    def test_cannot_repoint_source_description_to_stock_spec_or_output(self):
        for change in ({"name": "Dottttt"}, {"entry_source": "windows_launcher.py"},
                       {"distribution": "windows-output/bundle"}, {"adapters": self.modules[:3]}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "isolated_plan_required"):
                inputs.describe_inputs(replace(artifact.PLAN, **change))

    def test_direct_input_pins_and_artifact_adapter_review_must_correspond(self):
        with patch.object(inputs, "_DIRECT", self.refs[:-1]), self.assertRaisesRegex(
                ValueError, "adapter_source_review_required"):
            inputs.describe_inputs()

    def test_unchanged_production_build_still_selects_only_its_normal_entry(self):
        # Real existing files, read only. This inspects two named source
        # selections; it is neither execution nor an audit of PowerShell.
        root = Path(__file__).resolve().parents[2]
        ps = (root / "windows/build.ps1").read_text(encoding="utf-8")
        py = (root / "windows/mobile_bundle.py").read_text(encoding="utf-8")
        self.assertEqual([line.strip() for line in ps.splitlines()
                          if line.strip().startswith("python ")],
                         ['python -B -m windows.mobile_bundle "$out"'])
        self.assertNotIn(artifact.ENTRY, ps.casefold())
        self.assertTrue(_stock_entry(py))
        altered = py.replace('str(ROOT / "windows_launcher.py")', 'str(ROOT / "unexpected.py")')
        self.assertNotEqual(altered, py)
        self.assertFalse(_stock_entry(altered))
