"""Offline fixture seam joining sealed complete source bytes to slot acceptance.

No model, transport, retrieval or product hook. A trusted fixture consumer may
inspect the immutable dispatched request; the seam does not invoke a callback.
"""
from hashlib import sha256
from typing import NamedTuple

from openqa_negative_verifier import FILES, QUESTION
from openqa_slot_acceptance import FIXTURE, SLOTS, accept as accept_slots
from openqa_source_pack import SourcePackError, SourceReceipt, build_evidence_pack, manifest_identity


# This pre-run pin comes from the frozen test fixture, never from a caller's
# replacement manifest, source bytes or reply. Even unused originals are bound.
_ORIGINALS = tuple((name, ("\n".join(lines) + "\n").encode("utf-8"))
                   for name, lines in FILES.items())
_RECEIPTS = tuple(SourceReceipt(slot, name, len(raw), sha256(raw).hexdigest())
                  for slot, (name, raw) in enumerate(_ORIGINALS, 1))
_PIN = manifest_identity(_RECEIPTS)
_PINNED_SOURCES = tuple((receipt, raw)
                        for receipt, (_, raw) in zip(_RECEIPTS, _ORIGINALS, strict=True))


class _Dispatch(NamedTuple):
    fixture: str
    question: str
    sources: tuple


def _complete_snapshot(manifest, blobs, limits):
    try:
        pack = build_evidence_pack(manifest, blobs, expected_manifest_sha256=_PIN,
                                   per_source=limits[0], total=limits[1], enabled=True)
        sources = pack.complete_sources()
    except (SourcePackError, UnicodeError):
        return None
    return sources if sources == _PINNED_SOURCES else None


def _limits_equal(now, installed):
    # Python equality alone admits True as an alias for 1.
    return all(type(value) is int for value in now) and now == installed


def _source_quotes_match(accepted, snapshot):
    originals = {receipt.name: raw.decode("utf-8").removesuffix("\n").split("\n")
                 for receipt, raw in snapshot}
    if tuple(answer["slot"] for answer in accepted["answers"]) != SLOTS:
        return False
    for answer in accepted["answers"]:
        for source in answer["sources"]:
            lines = originals.get(source["file"], ())
            line = source["line"]
            if not 1 <= line <= len(lines) or source["quote"] != lines[line - 1]:
                return False
    return True


class InstalledFixture:
    """One local request lifecycle; handles are capabilities by object identity.

    This fixture is synchronous and not thread-safe. Handles are neither
    provider identities nor security boundaries against arbitrary in-process
    code; they only bind the trusted harness's two explicit handoffs.
    """
    def __init__(self):
        self._pending = None
        self._dispatched = None

    def install(self, manifest, blobs, *, per_source, total, enabled=False):
        # Every installation supersedes pending and dispatched requests.
        self._pending = self._dispatched = None
        if enabled is not True:
            return None
        limits = per_source, total
        complete = _complete_snapshot(manifest, blobs, limits)
        if complete is None:
            return None
        ticket = object()
        self._pending = ticket, limits, complete
        return ticket

    def revoke(self, ticket):
        """The trusted mock owner cancels only this synthetic attempt."""
        pending = self._pending is not None and ticket is self._pending[0]
        dispatched = self._dispatched is not None and ticket is self._dispatched[0]
        if not (pending or dispatched):
            return False
        self._pending = self._dispatched = None
        return True

    def dispatch(self, ticket, manifest, blobs, *, per_source, total):
        if self._pending is None or ticket is not self._pending[0]:
            return None
        _, prior_limits, prior = self._pending
        self._pending = None  # no retry for this installation, even on denial
        limits = per_source, total
        if (not _limits_equal(limits, prior_limits)
                or _complete_snapshot(manifest, blobs, limits) != prior):
            return None
        request = _Dispatch(FIXTURE, QUESTION, prior)
        self._dispatched = ticket, request, limits, prior
        return request

    def accept_response(self, request, manifest, blobs, raw_reply, *, per_source, total):
        if self._dispatched is None or request is not self._dispatched[1]:
            return accept_slots(None)
        _, _, prior_limits, prior = self._dispatched
        self._dispatched = None  # success, invalid reply and source drift are all terminal
        limits = per_source, total
        if (not _limits_equal(limits, prior_limits)
                or _complete_snapshot(manifest, blobs, limits) != prior):
            return accept_slots(None)
        scoped = accept_slots(raw_reply)
        if scoped["status"] == "verified_fixture" and not _source_quotes_match(scoped, prior):
            return accept_slots(None)
        return scoped
