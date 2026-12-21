# Isolated Windows QA build inputs (not a build)

The product installer still uses `windows/build.ps1` →
`windows.mobile_bundle.build_onedir` → `windows_launcher.py`. This change
does not alter those files. The separate QA plan reserves
`evidence/desktop/fresh_frozen/dottttt_fresh_windows_qa.py`; it does not
supply this entry, a shell command, or an installer identity.

`fresh_frozen_inputs.describe_inputs()` exposes the planned directory mode,
windowed setting, distinct name/work/spec/dist paths, and the four direct
first-party adapter sources expected in the PYZ. `windows_launcher.py` is
an adapter source for its GUI function, **not** the planned QA entry.
`check_direct_sources` checks a caller-supplied selection of repository blob
bytes against their lengths and SHA-256 pins at the recorded revision.
The pins are byte-specific, including line endings. A source change requires
review of the QA inputs; this dormant gate does not constrain the stock build.

| Gate | What this change establishes |
| --- | --- |
| Direct inputs | Matching four blobs produce only `direct_adapter_bytes_match_entry_not_reviewed`. Unknown, duplicate, missing, edited, or reserved entry bytes are refused. |
| Actual build | **Not verified.** No QA entry implementation, frozen process, hook, or archive was run. Options are review fields, not an exhaustive dependency or resource closure. |
| Installation and runtime | **Not verified.** No per-user install, process identity, profile access, workspace custody, or device action. |

Next prerequisite: independently review the future QA entry, its transitive
imports, runtime assets, hooks and pinned toolchain. Only an isolated actual
build can produce bytes to inspect. Even an independently inspected artifact
does not authorize launching it in a user profile or distributing it.
