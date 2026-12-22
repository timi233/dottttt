"""Private Linux evaluation supervisor; no CLI, model startup, or decisions about authorization.

The caller must separately own/approve the real local model process, full
frozen public input digest, all 18 request digests, deadline and private result
destination. This module never opens that destination, selects a model,
inspects answer keys, submits gold to a model, or changes ordinary responses.
"""
from base64 import b64encode
from dataclasses import asdict, dataclass
from hashlib import sha256
from threading import current_thread, main_thread

import openqa_runner as canonical
from openqa_slot_batch import plans
from openqa_physical_evidence import inspect_reply
from native_attachment_review import OwnedEvaluation, isolated
from evidence.desktop.pinned_local_attachment_wire import PinnedSession, PinnedCase, Receipt, StructuredReceipt
import unix_launcher


def _need(valid):
    if not valid:
        raise ValueError("冻结输入、本机所有者或回执不匹配。")


@dataclass(frozen=True, repr=False)
class FrozenCase:
    identifier: str
    question: str
    manifest: tuple
    originals: tuple
    manifest_pin: str
    request_pin: str


def prepare(public_bytes, *, expected_inputs_sha256):
    """Read only exact pre-frozen public cases; no model, filesystem or answer key."""
    _need(type(public_bytes) is bytes and 0<len(public_bytes)<=4_194_304 and
          sha256(public_bytes).hexdigest()==expected_inputs_sha256)
    deck=[]
    for key,(question,receipts,blobs),manifest_pin,item in plans(canonical.decode(public_bytes.decode("utf-8"))):
        _need(question==question.strip() and question.isprintable() and
              all(x.name.lower().endswith(".txt") for x in receipts))
        deck.append(FrozenCase(key,question,tuple((r.name,r.sha256) for r in receipts),
                               tuple(b.payload for b in blobs),manifest_pin,item["request_sha256"]))
    _need(len(deck)==18)
    return tuple(deck)


def _locations(r,docs,text):
    verified=inspect_reply(r.question.encode("utf-8"),docs,text,sealed_manifest=r.slots,
                           question_sha256=sha256(r.question.encode("utf-8")).hexdigest(),distinguish_missing=True)
    if verified.kind=="no_citations_proposed":
        return None  # checked inputs + exact missing, not evidence of absence
    if verified.kind!="source_lines_only":
        return ()
    return tuple((s.slot,s.line) for s in verified.lines)


def _launch(case, exchange, parent_netns_fd):
    # Test the actual entry even with a synthetic peer. Only run_authorized_batch()
    # accepts a live pinned model session, not a URL or callable from an end user.
    with OwnedEvaluation._from_heldout(case.question,case.manifest,case.originals,exchange,_locations,
                                      parent_netns_fd=parent_netns_fd) as owner:
        status=unix_launcher.main(["--db",str(owner.database),"--port","0"],attachment_review=owner)
        obs=owner.take_observation()
        return obs if status==0 else None


def run_authorized_batch(public_bytes, *, expected_inputs_sha256, request_pins, session, parent_netns_fd):
    """One already separately approved 18×3 run. Sequential normal Tk windows.

    At each native window: load frozen draft, send, open the exact batch
    history, then read and approve the local-model consent panel once. An
    uncompleted/cancelled window stops the batch with all remaining rows in
    the denominator. There is no application automatic consent or retry.
    Returns private raw candidates and actual card observations separately.
    """
    _need(type(session) is PinnedSession and current_thread() is main_thread()
          and type(parent_netns_fd) is int and isolated(parent_netns_fd))
    deck=prepare(public_bytes,expected_inputs_sha256=expected_inputs_sha256)
    _need(type(request_pins) is tuple and tuple(c.request_pin for c in deck)==request_pins and
          session.matches_plan(request_pins))
    try:
        return _collect(deck,expected_inputs_sha256,lambda row:_one(session,row,parent_netns_fd))
    finally:
        session.close()  # revoke abandoned pins; caller owns child termination


def _one(session,row,parent_netns_fd, *, structured_wire_pin=None):
    peer=session.for_case(row.question,row.manifest,row.request_pin)
    _need(type(peer) is PinnedCase and session.owns_case(peer))
    try:
        obs=_launch(row,peer.exchange,parent_netns_fd)
        if obs is None:return None
        wire=peer.receipt
        reg=obs.registration
        if structured_wire_pin is None:
            _need(type(wire) is Receipt and wire.v2_request_sha256 == row.request_pin)
        else:
            _need(type(wire) is StructuredReceipt and wire.structured_request_sha256 == row.request_pin
                  and wire.request_sha256 == structured_wire_pin)
        _need(wire and type(peer.raw_request) is bytes and wire.request_sha256==sha256(peer.raw_request).hexdigest() and
              peer.raw_content==obs.raw and reg.question==row.question and reg.slots==row.manifest and
              wire.slots==tuple((i,*s) for i,s in enumerate(row.manifest,1)) and
              wire.candidate_sha256==sha256(obs.raw).hexdigest() and
              wire.candidate_bytes==len(obs.raw) and type(peer.raw_envelope) is bytes and
              wire.envelope_sha256==sha256(peer.raw_envelope).hexdigest() and wire.envelope_bytes==len(peer.raw_envelope))
        display={"kind":obs.display_kind,"card":obs.card,
                 "locations":obs.projected,"verified_semantic_answer":False}
        record={"registration":asdict(reg),"manifest_sha256":row.manifest_pin,"transport":asdict(wire),
                "private_http_request":peer.raw_request,"private_http_envelope":peer.raw_envelope}
        return obs.raw.decode("utf-8","strict"),display,record
    finally:
        peer.raw_request=peer.raw_envelope=peer.raw_content=None


def _collect(deck,pin,one):
    raw=[]; displays=[]; source_receipts=[]; journal=[]; stop=False
    for row in deck:
        ident={"id":row.identifier,"request_sha256":row.request_pin}
        status="not_attempted_after_stop"; candidate=display=record=None
        if not stop:
            try:
                outcome=one(row)
                if outcome is None:
                    status,stop="window_incomplete_or_withdrawn",True
                else:
                    candidate,display,record=outcome
                    # Use captured wire bytes, never a reconstruction from
                    # the public plan or from a parsed model JSON object.
                    journal.append({"id":row.identifier,
                                    "request_b64":b64encode(record["private_http_request"]).decode("ascii"),
                                    "envelope_b64":b64encode(record["private_http_envelope"]).decode("ascii"),
                                    "user_visible_reply":display["card"]})
                    status="observed"
            except (ValueError,OSError,RuntimeError):
                # Timeout between windows, source drift, denied handoff, etc.
                # Never replace an earlier genuine observation or retry this row.
                status,stop="gate_unavailable_or_unverified",True
        raw.append({**ident,"reply":candidate})
        displays.append({**ident,"shown":display})
        source_receipts.append({**ident,"status":status,"evidence":record})
    return {"scope":"private native v2 evaluation, not a release score","inputs_sha256":pin,
            "raw_replies":{"cases":raw},"visible_outcomes":displays,"private_receipts":source_receipts,
            "wire_and_visible_journal":{"cases":journal}}
