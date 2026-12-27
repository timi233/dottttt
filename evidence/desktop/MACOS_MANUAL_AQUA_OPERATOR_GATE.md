# Independent manual Aqua acceptance handoff (not executable yet)

**NO-GO.** This is a reproducible acceptance protocol for an independently
approved synthetic QA operator on a disposable Apple silicon Mac GUI, not a
request to the product owner to test. The manual panel observer is **not
implemented or approved to run**. No ordinary product archive entry, file
acquisition, installation, signing, permission change or release follows
from this document.

## Observed boundary and source under review

The exact [R85 macOS hosted job](https://github.com/timi233/dottttt/actions/runs/52139999457/job/161226474211)
for `88735d104843e840e007825199e100cd95024b11` passed installed visible
Aqua replay (step 7) and the already-held reader/reviewed writer source
controls (step 8, 4/4). The separate real directory-picker step 9 returned
`NO-GO: Aqua modal witness unavailable (rc=22, posted=0)` before posting a
key in its first cancellation case. Thus no actual Cancel or selected URL,
chooser-to-FD receipt, or user approval was observed. Apple
[documents the separate system process drawing Open panels since macOS 10.15](https://developer.apple.com/documentation/appkit/nsopenpanel);
this makes local event routing an unsafe assumption, not a proven cause of
the specific timeout. Do not rerun the unchanged input experiment as new
progress or weaken the existing required CI.

Reviewed current source is commit `ac11902a21dc53f501a9393f0900a8e6d3dc5684`,
tree `a591c11219b62198136ee4fad99435435d816325`. These are observed Git blob
identities, not new authorization pins:

| Source | Git blob |
| --- | --- |
| [Aqua panel](macos_archive_aqua_panel.m) | `02e45f5264006f864d3205aa315aefa1b551c660` |
| [hosted driver](macos_archive_aqua_directory_acceptance.py) | `9921d1f470101446819ad7d1ee3effe723328cde` |
| [scope witness](macos_archive_picker_witness.c) | `fea282cafa83fc943951e79feed7c47e6889c72d` |
| [picker scope](macos_archive_picker_scope.h) | `bd6a6f4dca669a692e7639bdc335149273e3508f` |
| [label policy](macos_archive_picker_label.h) | `0007fce26d1bc8dbf4bcc80b3df4859879f304c1` |
| [native custody](macos_archive_custody.h) | `a90e9b2402bd67a240169c357028283261f3b1fa` |
| [workspace Pin](../../ordinary_native_text_owner.py) | `776bdaa2ed17c868279889244003d61495d48526` |
| [native review UI](macos_archive_native_review_candidate.py) | `fb9f6322f4187b6213a82667e989bd176c7568c3` |
| [owner consent](macos_archive_export_consent_candidate.py) | `7cfc6725b4f451d98b7b454ae5d38b1d8b384d9d` |
| [held reader C](macos_archive_held_reader.c) | `3518091b088d2ab89828da559a7ab1ed17bd76da` |
| [held reader decoder](macos_archive_held_reader.py) | `c0ab2342d3d40f5087f5d2b362b5dda1e510c9b7` |

The present Aqua helper requires the disposable hosted runner and its
app-local event sequence/posted count; it cannot accept a manually
operated panel as a genuine receipt. No manual command currently exists.
Never forge hosted environment variables, alter the return URL, force an
OK/cancel return, invoke a default button, use global/AX/TCC input, or
reinterpret a canceled/queued job as evidence.

## Admission for the eventual independently reviewed manual observer

All the following must hold before the test starts:

- Independent approval and provenance of an isolated disposable Apple
  silicon macOS GUI, a non-root signed-in synthetic QA account, an actual
  operator/observer (not a user's machine/profile), already available SDK,
  and an exact reviewed clean checkout. Record commit/tree and local
  `uname -s`, `uname -m`, `sw_vers` classification; a changed source or
  unavailable SDK/GUI is blocked, not permission to install or re-pin.
- Create fresh private scratch **only** on a proven local APFS volume, with
  private owner mode 0700 and no ACL. Reuse the hosted driver's local-device
  and APFS checks; C verifies the actual volume, owner, ACL, identity and
  non-materializing/non-triggering policy again. Never modify personal
  folder permissions or use personal archives. No network or model.
- Review a separate unshipped manual `NSOpenPanel` observer before running:
  it opens the real native modal (or its documented completion callback)
  in a synthetic parent. The initial `directoryURL` is only the parent;
  one visible child, directories only, no aliases, multiple selection or
  create-directory action. No authority FD, DB, reader/writer helper,
  credentials or body are inherited by this process. **No event posting
  whatsoever.** A genuine operator selects or cancels; an independent
  observer records that the actual visible panel received that action.
  Admit the actual modal response only (one local directory URL, bounded
  absolute file-system representation, no fallback to the parent).
  Require a separately bounded outer process, e.g. 60 seconds per manual
  panel, ending as NO-GO on timeout; never manufacture its response.
  This proposed human deadline does not change the existing automated gate.
- The next independently reviewed implementation must supply that manual
  observer; the checklist alone does not establish it. No product import,
  bundle change, signed helper, distribution, user testing or CI resource
  change is part of this handoff.

## Exact directory test contract (the existing native scope is the authority)

Prepare new private synthetic `anchor/archives` and `outside/other-directory`
under scratch, with the hidden empty fixture DB `anchor/.assistant.sqlite`
and no prior archive. Independently create the real
`NativeWorkspacePin(db)` **before** the chooser. No `archive_anchor_lease`
or Pin lock is held while a human waits. Record initial filename set,
dev/inode/type/UID/mode/link count/size/mtime/ctime in memory; do not emit
paths, identities, contents or screen images.

Each case needs its own actual panel response and observed human gesture.
For the two chosen directories, only after the actual returned hint and
an independent expected-directory comparison, enter
`pin.archive_anchor_lease()` to get the original `fd, absolute`.
Invoke the existing locally prebuilt `macos_archive_picker_witness.c` child
with just that inherited directory FD, bounded hint and fixed leaf:

```text
argv = [scope_witness, decimal(fd), actual_panel_hint,
        "selected-chat.json", absolute + "/archives", "selected-chat.json"]
stdin = b"n"
close_fds = True; pass_fds = (fd,); timeout = 8 seconds
```

This is the exact already implemented scope protocol, not a standalone shell
command or a substitute for the missing manual panel observer. Require child
exit before leaving the lease; no human UI wait, additional file access, or
other child's authority under that lease.

| Actual operator action | Required distinct result |
| --- | --- |
| Cancel in the real panel | Actual cancellation, no selected URL, **zero scope child** |
| Choose sole `other-directory` in outside parent | Actual returned URL exactly that synthetic child; independent original anchor; scope rc 10, empty stdout/stderr, **no REVIEW** |
| Choose sole `archives` in anchor parent | Actual returned URL exactly that synthetic child; scope rc 11, stdout exactly `REVIEW\n`, empty stderr; **explicit refusal before CONFIRMED** |

`REVIEW` is emitted only after C obtains the fixed direct directory through
the independently held anchor, verifies exact F_GETPATH/identity, owner mode,
ACL/volume and state 1. It is an internal held-directory validation: the
scope check still refuses (no usable confirmed scope), nothing is returned to
GUI/reader/writer beyond the categorical receipt. Sending `n` retires that
scope; it is not a fabricated human approval. A URL itself never confers
directory authority. Outside/changed/replaced/no-ACL/custody discrepancies,
any missing/extra receipt, timeout/unsupported API, nonzero unexpected exit,
or changed directory/file/sidecar identity is NO-GO. No automatic retry.

Require after all three: `pin.current()` true, exact initial synthetic
file/directory metadata and membership unchanged, empty archives, no body
read, writer launch/publication, model call or credentials. A green
**directory-to-unconfirmed-scope** receipt does not imply archive export or
file FD acquisition.

## Separate human review, file acquisition, and formal release gates

The existing `NativeExportReviewCandidate` is a detached UI over the
independently owned synthetic `ExportConsentSession`, not a picker or
writer. On a separately reviewed fresh scope (no Pin lease across UI),
a real operator enters a new leaf, clicks 核对范围, and sees exact title,
ordered literal rows, fixed target, byte count and SHA-256. Before explicit
确认本次候选（不保存）, no permit or writer. Closing/cancel, expired 30-second
review or editing/replacing an identity invalidates the exact review.
`take_confirmation(session=...)` can only consume one current exact choice
after fresh independent revalidation; this is not publication. Never send
a synthetic `y` to the C witness and label that human confirmation. The
manual-directory test above deliberately stops before this independent
review; ordinary product owner admission, peer/child-exit custody and native
publication integration are separate gates.

The [held-reader contract](macos_archive_held_reader.md) accepts a third
already-held independently proven **regular read-only file FD** (plus
anchor and selected directory FDs, exact expected dev/ino and complete
protected identity set). No trusted OS-picker-to-held-regular-FD acquisition
is implemented. An actual file-mode `NSOpenPanel` URL or sandbox extension
still is not such a descriptor or identity. No file open via the selected
path, path-following/rebinding, fabricated held-reader frame, or content
preview may be used in this test. A future independent reviewed capability
route must prove acquisition before invoking the existing reader; until then
regular-file acquisition remains **NO-GO**, even if the directory gate passes.

Record only: exact reviewed commit/tree, approved disposable host class,
actual operator/observer action for each of the three cases, actual modal and
C receipt classifications, independent scope/owner/unchanged counts, bounded
completion and the separate failed gates. Do not publish raw URLs, profile or
device identifiers, archive text or test credentials. A canceled runner or
missing operator evidence is not pass. Installed Finder first-run selection,
ordinary archive wiring, trusted signer/Developer ID/notarization and
redistribution authorization remain separately unproved. Windows standard-user
custody is governed by its [independent target gate](WINDOWS_STANDARD_CURRENT_SOURCE_CUSTODY_NEXT.md);
neither this document nor a hosted Server image satisfies it.
