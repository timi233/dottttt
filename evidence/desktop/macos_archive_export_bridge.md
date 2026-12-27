# macOS private chat export: unshipped capability bridge

No desktop control or release packaging imports these files. The public
candidate entry unconditionally refuses, even if build constants are filled.
No path-based archive import is implemented.

**Observed native NO-GO:** hosted macOS source job 159137280260 used the
actual signed synthetic helper with only the expected CDHash changed. The
other-build test reached a normal success return and failed its independent
assertion. It was not a skip, timeout or malformed-hash test. The original
Foundation launchRequirement alone must not be treated as proven enforcement.
The following added Security checks are candidate defense in depth. They are
not evidence of a secure production launch, and all future QA handoff inputs
must remain disposable synthetic fixtures.

At integration the owner must keep the current native workspace lease and the
independently reviewed direct `archives` directory lease live until return. The
operator reviews the new leaf and the exact selected conversation/snapshot;
folder membership alone is **not** authority to export a different chat. The
bridge takes only immutable canonical history bytes, never a database handle.
The live workspace lease supplies the original, fixed absolute anchor label
(never a current directory name rediscovered after launch). Parent checks
directory metadata before launch, before releasing the two rights, before
sending chat bytes and after a success receipt. The helper receives that
label as its bounded PAANCHR1 preflight, independently captures an APFS
custody scope, compares F_GETPATH with the exact expected label, and sends
an acknowledgement before any chat data is sent. It retains that same
scope through packet handling, the no-replace publication and readback; it
does not re-anchor to a moved workspace. Both parties fail closed if their
checks detect a changed workspace; after possibly publishing, changed
identity/location is unconfirmed, never success. A directory path check
is not an atomic lock against hostile same-UID moves between kernel calls,
including a move immediately around clonefile followed by restoration.
There is one attempt; an uncertain receipt never triggers retry or replacement.

## Trust and build boundary

* Link the reviewed Swift launch shim into the future signed/hardened host, not a
  user-selected dylib. Compile the capability writer ahead of time; no runtime
  compiler, shell, PATH lookup, HTTP or downloaded helper.
* The trusted build, independently of an installed or replaceable helper file,
  would seal the per-architecture code-directory hash from the reviewed signed
  Mach-O. The release process must review entitlements, dependency load commands
  (system libraries only), signing, supported architecture and installer
  provenance. Never calculate the *expected* identity from a file the current
  request selects or from the executable immediately prior to launch.
* Before launch the candidate builds a Security.framework CDHash requirement,
  calls SecStaticCodeCheckValidity with strict validation and independently
  compares the reported static code-directory hash. An unsupported API,
  invalid signature or mismatch refuses before process startup. The expected
  hash always comes from the independent trusted fixture/build.
* Keep macOS 14.4+ Foundation's [launch requirement](https://developer.apple.com/documentation/foundation/process/launchrequirement)
  with [CodeDirectoryHash](https://developer.apple.com/documentation/lightweightcoderequirements/codedirectoryhash)
  as an additional requested constraint, **not** an established atomic
  guarantee on the tested host. The child receives only a private empty
  socket, never user paths, content or directory FDs at startup.
* After M and again after A, independently resolve the running guest with
  SecCodeCopyGuestWithAttributes and check it with the same exact
  SecRequirement via SecCodeCheckValidity. A non-live guest, failed check or
  unavailable attestation ABI refuses. The M check precedes SCM_RIGHTS and
  the anchor label; the A check precedes the canonical body. Static code
  lookup or a hello byte is never substituted for the dynamic check.
* These checks do not prove atomic pre-execution enforcement, exclusive
  ownership of the socket by an attested peer, or immunity to an executed
  wrong helper's earlier delegation of that endpoint. PID liveness checks
  surrounding dynamic validation are not a kernel-held audit-token/identity
  lease. A signed/hardened, reviewed isolated launcher with a real pre-exec
  identity guarantee and lifetime/peer custody is still required; a static
  hash check or successful synthetic handoff cannot establish that guarantee.
* `_export_from_layout` is an internal staging-test seam. Only synthetic
  dedicated runners supply their own prebuilt ad-hoc pin and launch shim.
  Those identities are **not** release credentials or signing evidence.
* Closing a failed transport never removes a target. Timeout can overlap a kernel
  operation; it means unconfirmed, not cancelled. The current finish ABI
  may return 13 before the child actually exits. Product integration needs an
  isolated coordinator that keeps the directory authority lease until verified
  exit, rather than pretending timeout establishes exit. The existing APFS writer's
  bounded post-clone readback of its own output is not an ordinary archive reader.
  Its named-open/hostile same-UID replacement limitation still applies and still
  blocks ordinary release. This bridge does not solve file picker/restore.

Linux socket/SCM tests cover refusal placement and handoff, including both
independent attestation denials, missing ABI, and unchanged-code analogs. They
do not verify Foundation, Security.framework, code signing, APFS, ACLs, a signed
app, an audit-token/peer identity boundary, or a user's Mac. Native positive and wrong-identity
tests must both execute in the ordinary disposable hosted gate before
considering even this candidate validated on macOS. No user testing is implied.

## Direct C helper load-table QA is not signing

Before the existing hosted native held-reader/capability-writer fixture executes the exact compiled C helper, a separate bounded read-only audit verifies its thin native Mach-O header and declared direct loader/dependency commands. The only accepted dynamic linker is `/usr/lib/dyld`, with exactly one `/usr/lib/libSystem.B.dylib` load. Relative/local/alternate library names, weak/lazy/upward/re-export commands, runpaths, embedded dyld environment settings, unsupported or malformed load commands, non-macOS architecture/target and flat namespace linkage fail closed. The audit reads only the header/load table of the independently created private fixture and reports the table digest. The compiler output and existing ad-hoc verifier are still separate gates. An unsupported new SDK command remains a failed inspection until independently reviewed; it is not automatically allowed.

This candidate check does not validate a signature or entitlements, transitive OS dependency identity, the Swift shim's distinct linked libraries, runtime `dlopen`, inherited environment or peer/pre-exec custody, and it is not applied to arbitrary selected files or the shipped `.app`. It cannot make the current archive reader/writer production-ready.

## Installed packaging exclusion is a separate QA guard

The exact 489ad06 hosted source run (159544800584) passed the signed
synthetic metadata/timeout/early-close controls; the frozen run (159544800055)
reported native arm64 Aqua, three offline lifetimes and experimental-member
absence. Neither job installed or authorized an archive helper. The frozen
archive-name check now also requires package-local link closure: every real
member is inventoried without opening file contents or following symlinks;
relative alias chains must resolve entirely within that inventory, and every
regular hardlink name must be accounted for inside the installed bundle.
This admits the [documented PyInstaller 6.16.0 Resources/Frameworks cross-links](https://pyinstaller.org/en/v6.16.0/usage.html)
and standard internal framework links, but rejects outside, dangling,
nonterminating, or nonregular targets even when an alias has a neutral name.
The portable temporary-bundle controls are not a native installed acceptance
until routine Mac QA runs this revised guard. The staged source allowlist,
CArchive/PYZ name checks and independent native code-signing/peer/custody
requirements remain. A metadata/name snapshot cannot identify all arbitrary
renamed byte copies, prove a release signature, or prevent hostile mutation
after the snapshot. These tests do not activate or package the writer.
