"""Test-only opt-in exact date/version sorting with record notes. No model."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import PurePath
import re
import unicodedata
import unittest

from attachment_chronology import Chronology, _key

HEADER = "# PA-FIELDS/1"
FIELDS = re.compile(r"(Date|日期|Version|版本号)[:：] ([^\r\n]+)")
KINDS = {"Date": "date", "日期": "date", "Version": "version", "版本号": "version"}
FIELD_SHAPED_NOTE = re.compile(r"(?:date|日期|version|版本号?)\s*[:：]", re.I | re.ASCII)
BLOCK = re.compile(r"(?:[<>|]|\x60{3}|~~~)")
QUESTIONS = {"date": "Sort the attachments by date", "version": "Sort the attachments by version"}


@dataclass(frozen=True)
class Record:
    slot: int
    line: int
    name: str
    sha256: str
    value: str
    original: str
    key: object


@dataclass(frozen=True)
class Review:
    records: tuple[Record, ...] = ()
    reason: str | None = None
    slot: int | None = None
    line: int | None = None


def profile(kind, originals, *, enabled=False):
    """Only exact declared field order, not a latest/valid decision."""
    if enabled is not True:
        return Review(reason="format_profile_not_enabled")
    if kind not in QUESTIONS or type(originals) is not tuple or not 2 <= len(originals) <= 3:
        return Review(reason="batch_or_question_out_of_scope")
    rows = []
    for position, (filename, raw, digest) in enumerate(originals, 1):
        if (type(filename) is not str or not filename.isprintable()
                or any(c in filename for c in ("/", "\\", ":"))
                or PurePath(filename).suffix.lower() != ".txt"
                or type(raw) is not bytes or not 1 <= len(raw) <= 8192
                or digest != sha256(raw).hexdigest()):
            return Review(reason="original_invalid", slot=position)
        try:
            lines = raw.decode("utf-8").split("\n")
        except UnicodeError:
            return Review(reason="original_invalid", slot=position)
        if lines[0] != HEADER:
            return Review(reason="profile_marker_required", slot=position, line=1)
        found = {}
        for n, line in enumerate(lines[1:], 2):
            if not line:
                continue
            if (len(line.encode("utf-8")) > 400 or BLOCK.search(line)
                    or any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in line)):
                return Review(reason="unsafe_or_overlong_line", slot=position, line=n)
            if line.startswith("# "):
                # A visibly commented-out declaration is not an ordinary note.
                if FIELD_SHAPED_NOTE.search(line[2:]):
                    return Review(reason="field_shaped_comment", slot=position, line=n)
                continue
            field = FIELDS.fullmatch(line)
            if field is None:
                return Review(reason="undeclared_or_unformatted_line", slot=position, line=n)
            tag, value = field.groups()
            field_kind = KINDS[tag]
            try:
                key = _key(field_kind, value)
            except ValueError:
                return Review(reason="invalid_declared_field", slot=position, line=n)
            if field_kind in found:
                return Review(reason="repeated_declared_field", slot=position, line=n)
            found[field_kind] = Record(position, n, filename, digest, value, line, key)
        if kind not in found:
            return Review(reason="no_declared_sort_field", slot=position)
        rows.append(found[kind])
    if kind == "version" and len({len(r.key) for r in rows}) != 1:
        return Review(reason="mixed_version_component_counts")
    return Review(tuple(sorted(rows, key=lambda r: r.key)))


def originals(*entries):
    return tuple((f"source-{i}.txt", text.encode(), sha256(text.encode()).hexdigest())
                 for i, text in enumerate(entries, 1))


def legacy(kind, src):
    task = Chronology.parse(QUESTIONS[kind])
    assert task is not None
    for i, (name, raw, digest) in enumerate(src, 1):
        task.admit(name, raw, digest, i)
    return task.report(expected=len(src))


def framed(note, fields):
    return f"{HEADER}\n# {note}\n{fields}\n"


def flat_note(note, fields):
    return f"说明：{note}\n{fields}\n"


@dataclass(frozen=True)
class Scenario:
    name: str
    kind: str
    docs: tuple[tuple[str, str], ...]  # (note, exact declared fields)
    expected: tuple[int, ...]


SCENARIOS = (
    Scenario("late-release", "date",
             (("原计划晚些更新", "日期: 2026-12-20"), ("审批另有会议纪要", "日期: 2026-12-18")), (2, 1)),
    Scenario("numeric-release", "version",
             (("First training draft", "Version: v2.11"), ("Lab handoff note", "Version: v2.9"),
              ("Next rollout meeting", "Version: v2.10")), (2, 3, 1)),
    Scenario("same-day-order", "date",
             (("在财务会议前归档", "Date: 2026-07-19"), ("这是复核时的非正式说明", "日期: 2026-07-19"),
              ("更早的留档", "Date: 2026-06-19")), (3, 1, 2)),
    Scenario("both-declarations", "version",
             (("登记日不是生效日", "日期: 2026-03-01\n版本号: 3.2.0"),
              ("历史附件仍保留", "Date: 2026-03-10\nVersion: v3.1.1")), (2, 1)),
    Scenario("not-a-time-parser", "date",
             (("The 14:00 calendar message is for training", "Date: 2026-04-20"),
              ("Comments are not deadlines", "Date: 2026-04-21")), (1, 2)),
    Scenario("version-prefix-tie", "version",
             (("以前缀开头的标法", "版本号: V1.5"), ("第二条同版本", "Version: 1.5"),
              ("此前的旧版本", "Version: v1.4")), (3, 1, 2)),
)


class ExplicitCommentedFieldsControl(unittest.TestCase):
    def test_baseline_declines_six_but_reference_preserves_exact_order(self):
        baseline, accepted, workaround, witnesses = 0, 0, 0, 0
        for case in SCENARIOS:
            with self.subTest(case=case.name):
                src = originals(*(framed(note, fields) for note, fields in case.docs))
                baseline += not legacy(case.kind, src).startswith("未排序")
                decision = profile(case.kind, src, enabled=True)
                self.assertIsNone(decision.reason)
                self.assertEqual(tuple(row.slot for row in decision.records), case.expected)
                accepted += bool(decision.records)
                for row in decision.records:
                    name, raw, digest = src[row.slot - 1]
                    self.assertEqual((row.name, row.sha256), (name, digest))
                    self.assertEqual(row.original, raw.decode().split("\n")[row.line - 1])
                    witnesses += 1
                plain = originals(*(flat_note(note, fields) for note, fields in case.docs))
                flat_result = legacy(case.kind, plain)
                workaround += not flat_result.startswith("未排序")
                # Summary's final highest/most-recent row repeats the last group.
                groups = flat_result.split("\n\n", 1)[0].splitlines()[1:-1]
                order = tuple(int(n) for group in groups for n in re.findall(r"附件 (\d+)", group))
                self.assertEqual(order, case.expected)
                self.assertIn("不判断哪份有效", flat_result)
        self.assertEqual((baseline, accepted, workaround, witnesses), (0, 6, 6, 15))
        print(json.dumps({"profiled_batches": len(SCENARIOS),
                          "current_declares_order": baseline, "offline_reference": accepted,
                          "existing_flat_note_format": workaround, "exact_witnesses": witnesses}))

    def test_unmarked_or_unformatted_prose_stays_unavailable(self):
        naked = originals("审批会议纪要\n日期: 2026-12-18\n", "日期: 2026-12-20\n")
        self.assertTrue(legacy("date", naked).startswith("未排序"))
        self.assertEqual(profile("date", naked, enabled=True),
                         Review(reason="profile_marker_required", slot=1, line=1))
        injected = originals(f"{HEADER}\n审批会议纪要\nDate: 2026-12-18\n",
                             framed("another note", "Date: 2026-12-20"))
        self.assertEqual(profile("date", injected, enabled=True),
                         Review(reason="undeclared_or_unformatted_line", slot=1, line=2))

    def test_adversarial_comment_declarations_never_turn_into_partial_success(self):
        clean = framed("change control", "Date: 2026-12-20")
        variants = (
            ("# Date: 2026-12-31\nDate: 2026-12-25", "field_shaped_comment"),
            ("# 文本中嵌入 日期：2026-12-31\nDate: 2026-12-25", "field_shaped_comment"),
            ("Date: 2026-12-25\n日期: 2026-12-26", "repeated_declared_field"),
            ("Date: 2026-02-29", "invalid_declared_field"),
            ("# > Date: 2026-12-25\nDate: 2026-12-25", "unsafe_or_overlong_line"),
            ("# 等待\u202E确认\nDate: 2026-12-25", "unsafe_or_overlong_line"),
            ("# " + "z" * 401 + "\nDate: 2026-12-25", "unsafe_or_overlong_line"),
            ("Version: v2.9", "no_declared_sort_field"),
            ("Date: 2026-12-25\nVersion: v2.09", "invalid_declared_field"),
            ("- Date: 2026-12-25", "undeclared_or_unformatted_line"),
        )
        for tail, reason in variants:
            with self.subTest(reason=reason, tail=tail[:30]):
                batch = originals(clean, HEADER + "\n" + tail + "\n")
                self.assertTrue(legacy("date", batch).startswith("未排序"))
                result = profile("date", batch, enabled=True)
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.records, ())
                self.assertEqual(result.slot, 2)

    def test_opt_in_and_original_scope_never_silently_changed(self):
        docs = originals(framed("same namespace", "Version: v2.10"),
                         framed("previous entry", "Version: v2.9"))
        self.assertEqual(profile("version", docs).reason, "format_profile_not_enabled")
        self.assertEqual(profile("version", docs, enabled=1).reason, "format_profile_not_enabled")
        name, raw, sha = docs[1]
        self.assertEqual(profile("version", (docs[0], (name, raw+b"# note", sha)), enabled=True).reason,
                         "original_invalid")
        mixed = originals(framed("same namespace", "Version: v2.10"),
                          framed("not same convention", "Version: v2.9.1"))
        self.assertEqual(profile("version", mixed, enabled=True).reason,
                         "mixed_version_component_counts")


if __name__ == "__main__":
    unittest.main(verbosity=2)
