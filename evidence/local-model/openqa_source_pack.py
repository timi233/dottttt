"""Explicit offline source packaging for TXT fixtures; no model or product hook.

A caller supplies an independently frozen manifest from its trusted ingestion
boundary. This helper proves byte identity and the scope of a bounded snapshot;
it never proves claims, absence, conflict, authorization, or release readiness.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
import unicodedata


MAX_FILES = 3
MAX_ORIGINAL_BYTES = 8192
MAX_OUTPUT_BYTES = 16384
MAX_MANIFEST_BYTES = 4096
_SHA256 = re.compile(r"[0-9a-f]{64}")


class SourcePackError(ValueError):
    pass


class SourceScopeIncomplete(SourcePackError):
    """A partial snapshot is diagnostic only, never an offline QA input."""


@dataclass(frozen=True, slots=True)
class SourceReceipt:
    slot: int
    name: str
    byte_length: int
    sha256: str

    @property
    def label(self):
        """Plain text: same upload names remain distinguishable by slot."""
        return f"附件 {self.slot} · {self.name}"


@dataclass(frozen=True, slots=True)
class SourceBytes:
    slot: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class Window:
    start: int
    payload: bytes

    @property
    def end(self):
        return self.start + len(self.payload)


@dataclass(frozen=True, slots=True)
class Source:
    original: SourceReceipt
    windows: tuple[Window, ...]

    @property
    def unavailable(self):
        """Half-open byte gaps in this source, never normalized."""
        after = 0
        gaps = []
        for window in self.windows:
            if after < window.start:
                gaps.append((after, window.start))
            after = window.end
        if after < self.original.byte_length:
            gaps.append((after, self.original.byte_length))
        return tuple(gaps)

    @property
    def state(self):
        if not self.windows:
            return "omitted_by_budget"
        return "truncated" if self.unavailable else "complete"


@dataclass(frozen=True, slots=True)
class EvidencePack:
    manifest_sha256: str
    sources: tuple[Source, ...]

    @property
    def payload_bytes(self):
        return sum(len(w.payload) for src in self.sources for w in src.windows)

    @property
    def state(self):
        return "complete" if all(not src.unavailable for src in self.sources) else "incomplete"

    def complete_sources(self):
        """Expose QA input only if every sealed source is whole.

        Even on success, no generated answer or verified claim is implied.
        """
        if self.state != "complete":
            raise SourceScopeIncomplete("one or more sources were truncated or omitted")
        return tuple((src.original, src.windows[0].payload) for src in self.sources)


def _digest(raw):
    return sha256(raw).hexdigest()


def _valid_name(name):
    return (type(name) is str and name == name.strip() and name.isprintable()
            and all(c not in name for c in ("/", "\\", ":"))
            and 4 < len(name.encode("utf-8")) <= 160 and name.casefold().endswith(".txt"))


def _validated_manifest(manifest):
    if type(manifest) is not tuple or not 1 <= len(manifest) <= MAX_FILES:
        raise SourcePackError("expected one to three trusted source receipts")
    fields = []
    for slot, r in enumerate(manifest, 1):
        if (type(r) is not SourceReceipt or type(r.slot) is not int or r.slot != slot
                or not _valid_name(r.name)
                or type(r.byte_length) is not int or not 1 <= r.byte_length <= MAX_ORIGINAL_BYTES
                or type(r.sha256) is not str or _SHA256.fullmatch(r.sha256) is None):
            raise SourcePackError("invalid receipt or wrong slot")
        fields.append((r.slot, r.name, r.byte_length, r.sha256))
    return _digest(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise SourcePackError("duplicate field in upload manifest")
    return obj


def _invalid_number(_):
    raise SourcePackError("invalid number in upload manifest")


def normalize_upload_manifest(raw):
    """Decode the exact offline upload manifest schema without sorting or deduping.

    Normalization validates shape but grants no authority: these receipts
    must still match a separately pinned and trusted upload manifest.
    """
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_MANIFEST_BYTES:
        raise SourcePackError("invalid upload manifest byte size")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_constant=_invalid_number)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise SourcePackError("upload manifest must be UTF-8 JSON") from None
    if type(doc) is not dict or doc.keys() != {"files"} or type(doc["files"]) is not list:
        raise SourcePackError("upload manifest requires a files array")
    if not 1 <= len(doc["files"]) <= MAX_FILES:
        raise SourcePackError("expected one to three upload entries")
    keys = {"slot", "name", "byte_length", "sha256"}
    receipts = []
    for entry in doc["files"]:
        if type(entry) is not dict or entry.keys() != keys:
            raise SourcePackError("invalid upload manifest fields")
        receipts.append(SourceReceipt(**entry))
    normalized = tuple(receipts)
    _validated_manifest(normalized)
    return normalized


def manifest_identity(manifest):
    """Canonical receipt hash for a separate trusted pre-run pin."""
    return _validated_manifest(manifest)


def _validate_source(receipt, blob):
    if (type(blob) is not SourceBytes or type(blob.slot) is not int or blob.slot != receipt.slot
            or type(blob.payload) is not bytes or len(blob.payload) != receipt.byte_length
            or _digest(blob.payload) != receipt.sha256):
        raise SourcePackError("blob does not match its sealed receipt")
    try:
        text = blob.payload.decode("utf-8")
    except UnicodeDecodeError:
        raise SourcePackError("original is not exact UTF-8") from None
    if not text.strip() or any(c not in "\n\t" and unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"}
                               for c in text):
        raise SourcePackError("expected nonblank UTF-8 LF text without hidden controls")


def _allowances(manifest, per_source, total):
    caps = [min(r.byte_length, per_source) for r in manifest]
    remaining = min(total, sum(caps))
    assigned = [0] * len(caps)
    while remaining:
        active = [i for i, cap in enumerate(caps) if assigned[i] < cap]
        step = max(1, remaining // len(active))
        for i in active:
            part = min(step, remaining, caps[i] - assigned[i])
            assigned[i] += part
            remaining -= part
    return assigned


def _windows(payload, allowance):
    if not allowance:
        return ()
    if allowance == len(payload):
        return (Window(0, payload),)
    # Shrink head/tail to complete UTF-8 characters and keep the omitted gap.
    head, tail = (allowance + 1) // 2, len(payload) - allowance // 2
    while head and payload[head] & 0xc0 == 0x80:
        head -= 1
    while tail < len(payload) and payload[tail] & 0xc0 == 0x80:
        tail += 1
    return tuple(Window(a, payload[a:b]) for a, b in ((0, head), (tail, len(payload))) if a < b)


def build_evidence_pack(manifest, blobs, *, expected_manifest_sha256, per_source, total, enabled=False):
    """Build a bounded diagnostic snapshot from already-authorized synthetic originals.

    No I/O. The two caps bound raw window payload bytes, not model tokens or
    serialized metadata. A manifest and pin supplied together by an untrusted
    party establish no trust: callers must pin the expected manifest separately.
    """
    if enabled is not True:
        raise SourcePackError("explicit offline source packaging is required")
    if not (type(per_source) is int and 1 <= per_source <= MAX_ORIGINAL_BYTES
            and type(total) is int and 0 <= total <= MAX_OUTPUT_BYTES):
        raise SourcePackError("invalid raw-byte budget")
    identity = _validated_manifest(manifest)
    if type(expected_manifest_sha256) is not str or identity != expected_manifest_sha256:
        raise SourcePackError("source manifest changed since pre-run pin")
    if type(blobs) is not tuple or len(blobs) != len(manifest):
        raise SourcePackError("missing or extra source blob")
    for receipt, blob in zip(manifest, blobs, strict=True):
        _validate_source(receipt, blob)
    caps = _allowances(manifest, per_source, total)
    return EvidencePack(identity, tuple(Source(r, _windows(b.payload, cap))
                                         for r, b, cap in zip(manifest, blobs, caps, strict=True)))
