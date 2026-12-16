# Native Windows same-host authority: implementation gate

Status: source audit of `6eb2895823e60629de47be2611acf20fa865af9e` and
isolated byte-stream evidence only. There is no Windows control backend or
production enablement in this change. No user computer, Windows kernel, real
credentials, LAN, Windows installer change or deployment was exercised here.

## What is already usable, and what is not

- Windows already has the existing native desktop runtime, actual selected
  workspace, and separately reviewed in-process operation controls
  (`windows_launcher.Backend`, `mobile_windows_outbound_view`,
  `NativeDesktopOperationControl`). Its portable permission logic does not
  construct a cross-process grant or enroll a peer. The tested HTTPS transport
  remains literal IPv4 loopback.
- The split product path reuses Linux-only inherited `SOCK_SEQPACKET`,
  `SO_PEERCRED`, sealed memfd, `/proc/<pid>/fd`, and pidfd custody. These
  bind a particular child instead of accepting credentials or a PID from its
  messages. No Windows implementation provides that same guarantee in this
  tree. Do not pretend a Windows Popen object is a Linux pidfd.
- The existing `mobile_windows_private_acl` and preflight code may check
  owner-private NTFS and identity/file properties. That is useful to a future
  protected install/profile; it does not prove which process owns the child
  endpoints, which image started, or a human operation decision.
- Python's Windows startup implementation has an explicit process inheritance
  allow-list surface and retains a process handle. That is a candidate
  mechanism, not enough evidence to accept remote authority. A visible named
  pipe, process ID, guessed path, same SID, fixed localhost address, file ACL,
  mTLS leaf or caller JSON is not a substitute for the two private channels
  and independent native approval.

## Platform-neutral contract, after native custody is proved

Two single-launch roles require distinct, privately owned **full-duplex
logical lanes**. A Windows byte-stream realization could use two anonymous
unidirectional pipes for each role. Close every duplicate child end on the
parent side immediately after ownership transfer and every inherited original
on the child side after validated adoption. Only a fixed, independently
approved executable/profile may adopt; the launch arguments locate inherited
handles but do not confer authority. Never enable this through a browser,
stdout string, arbitrary program name, a pipe name, or a shared SQLite row.
The app DB is only a read-only metadata check for the coordinator. The real
child remains the sole app writer.

| Role | Existing logical records | Required receipts |
| --- | --- | --- |
| GEN | Existing `DDG1`: generation + bounded same-host monotonic expiry + independently derived exact existing six-label/origin commitment | `DDA1` must echo the exact fresh generation, bounded deadline and commitment. Native desktop comparison/selection precedes send. No text or general authority. |
| OP | Existing `OPA1`: equal scope commitment + generation + exact operation UUID + current-text digest + bounded expiry and both reviewed rights | `OPI1` must match the fingerprint of the single already reviewed projection and remain live before enqueue. `OPR1` retires only that operation; `OPD1` means matching child drain, not just loss of contact. No text, keys, profile or model access in these records. |

Read exact bounded records within the **original** local deadline; a byte
stream may fragment or coalesce ordinary writes, unlike SEQPACKET. The
platform adapter must reject incomplete, malformed, wrong-role/generation,
wrong-fingerprint, unsolicited or repeated records, close on ambiguous
transmission, never retry authority, and not wait for I/O holding a
store/permission lock. Require confirmed matching app/transport and exact
original operation independently of these checkpoints. For a stream's
terminal receipt, require exact DRAINED plus the expected terminal closure
(no extra data) within that same budget; bare EOF/child death/timeout is not
DRAINED. Never infer any remote receipt merely from opening a handle.

On withdrawal, stop admitting and releasing locally first. Use the existing
short native drain semantics; when delivery/withdrawal cannot be confirmed,
report it as unknown. Do not recall already executed model calls or bytes
submitted to the kernel. Do not migrate this control channel across hosts:
its anonymous custody and monotonic clock are intentionally same-kernel.

## Minimal Windows enablement gate

1. In a fixed native Windows launcher, prove the independently reviewed
   executable, immutable workspace/profile identities, and exact direct-child
   process ownership using the process object returned by the actual launch.
   Treat runtime command line, environment and diagnostics as non-authorizing.
   Tie both inherited-role pairs to the same process. Check foreign/sibling
   processes, different role, guessed/stale locator and unintended handle
   inheritance negatively. Keep the trusted-producer policy explicit; NTFS
   owner-only ACLs do not claim protection against hostile same-user code or
   administrative handle duplication.
2. Verify the private Windows HANDLE transport at ordinary user privileges
   on real Windows with bounded and cancellable I/O. A POSIX select loop cannot
   be copied as evidence of Windows byte-stream cancellation. Keep the exact
   native process HANDLE for wait/cleanup - never re-open or kill a PID
   asserted in a frame. A child exit and an operation drain are distinct
   observations.
3. Only after those proofs should the existing runtime be allowed to adopt a
   real Windows transport beside the Linux one. Keep the regular Windows
   installer/entry default disabled in the meantime. Test a fresh isolated
   native Windows launch with real independent handles and real receiver,
   then address target phone/trust and any cross-host private path separately.

## Independent mechanical evidence (POSIX only)

`PYTHONPATH=$PWD /usr/bin/python3 -BS evidence/mobile/run_native_control_byte_stream.py -v`
runs the exact current GEN and OP record shapes over four actual anonymous
POSIX byte streams to a direct fixed synthetic subprocess. Both sides start
from fixed synthetic scope and operation values. Writes fragment byte by byte;
the original extra parent child-end copies are closed. Correct exact ACK and
terminal DRAINED, wrong generation, wrong/short/lost installation ACK, and
EOF/extra data after retirement have separate assertions. Tests validate
bounded framing/order only; no phone, process identity assertion, launch
permit, Windows mechanism, native app, network or model is used.
