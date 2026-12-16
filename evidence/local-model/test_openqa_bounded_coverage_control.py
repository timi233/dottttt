"""Offline provider-neutral evidence-window diagnostic. Not a product retriever.

Window payload budget counts exact UTF-8 source bytes only, not printed metadata
or provider tokens. References come from a separate, prereviewed public fixture.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import re
from unittest import TestCase, main

from openqa_runner import canonical, require


@dataclass(frozen=True)
class Original:
    slot: int
    name: str
    payload: bytes
    sha256: str


@dataclass(frozen=True)
class Window:
    slot: int
    sha256: str
    start: int
    payload: bytes

    @property
    def end(self):
        return self.start + len(self.payload)


@dataclass(frozen=True)
class Witness:
    slot: int
    sha256: str
    start: int
    end: int
    text: bytes


def fingerprint(payload):
    return sha256(payload).hexdigest()


def packaged(files):
    return tuple(Original(i, name, text.encode(), fingerprint(text.encode()))
                 for i, (name, text) in enumerate(files, 1))


def check_originals(originals):
    require(1 <= len(originals) <= 3, "invalid original count")
    for pos, src in enumerate(originals, 1):
        require(type(src.slot) is int and pos == src.slot and type(src.payload) is bytes
                and 0 < len(src.payload) <= 8192 and fingerprint(src.payload) == src.sha256,
                "bad original identity")
        src.payload.decode("utf-8")
    require(len({s.name.casefold() for s in originals}) == len(originals), "duplicate filename")


def bounded(originals, *, per_source, total):
    """Equal-share remaining budget, then head and tail (never glue a gap)."""
    check_originals(originals)
    require(type(per_source) is type(total) is int and 1 <= per_source <= 8192
            and 0 <= total <= 16384, "invalid window budget")
    sizes = [min(len(s.payload), per_source) for s in originals]
    assigned = [0] * len(sizes)
    left = min(total, sum(sizes))
    while left:
        active = [i for i, size in enumerate(sizes) if assigned[i] < size]
        step = max(1, left // len(active))
        for i in active:
            n = min(step, left, sizes[i] - assigned[i])
            assigned[i] += n
            left -= n

    windows = []
    for src, n in zip(originals, assigned, strict=True):
        if not n:
            continue
        raw = src.payload
        if n == len(raw):
            bounds = ((0, n),)
        else:
            head = (n + 1) // 2
            tail = len(raw) - n // 2
            # Only shrink. Do not spill bytes into neighboring windows
            # or normalize offsets after slicing a multibyte character.
            while head and raw[head] & 0xc0 == 0x80:
                head -= 1
            while tail < len(raw) and raw[tail] & 0xc0 == 0x80:
                tail += 1
            bounds = ((0, head), (tail, len(raw)))
        for start, end in bounds:
            if start < end:
                windows.append(Window(src.slot, src.sha256, start, raw[start:end]))
    return tuple(windows)


def admissible_windows(originals, windows, *, per_source, total):
    check_originals(originals)
    used = [0] * len(originals)
    ranges = [[] for _ in originals]
    for w in windows:
        require(type(w.slot) is int and 1 <= w.slot <= len(originals), "unknown slot")
        src = originals[w.slot - 1]
        require(type(w.start) is int and type(w.payload) is bytes
                and 0 <= w.start < w.end <= len(src.payload) and w.sha256 == src.sha256
                and src.payload[w.start:w.end] == w.payload, "wrong original bytes")
        w.payload.decode("utf-8")
        used[w.slot - 1] += len(w.payload)
        ranges[w.slot - 1].append((w.start, w.end))
    require(sum(used) <= total and max(used) <= per_source, "window byte limit exceeded")
    for entries in ranges:
        require(len(entries) <= 2 and sorted(entries) == entries
                and all(a[1] < b[0] for a, b in zip(entries, entries[1:])),
                "duplicate, glued or out-of-order window")
    return {
        "bytes": sum(used),
        "truncated": [s.slot for s, n in zip(originals, used, strict=True)
                      if 0 < n < len(s.payload)],
        "omitted": [s.slot for s, n in zip(originals, used, strict=True) if not n],
    }


def known_witness(originals, annotated):
    slot, number, prior, quote = annotated
    src = originals[slot - 1]
    rows = src.payload.split(b"\n")
    raw = quote.encode()
    matches = list(re.finditer(re.escape(raw), rows[number - 1]))
    start = sum(len(s) + 1 for s in rows[:number - 1]) + matches[prior].start()
    return Witness(slot, src.sha256, start, start + len(raw), raw)


def visible(witness, windows):
    return any(w.slot == witness.slot and w.sha256 == witness.sha256
               and w.start <= witness.start < witness.end <= w.end
               and w.payload[witness.start - w.start:witness.end - w.start] == witness.text
               for w in windows)


def diagnostic(pack, originals, windows, *, per_source, total):
    require(packaged(pack["files"]) == originals, "reviewed originals changed")
    scope = admissible_windows(originals, windows, per_source=per_source, total=total)
    full_scope = not (scope["truncated"] or scope["omitted"])
    rows = {}
    for question in pack["questions"]:
        gold = tuple(known_witness(originals, loc)
                     for _, witnesses in question["claims"] for loc in witnesses)
        hits = sum(visible(item, windows) for item in gold)
        rows[question["id"]] = {
            "status": question["status"],
            "retained": hits, "required": len(gold),
            # No evidence of semantic absence from partial or omitted originals.
            # Strict policy also withholds full coverage on partial originals
            # even when all currently annotated positive spans remain visible.
            "coverage": full_scope and hits == len(gold),
        }
    return scope | {"slots": rows, "packet_coverage": all(r["coverage"] for r in rows.values())}

A_PAD = "记录已复核；" * 80
B_PAD = "Calibration log: " + "dry " * 12
PACKS = (
    {
        "id": "zh-maint",
        "files": (
            ("窗口.md", "十八号机组检修记录\n作业点位：北段\n留档摘要\n"
             "窗口代号（备用）：C17；" + A_PAD + "窗口代号（本次）：C17\n"),
            ("许可.log", "必须在卸压复测通过后开始\n转运批次登记：T03\n"),
            ("库位.txt", "临时转运点登记：北坡\n转运批次登记：T08\n"),
        ),
        # Each target is an independently specified line-relative byte anchor:
        # (one-based slot, one-based physical line, prior occurrence count, exact quote).
        # Both same-line C17 values remain in the public documents.
        "questions": (
            {"id": "q8x", "text": "当天检修启用哪个窗口代号，还需满足哪条准入条件？",
             "term": "C17", "status": "answer",
             "claims": (("C17", ((1, 4, 1, "C17"), (2, 1, 0, "必须在卸压复测通过后开始"))),)},
            {"id": "q4v", "text": "转运批次有唯一可用登记吗？若相互不一致，给出全部登记。",
             "term": "转运批次登记", "status": "conflict",
             "claims": (("T03", ((2, 2, 0, "T03"),)), ("T08", ((3, 2, 0, "T08"),)))},
            {"id": "q7k", "text": "哪位是当日最终交接人？",
             "term": "交接人", "status": "missing", "claims": ()},
        ),
    },
    {
        "id": "en-dispatch",
        "files": (
            ("dispatcher.md", "Dispatch brief\nLive bin code: A09\n"
             "Yard route training example: W00\nYard route retired sample: W01\n"
             "Yard route live dispatch: W07\nYard route review example: W03\n"
             "Yard route printer example: W05\n"),
            ("handoff.log", "Permit is valid only after safety review.\n"
             "Standby bin code: A09\n" + B_PAD + "\n"),
            ("yard.txt", "Yard route live facilities: W11\nNext check: Friday\n"),
        ),
        "questions": (
            {"id": "q9p", "text": "Which yard route is valid? Report both live entries if they conflict.",
             "term": "Yard route", "status": "conflict",
             "claims": (("W07", ((1, 5, 0, "W07"),)), ("W11", ((3, 1, 0, "W11"),)))},
            {"id": "q5u", "text": "What is the approved courier fee?",
             "term": "courier fee", "status": "missing", "claims": ()},
            {"id": "q2c", "text": "Which bin code is live, and what condition applies to the permit?",
             "term": "bin code", "status": "answer",
             "claims": (("A09", ((1, 2, 0, "A09"), (2, 1, 0, "Permit is valid only after safety review."))),)},
        ),
    },
)

ORIGINAL_SHA = (
    "ed41bb587b0a5f36751e3373d30380b604b85ceef186e3fcd6c29f3fde59c0ce",
    "80d65542df6db64ba671faee00c06b07b6a04abb3491842d54f0c48068919879",
    "765fd09ffda82f7b4823cca82219cee503012ebfe3b30a2b44a1579eed409f08",
    "77c3661cde381cf5d8e7516f25f871b356d95eac3fc23052a3a8d936e19bc537",
    "5999e66877da2ebcb79e8bf174110480164e8e6f47c50bc83f39dc785671ef8f",
    "3c3595bfe42ca8b6d6bc72435312c5bbd4739f6560c7e1cc1b28297430c65d4c",
)

DUPLICATE = ("standby tag: J01;" + "退役记录" * 21 + "approved tag: J01;"
             + "候补记录" * 21 + "end\n")
CONFLICT = ("Gate schedule\n" + "审阅" * 30 + "\nGate assignment L41\n" +
            "已归档" * 25 + "\nGate assignment L98\n")
ADVERSARIAL = {
    "id": "midspan",
    "files": (("handoff.md", DUPLICATE), ("gates.log", CONFLICT), ("mirror.txt", DUPLICATE)),
    "questions": (
        {"id": "A", "status": "answer", "claims": (("J01", ((3, 1, 1, "J01"),)),)},
        {"id": "C", "status": "conflict",
         "claims": (("L41", ((2, 3, 0, "L41"),)), ("L98", ((2, 5, 0, "L98"),)))},
        {"id": "M", "status": "missing", "claims": ()},
    ),
}


def run(pack, per_source, total):
    originals = packaged(pack["files"])
    receipt = bounded(originals, per_source=per_source, total=total)
    return diagnostic(pack, originals, receipt, per_source=per_source, total=total)


class BoundedEvidenceControls(TestCase):
    def test_reuse_six_sources_without_adjusting_gold(self):
        self.assertEqual(tuple(s.sha256 for pack in PACKS for s in packaged(pack["files"])),
                         ORIGINAL_SHA)
        expected = {
            "tight": (8, 8, 3, 6, 1),
            "whole": (8, 8, 6, 6, 2),
        }
        for mode, per, total in (("tight", 400, 1200), ("whole", 2048, 2304)):
            with self.subTest(mode=mode):
                summary = {p["id"]: run(p, per, total) for p in PACKS}
                rows = [r for pack in summary.values() for r in pack["slots"].values()]
                totals = (sum(r["retained"] for r in rows), sum(r["required"] for r in rows),
                          sum(r["coverage"] for r in rows), len(rows),
                          sum(p["packet_coverage"] for p in summary.values()))
                print(canonical({"budget": mode, "per_source": per, "total": total,
                                 "packs": summary, "totals": totals}).decode())
                self.assertEqual(totals, expected[mode])

    def test_only_one_conflict_witness_and_irrelevant_duplicate_do_not_pass(self):
        fixture = ADVERSARIAL
        full = run(fixture, 2048, 4096)
        clipped = run(fixture, 80, 240)
        print(canonical({"adversarial_full": full, "adversarial_clipped": clipped}).decode())
        self.assertTrue(full["packet_coverage"])
        self.assertEqual(clipped["truncated"], [1, 2, 3])
        self.assertEqual(clipped["slots"]["A"]["retained"], 0)
        self.assertEqual(clipped["slots"]["C"]["retained"], 1)
        self.assertFalse(clipped["slots"]["M"]["coverage"])
        self.assertFalse(clipped["packet_coverage"])

    def test_same_digest_in_different_slot_cannot_satisfy_omitted_original(self):
        ref = (3, 1, 1, "J01")
        orig = packaged(ADVERSARIAL["files"])
        self.assertEqual(orig[0].sha256, orig[2].sha256)
        windows = bounded(orig, per_source=8192, total=8192)
        gold = known_witness(orig, ref)
        self.assertTrue(visible(gold, windows))
        missing = tuple(w for w in windows if w.slot != 3)
        self.assertFalse(visible(gold, missing))
        r = diagnostic(ADVERSARIAL, orig, missing, per_source=8192, total=8192)
        self.assertEqual(r["omitted"], [3])
        self.assertFalse(r["slots"]["M"]["coverage"])
        self.assertFalse(r["packet_coverage"])

    def test_byte_scope_utf8_limits_duplicates_and_tampering(self):
        orig = packaged((("one.txt", "🧪合格\n"), ("two.md", "ab"), ("three.log", "继\n")))
        for total in range(27):
            for per in range(1, 20):
                with self.subTest(total=total, per=per):
                    invoke = dict(per_source=per, total=total)
                    cut = bounded(orig, **invoke)
                    checks = admissible_windows(orig, cut, **invoke)
                    assert checks["bytes"] <= total
                    for w in cut:
                        self.assertEqual(w.payload.decode().encode(), w.payload)
        windows = bounded(orig, per_source=60, total=90)
        bad = (
            windows + (windows[-1],),
            (replace(windows[0], sha256="0" * 64), *windows[1:]),
            (replace(windows[0], payload=b"fake"), *windows[1:]),
            (replace(windows[0], start=1), *windows[1:]),
        )
        for attempt in bad:
            with self.assertRaises(ValueError):
                admissible_windows(orig, attempt, per_source=60, total=90)

    def test_rehashed_replacement_cannot_retarget_the_review_scope(self):
        pack = PACKS[1]
        files = list(pack["files"])
        name, text = files[0]
        files[0] = name, text.replace("Live bin code", "Standby code")
        orig = packaged(files)
        windows = bounded(orig, per_source=8192, total=8192)
        with self.assertRaisesRegex(ValueError, "reviewed originals changed"):
            diagnostic(pack, orig, windows, per_source=8192, total=8192)

    def test_reference_cannot_cross_a_head_tail_gap(self):
        orig = packaged((("terms.txt", "BB段中长句FF"),))
        short = bounded(orig, per_source=4, total=4)
        self.assertEqual([w.payload for w in short], [b"BB", b"FF"])
        self.assertFalse(visible(known_witness(orig, (1, 1, 0, "BB段中长句FF")), short))
        full = bounded(orig, per_source=24, total=24)
        self.assertTrue(visible(known_witness(orig, (1, 1, 0, "BB段中长句FF")), full))


if __name__ == "__main__":
    main(verbosity=2)
