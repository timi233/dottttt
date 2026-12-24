# macOS private chat export: unshipped capability bridge

No desktop control or release packaging imports these files. The public candidate
entry refuses on every current build: there is neither a signed host/pin nor an
ordinary user approval route. No path-based archive import is implemented.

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
* On macOS 14.4+, Foundation's [launch requirement](https://developer.apple.com/documentation/foundation/process/launchrequirement)
  with [CodeDirectoryHash](https://developer.apple.com/documentation/lightweightcoderequirements/codedirectoryhash)
  constrains the actual launched image. An earlier file check is not substituted.
  The child gets a private empty socket, no user paths, data or directory FDs at
  startup. The signed writer sends M; only then can it receive the exact two
  rights via SCM_RIGHTS and PAANCHR1 label. It sends A only after the
  fixed-location scope is held. Only after A and a repeated parent identity
  check can it receive the PAARCHW1 canonical conversation frame.
* `_export_from_layout` is an internal staging-test seam. Only synthetic
  dedicated runners supply their own prebuilt ad-hoc pin and launch shim.
  Those identities are **not** release credentials or signing evidence.
* Closing a failed transport never removes a target. Timeout can overlap a kernel
  operation; it means unconfirmed, not cancelled. The existing APFS writer's
  bounded post-clone readback of its own output is not an ordinary archive reader.
  Its named-open/hostile same-UID replacement limitation still applies and still
  blocks ordinary release. This bridge does not solve file picker/restore.

Linux socket/SCM tests cover fail-closed handoff, not Foundation, code signing,
APFS, ACLs, a signed app, or a user's Mac. Native positive and wrong-identity
tests must both execute in the ordinary disposable hosted gate before
considering even this candidate validated on macOS. No user testing is implied.
