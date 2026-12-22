"""Opt-in b8250 grammar profile only. No startup, downloads, defaults or authorization.

A future owner-authorized run needs a NEW independent freeze (deck bytes,
18 logical pins and 18 wire pins); matching hashes alone are not permission.
Existing v2/v4 decks are intentionally rejected and never modified here.
"""
from hashlib import sha256
from threading import current_thread, main_thread

import openqa_runner as codec
from openqa_slot_batch import plans
from openqa_slot_gbnf_profile import VERSION, preview
from native_attachment_review import isolated
from evidence.desktop import heldout_native_supervisor as host
from evidence.desktop.pinned_local_attachment_wire import PinnedSession


def prepare(public_bytes, *, expected_inputs_sha256):
    host._need(type(public_bytes) is bytes and 0 < len(public_bytes) <= 4_194_304
               and sha256(public_bytes).hexdigest() == expected_inputs_sha256)
    obj = codec.decode(public_bytes.decode())
    codec.fields(obj, "profile", "cases")
    host._need(obj["profile"] == VERSION)
    entries=[]
    for key,(q,receipts,blobs),mpin,_ in plans({"cases":obj["cases"]}):
        host._need(q == q.strip() and q.isprintable())
        draft=preview(q,receipts,blobs,expected_manifest_sha256=mpin)
        entries.append((host.FrozenCase(key,q,tuple((r.name,r.sha256) for r in receipts),
                       tuple(b.payload for b in blobs),mpin,draft.logical_sha256),draft.wire_sha256))
    host._need(len(entries) == 18 and len({r.request_pin for r,_ in entries}) == 18
               and len({w for _,w in entries}) == 18)
    return tuple(entries)


def run_authorized_batch(public_bytes, *, expected_inputs_sha256, request_pins, wire_pins, session, parent_netns_fd):
    """Existing native per-case consent + exact one-shot exchange + original observed card and bytes."""
    host._need(type(session) is PinnedSession and current_thread() is main_thread()
               and type(parent_netns_fd) is int and isolated(parent_netns_fd))
    try:
        entries=prepare(public_bytes,expected_inputs_sha256=expected_inputs_sha256)
        host._need(tuple(r.request_pin for r,_ in entries)==request_pins and tuple(w for _,w in entries)==wire_pins
                   and session.matches_structured_plan(request_pins,wire_pins))
        by_pin={r.request_pin:w for r,w in entries}
        report=host._collect(tuple(r for r,_ in entries),expected_inputs_sha256,
                             lambda r:host._one(session,r,parent_netns_fd,structured_wire_pin=by_pin[r.request_pin]))
        report["scope"]="private native "+VERSION+" evaluation, not a release score"
        return report
    finally:
        session.close()
