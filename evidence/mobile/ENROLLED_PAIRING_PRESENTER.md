# Enrolled phone pairing presenter (explicit loopback opt-in)

The default enrolled listener remains POST-only. Native callers that already
explicitly enabled and confirmed the enrolled loopback listener can also
choose `presenter_confirmed=True` to opt in to the verified same-origin
pairing-only page. This branch neither creates a listener nor changes the
default installer, launcher, stock phone site, or authorization routes.

Only these four GETs may serve the pinned local bundle:

- `/mobile/enrolled/pair/`
- `/mobile/enrolled/pair/mobile_enrolled_pairing_presenter.mjs`
- `/mobile/enrolled/pair/mobile_enrolled_pairing_completion.mjs`
- `/mobile/enrolled/pair/mobile_first_party_pair.css`

The loader snapshots and hashes the exact reviewed assets before taking
socket ownership, and fills the one empty HTML origin marker from the
independently preflighted authority. No files, requests or browser data can
choose a URL or supply response bytes. GET checks Fetch Metadata and the
existing exact enrolled handset and both current epochs, then uses one
bounded nonblocking TLS write while the durable read fence is active. Static
responses are no-store and same-origin; the restrictive CSP denies embedding,
forms and external resources. No cookie, invite, session, or conversation
data is read into the response. There is no legacy or public route fallback.

Loading or pasting does not issue a pairing POST. After the desktop compares
and approves, the user explicitly confirms on the phone. A valid provisional
response triggers one matching confirmation, but does not display success.
A lost or uncertain response only offers deliberate confirmation of the same
attempt; it does not replay REDEEM or start a new invitation. Only the exact,
committed paired receipt displays “这次配对已确认”. There is no chat entry.

The kernel/TLS tests and intercepted Chromium presenter checks are separate.
A full direct-browser check needs working lawful loopback routing, trust for
the selected server CA, and the independently enrolled handset certificate.
No ignore-certificate-errors option, proxy cert substitution, network
exposure, native user credential, or real phone is required for these tests.
