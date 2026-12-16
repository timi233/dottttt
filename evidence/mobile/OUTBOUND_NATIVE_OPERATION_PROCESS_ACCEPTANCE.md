# Native Linux operation authorization across two inherited channels

Run `run_native_operation_process_acceptance.py` with the isolated Chromium,
OpenSSL, system Python, and private real Tk/X11 setup from
`OUTBOUND_NATIVE_STAGE_PROCESS_ACCEPTANCE.md`, using synthetic records only.
This requires the product’s new local AUTH transport, per-operation permit and
inherited coordinator review modules. No download, normal application default,
OS trust, external network or user data should change.

The genuine phone browser pairs, the genuine desktop Tk widgets approve the
scope, and the stock composer generates an operation ID. The actual supervisor
and desktop Backend have **distinct PIDs**. The evidence driver's trusted local
`Popen(..., close_fds=True, pass_fds=...)` passes the product's GEN and AUTH
endpoints unmodified to the intended child and closes its copies. No injected
UUID, rewritten network content, fabricated native permit, callback allowlist,
or altered product worker. The actual local operation reviewer uses a private
synthetic terminal decision; the model substitute is a bounded loopback HTTP
stub. These facts do not imply a packaged supervisor launcher or a physical
handset.

The fresh private pairing database uses the same idle WAL anchor as the native
operator entry. Normal paired browser session renewal must not make a zero-wait
read mistake temporary SQLite writer contention for revocation; revoke and
service shutdown still drain before the anchor closes.

Seven independent local lifetimes:

1. **Exact successful operation.** The stock composer and reply check both
   report pending until the native local operator sees the exact text and
   chooses `APPROVE`. SQLite and the model are untouched before AUTH. A valid
   paired browser's edited text/another UUID are denied. The original exact
   request is processed once, stays on the pre-existing desktop conversation,
   and the stock phone reads and acknowledges the original reply. Exact send
   retry while pending and after ACK yields only the existing status.
2. **Decline.** Blank decision denies the real stock draft; replay remains
   denied, with no store change or model call.
3. **Child EOF.** Kill only the owned test desktop process before operation
   approval. An exact human review cannot queue it; browser scope expires and
   no new SQLite rows or model calls result.
4. **No ACK / timeout.** Suspend the dedicated child before requesting AUTH.
   The operating system holds the receiver without a mocked packet. The real
   supervisor cannot get an ACK, and resuming the child cannot independently
   recover the retired scope, enqueue, or write the request. This is a no-ACK
   observer timeout, **not** an isolated lost-ACK-after-install experiment.
5. **In-flight revoke with exact DRAINED.** Park the only synthetic response
   after desktop call. Require the actual inherited reviewer to confirm a
   matching remote DRAINED before recording a complete four-table SQLite
   snapshot. Only then release the model response and wait for the desktop
   worker to leave. The full snapshot does not change, the already-written
   user/attempt rows stay intact, and the browser cannot receive a reply.
6. **Child installed, ACK genuinely withheld.** A dedicated child-only test
   send observer sees the actual installed live `DesktopOperationPermit` at
   its first `INSTALL` response, verifies that this valid permit matches only
   the exact composed text/operation, and withholds that one frame at the
   pre-kernel send boundary. No successful write or grant is faked. The child
   observes real parent-side timeout EOF and its product cancels the installed
   permit. The genuine supervisor never admits the browser turn; observer
   counters are one AUTH offer, one INSTALL send attempt, zero INSTALL frames
   sent, zero mailbox admission calls. The repeated operator/phone request is
   refused and zero SQLite/model/reply changes are observed. This test is not
   packet loss after the kernel has successfully accepted a send.
7. **Installed and sent, but not consumed by the supervisor.** Let the desktop
   send its actual, exact `INSTALL` packet. The real supervisor socket receives
   the matching bytes and a fault observer discards that one frame before the
   supervisor state machine sees it. Await the genuine local ACK timeout with
   no other frames suppressed. The child retires the permit on timeout/EOF;
   the intact phone draft is neither queued nor retried, and the model,
   original SQLite conversation and phone reply remain unchanged. This tests
   a discarded receipt after a successful local kernel send and receive,
   not spontaneous packet loss in a reliable socket or on the physical network.

Negatives in (1) exercise the actual browser/API. The independent desktop
permit, inherited channel and coordinator suites verify other invalid capsule,
digest, ACK, deadline and role combinations. This is a Linux co-hosted
separate-process pilot, not proof of real phone enrolment, LAN/WAN deployment,
Windows/macOS IPC, production model usefulness, nor release clearance.
