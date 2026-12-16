"""Offline fixture seam joining sealed complete source bytes to slot acceptance.

No model, transport, retrieval or product hook. A trusted fixture consumer may
inspect the immutable dispatched request; the seam does not invoke a callback.
"""
from hashlib import sha256
from typing import NamedTuple

from openqa_negative_verifier import BILINGUAL_FILES, BILINGUAL_QUESTION, FILES, QUESTION
from openqa_slot_acceptance import BILINGUAL_FIXTURE, FIXTURE, SLOTS, accept as accept_slots
from openqa_source_pack import SourcePackError, SourceReceipt, build_evidence_pack, manifest_identity


class _Profile(NamedTuple):
    fixture: str
    question: str
    manifest_sha256: str
    sources: tuple


def _sealed_profile(fixture, question, files):
    # Pin independently from these frozen fixture literals, never the
    # replacement manifest or bytes presented by the caller.
    originals = tuple((name, ("\n".join(lines) + "\n").encode("utf-8"))
                      for name, lines in files.items())
    receipts = tuple(SourceReceipt(slot, name, len(raw), sha256(raw).hexdigest())
                     for slot, (name, raw) in enumerate(originals, 1))
    return _Profile(fixture, question, manifest_identity(receipts),
                    tuple((receipt, raw)
                          for receipt, (_, raw) in zip(receipts, originals, strict=True)))


_ENGLISH = _sealed_profile(FIXTURE, QUESTION, FILES)
_BILINGUAL = _sealed_profile(BILINGUAL_FIXTURE, BILINGUAL_QUESTION, BILINGUAL_FILES)


class _Dispatch(NamedTuple):
    fixture: str
    question: str
    sources: tuple


def _complete_snapshot(profile, manifest, blobs, limits):
    try:
        pack = build_evidence_pack(manifest, blobs, expected_manifest_sha256=profile.manifest_sha256,
                                   per_source=limits[0], total=limits[1], enabled=True)
        sources = pack.complete_sources()
    except (SourcePackError, UnicodeError):
        return None
    return sources if sources == profile.sources else None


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
    def __init__(self, *, bilingual=False):
        if type(bilingual) is not bool:
            raise ValueError("expected a known synthetic fixture")
        self._profile = _BILINGUAL if bilingual else _ENGLISH
        self._pending = None
        self._dispatched = None

    def install(self, manifest, blobs, *, per_source, total, enabled=False):
        # Every installation supersedes pending and dispatched requests.
        self._pending = self._dispatched = None
        if enabled is not True:
            return None
        limits = per_source, total
        complete = _complete_snapshot(self._profile, manifest, blobs, limits)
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
                or _complete_snapshot(self._profile, manifest, blobs, limits) != prior):
            return None
        request = _Dispatch(self._profile.fixture, self._profile.question, prior)
        self._dispatched = ticket, request, limits, prior
        return request

    def accept_response(self, request, manifest, blobs, raw_reply, *, per_source, total):
        if self._dispatched is None or request is not self._dispatched[1]:
            return accept_slots(None)
        _, _, prior_limits, prior = self._dispatched
        self._dispatched = None  # success, invalid reply and source drift are all terminal
        limits = per_source, total
        if (not _limits_equal(limits, prior_limits)
                or _complete_snapshot(self._profile, manifest, blobs, limits) != prior):
            return accept_slots(None)
        scoped = (accept_slots(raw_reply, bilingual=True) if self._profile is _BILINGUAL
                  else accept_slots(raw_reply))
        if scoped["status"] == "verified_fixture" and not _source_quotes_match(scoped, prior):
            return accept_slots(None)
        return scoped
