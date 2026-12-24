"""Uninstalled, byte-only inert history review. NO acquisition or restoration.

A trusted caller would have to supply already-materialized bytes deliberately
provided by the person (or explicit plain-text input, encoded as UTF-8 here).
This module never selects or opens a file, dereferences a pathname/URL, reads
the clipboard, contacts a server, restores a workspace or invokes a model.
A browser File/Blob picker is not a proof of safe native regular-file
acquisition. This candidate does not implement any such picker.

Review/digest bind *the supplied bytes*, not their provenance, original file
identity, author, truth, original line endings or a user's physical gesture.
The explicit flags below are a fixture caller contract, NOT an auth mechanism.
"""
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock

from ordinary_history_archive import MAX_FILE_BYTES, decode_history, encode_history


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class LiteralHistory:
    title: str
    messages: tuple


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class BytesReview:
    source: str
    byte_count: int
    sha256: str
    literal: LiteralHistory


def _bytes(value):
    # No coercion, __fspath__, read(), stream, URL, File/Blob, arbitrary
    # iterable or filename. Arrival already happened outside this parser.
    return value if type(value) is bytes and 1 <= len(value) <= MAX_FILE_BYTES else None


def _paste(value):
    # Bound character count *before* encoding, then the actual UTF-8 byte
    # count. The input is already a plain Python string. It may have been
    # transformed by a clipboard/editor; never assert original file bytes.
    if type(value) is not str or not 1 <= len(value) <= MAX_FILE_BYTES:
        return None
    try:
        return _bytes(value.encode("utf-8", "strict"))
    except UnicodeError:
        return None


class BytesReviewSession:
    """A local fixture-only preview lifecycle, not a live application entry.

    At most one immutable snapshot is offered. Any new input/cancel revokes
    the old generation, including an in-flight parse. Confirmation consumes
    only its exact current offer and byte-for-byte input, and returns solely
    literal text; it cannot create messages, memory, operations, files or IDs.

    Dropping references is not secure erasure; a UI retaining an old preview
    would still own those strings. No session is persisted or resumed.
    """
    def __init__(self):
        self._lock = Lock()
        self._generation = object()
        self._review = None
        self._raw = None

    def cancel(self):
        with self._lock:
            self._generation = object()
            self._review = self._raw = None

    def _prepare(self, value, source, explicit):
        with self._lock:
            generation = self._generation = object()
            self._review = self._raw = None
        if explicit is not True:
            return None
        data = _bytes(value) if source == "supplied-bytes" else _paste(value)
        if data is None:
            return None
        try:
            title, rows = decode_history(data)
        except ValueError:
            return None
        review = BytesReview(source, len(data), sha256(data).hexdigest(), LiteralHistory(title, rows))
        with self._lock:
            if generation is not self._generation:
                return None
            self._review, self._raw = review, data
            return review

    def prepare_bytes(self, data, *, explicit_input=False):
        return self._prepare(data, "supplied-bytes", explicit_input)

    def prepare_paste(self, text, *, explicit_input=False):
        return self._prepare(text, "supplied-plain-text-utf8", explicit_input)

    def _confirm(self, review, value, source, explicit):
        data = _bytes(value) if source == "supplied-bytes" else _paste(value)
        with self._lock:
            if review is None or review is not self._review:
                # A late stale button cannot consume a newer, valid review.
                return None
            expected = self._raw
            self._generation = object()
            self._review = self._raw = None
            if (explicit is not True or source != review.source or data is None
                    or data != expected):
                return None
            return review.literal

    def confirm_bytes(self, review, data, *, confirmed=False):
        return self._confirm(review, data, "supplied-bytes", confirmed)

    def confirm_paste(self, review, text, *, confirmed=False):
        return self._confirm(review, text, "supplied-plain-text-utf8", confirmed)


def literal_preview_text(history):
    """Plain text for a read-only widget (e.g. DOM textContent), NEVER HTML.

    The caller must choose a genuine non-interpreting text sink, not innerHTML,
    a Markdown renderer, automatic hyperlinks, shell, prompt or database.
    """
    if (type(history) is not LiteralHistory or type(history.messages) is not tuple
            or any(type(row) is not tuple for row in history.messages)):
        raise ValueError("literal history preview required")
    # A caller could construct a dataclass by hand. Reuse the existing strict
    # schema/size checks; do not coerce its fields or invoke arbitrary objects.
    encode_history(history.title, history.messages)
    return history.title + "\n" + "".join(
        ("用户" if role == "user" else "助手") + "\n" + text + "\n\n"
        for role, text in history.messages)
