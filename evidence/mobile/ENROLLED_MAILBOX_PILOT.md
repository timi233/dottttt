# Enrolled phone text through the desktop outbound mailbox

This is an **explicit same-host source pilot**, not the shipped mobile entry.
Defaults are unchanged. In this pilot a first-party phone text request can
cross two separate, mutually authenticated TLS listeners while only the
existing desktop worker writes the application turn. Both endpoints are
literal IPv4 loopback. Running the reusable Windows desktop worker in an
isolated Linux fixture does not establish Windows, iOS, LAN, or remote UX.

## Local operator composition

1. Start the existing coordinator with `enrolled_only=True` and the separately
   authenticated desktop registry/role. Its fixed server TLS trust and client
   enrollment are independently chosen. This mode cannot open the stock phone
   route or activate a raw coordinator scope.
2. Pass the exact native `desktop_verifier_for_enrolled_pairing(confirmed=True)`
   result to the existing enrolled handset pairing listener assembly. Approve
   the native pairing comparison and confirm the activated handset on its same
   pinned leaf. Select one existing workspace conversation and explicitly
   grant its metadata scope. Pairing or metadata scope alone do not allow text.
3. Create `open_enrolled_mailbox_text_channel` with that exact owner, scope,
   desktop peer, and coordinator. It is mutually exclusive with the LOCAL
   provider mode and never falls back to it. Stage the desktop route and bind
   the real desktop runtime and independently native operation control to the
   same `StagedCoordinatorScope`. Then separately choose `allow_send` on the
   enrolled owner.
4. A handset SEND can prepare one exact operation (no app save yet). The
   existing pairing DB keeps only the route binding, operation ID, prompt
   digest and handoff phase, not prompt/reply text. Read the proposed exact text
   in `pending_review`; explicitly review both rights on the desktop and
   explicitly call relay `queue` once. A certificate is not operation consent.
   The existing desktop owner, provider and ready/publish exchange do the work
   with the same original operation ID; no tools, history or files are sent.

A phone `pending` status only establishes a coordinator offer (the desktop
might not have taken it). `complete` requires the existing verified original
publish and is never a fallback based on an application row alone. A metadata
read does not disclose reply text; only a matching named read can. A lost
SEND receipt is uncertain: recheck the same ID, do not repeat SEND. The
coordinator's bounded in-memory prompt/reply is not recoverable after its
process restarts, and a separate app row does not change that.

Withdraw the scope to stop admitting and releasing that operation; the
waiting review is discarded. The same-process native cutoff is also sampled
before the desktop model's one nonblocking write. Work or bytes that already
crossed their final boundary cannot be recalled; the desktop's original saved
user row may remain. There is no same-UID hostile filesystem, multi-host
revocation or data-transport claim. The relay sees plaintext; this isn't
end-to-end encryption.

## Isolated acceptance

In the repository's sealed loopback namespace with its existing synthetic TLS
fixture and `PYTHONPATH=$PWD:$PWD/evidence/mobile`, run
`/usr/bin/python3 -BS -m unittest -v test_mobile_enrolled_mailbox`. This uses a
fixed local HTTP fixture returning a synthetic reply, never a configured
model. It verifies separately pinned TLS legs, exact same-operation recovery
after the first SEND response is disconnected, no duplicate task or provider
input, rejection of a different operation, clear scoped revoke, and no
provider request after revoke at the observed pre-write boundary.

## Separate Linux desktop child pilot

A separate product source seam can use `open_split_enrolled_conversation_owner`
for an explicitly selected private, existing app path/thread instead of
opening an AssistantStore or Workbench in the coordinator. The app is attached
with SQLite `mode=ro` for current row identity only, never for authorization.
Both processes must independently use that same reviewed canonical workspace
metadata under trusted local configuration. This is not attestation of an
arbitrary installed executable or remotely supplied file selection.

Start the existing native GEN and OP controls with the exact stage and use the
existing sealed child BOOT/profile and PID/FD custody checks. Before child
adoption, `bind_inherited_operations` requires the owned child's actual exact
GEN/OP endpoints; the runtime still must independently activate GEN after
native consent. Only an exact OP installation receipt lets the coordinator
queue the chosen operation. No receipt means no enqueue and no local fallback.
`retire_inherited(confirmed=True)` first denies locally; only a matching
child DRAINED response can return true. It cannot undo earlier inference or
writes.

