# Enrolled phone pairing presenter (explicit loopback opt-in)

The default enrolled listener remains POST-only. Native callers that already
explicitly enabled and confirmed the enrolled loopback listener can also
choose `presenter_confirmed=True` to opt in to the verified same-origin
pairing-only page. This branch neither creates a listener nor changes the
default installer, launcher, stock phone site, or authorization routes.

Only these five GETs may serve the pinned local bundle:

- `/mobile/enrolled/pair/`
- `/mobile/enrolled/pair/mobile_enrolled_pairing_presenter.mjs`
- `/mobile/enrolled/pair/mobile_enrolled_pairing_completion.mjs`
- `/mobile/enrolled/pair/mobile_enrolled_conversation_readiness.mjs`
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
After a lost response, the user can explicitly confirm that same attempt.
If the desktop has checked the old pairing and issued another invitation,
“使用新邀请” instead discards the old attempt **on this page only**. It does
not revoke the desktop pairing, clear cookies, replay REDEEM or submit the
new invitation. A fresh claim still requires a separate tap and may be
refused by the desktop. Only the exact committed paired receipt displays
“这次配对已确认”. There is no chat entry.

An independently opted-in native caller can also set
`readiness_confirmed=True` **with** `presenter_confirmed=True`. Only the
trusted asset loader flips the exact blank/off page marker. This adds a
button after the precise paired receipt, never a history or SEND page.
A genuine explicit click calls the existing enrolled, scoped metadata-only
bootstrap. The view displays only whether that particular check succeeded:
no conversation ID, title, text, attachment or memory. A paired cookie by
itself gives no valid scope receipt. The view uses the earlier of both local
clocks' limits, clears when the tab backgrounds, is closed or loses a request,
and never polls, sends, stores or auto-restores the receipt. A subsequent
desktop withdrawal may invalidate a completed historical check sooner; a
new check then fails. This is not live authority or actual history delivery.
The default paired-only presenter does not offer the button. POST-only
listener and direct R69 reader behavior are unchanged.

The fixture `bash evidence/mobile/run_webkit_relay_draft.sh enrolled-readiness`
adds actual WebKitGTK DOM actions, exact synthetic enrolled mTLS and private
SQLite end-to-end. Its resolver map, certificates and ephemeral browser are
restricted to the disposable Linux network/mount/X11 namespaces. It does not
validate a physical iPhone, installed client, remote relay or real history.

The kernel/TLS tests and intercepted Chromium presenter checks are separate.
A full direct-browser check needs working lawful loopback routing, trust for
the selected server CA, and the independently enrolled handset certificate.
No ignore-certificate-errors option, proxy cert substitution, network
exposure, native user credential, or real phone is required for these tests.

With that separately approved presenter mounted, the native **手机与设备**
invitation shows its exact HTTPS pairing address separately from the code.
The separate optional **复制地址** copies only this URL; nothing opens, copies, grants a scope, or
sends the code automatically. A POST-only listener shows no browser address.
The link and code disappear together when the invitation expires, is claimed,
or can no longer be verified. The URL alone is not an enrollment credential
and does not establish phone reachability outside the approved environment.