In the same isolated namespace the command
`/usr/bin/python3 -BS -m unittest -v test_mobile_enrolled_mailbox_split`
runs the real existing desktop Backend in a distinct Linux process,
including a case closing the child's real OP channel after installing but
before emitting its receipt. This local protected inherited-descriptor
mechanism requires Linux; it does not provide Windows or cross-host native
authority, a production launcher, or real mobile pairing.

## Retrospective history still has no relay wire route

The native selected-conversation owner can now preview eligible recent
ordinary text and, internally, represent a short-lived hash-bound local
intent separately from SEND. The preview-only UI is not permission to
publish. For the relay profile, the intent contains no transferable read token and
there is no history boot/read producer on either its enrolled handset
listener or the desktop coordinator. The relay and split-process profiles
cannot prepare a history disclosure; the separate direct profile below is
explicitly incompatible with those profiles. Attaching the existing relay retires the
history intent instead of borrowing it for SEND or embedding prior chat
in the current request.

The existing mailbox's two pinned TLS connections still terminate in the
coordinator. It can see current message plaintext; if it also serves the
phone's executable page, application-layer encryption alone would not
establish an independent trusted reader. Before enabling remote history a
separately trusted phone client, authenticated desktop endpoint, encrypted
and integrity-protected exact reviewed snapshot, fresh device/session/thread
binding, expiration, revocation checks at the final read boundary, and
UI clearing on loss of authority must be independently verified. None of
these requirements is waived by the present local preview.

With the same sealed Linux namespace and installed fixture tools, run
`/usr/bin/python3 -BS -m unittest -v test_enrolled_history_transport_block`.
The test pairs a client using the real pinned TLSv1.3 listener, checks an
exact native intent against actual ordinary stored turns, refuses all four
candidate history routes on both independently pinned TLS legs, attaches
the existing text relay, and exercises one independently confirmed current
message through the real desktop worker to a synthetic HTTP recorder.
Only current-operation text is observed in the relay and recorder; no
reviewed history or decoy from other conversations or memory is forwarded.
Scope revocation stops subsequent original-reply reads. This is proof of
withholding on the isolated candidate, not remote history delivery,
end-to-end encryption, a real phone/Safari test, or permission to deploy.

## Direct enrolled history (separate source-only pilot, not the mailbox)

The isolated Linux listener can opt in with `history_confirmed=True`. This
is a new **direct** path: bytes cross from the owner-held desktop TLS endpoint
to the independently pinned and enrolled handset, without a terminating
relay. The default listener does not mount it. The direct opt-in cannot be
combined with the relay or split-process profile, and does not confer SEND,
attachment, memory, general-history or model-context permission. Trust must
be configured locally; the phone's user-supplied origin is not proof of
identity.

After native verification of the handset and selection of one existing
conversation, the owner separately reviews the exact eligible ordinary
text and grants a short-lived read. The phone explicitly bootstraps the
history proof, then explicitly reads that fixed snapshot. No automatic
disclosure on pairing, metadata refresh or permission setup. The existing
limits (last six physical message rows, each eligible text at most 512
characters; at most 120 seconds) apply. New desktop turns cannot enter an
old snapshot. The owner can revoke just history without revoking the
metadata grant; a newly reviewed grant has a new proof/scope. Denials
produce no usable history response. Previous text that was already read or
copied cannot be remotely recalled.

The independent acceptance module
`test_enrolled_direct_history_acceptance` runs in the same sealed Linux
namespace. It launches a separate synthetic handset process using fixed
local code, its own copied fixture client leaf/key and CA, an independently
chosen exact server leaf pin and fresh TLSv1.3 connections. The process
keeps the pairing cookie and history proofs internally. The desktop
ordinary HTTP service creates and appends real tracked offline turns in
SQLite, reviews six rows from the selected conversation, and exercises
read, fixed-cut continuation, independent revoke, fresh grant, rejected
old proof, and full scope revoke. An inert configured model socket receives
no connection. No coordinator is launched. This verifies that exact source
path, not an installed phone client, tamper-resistant same-UID isolation,
real mobile TLS identity provisioning, Wi-Fi/private-network reachability,
iPhone Safari, remote relay encryption, or release readiness.
