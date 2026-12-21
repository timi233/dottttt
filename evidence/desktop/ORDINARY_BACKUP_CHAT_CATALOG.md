# Explicit backup conversation catalog (source only)

The existing redacted summary still returns counts, and the existing explicit
projection still takes trusted original conversation IDs. This separate
in-process adapter can prepare a picker without asking a person to type an ID
or loading message bodies before they pick a conversation.

- On trusted explicit selection of one backup leaf,
  `catalog_selected_backup(leaf, confirmed=True)` opens only that fixed
  KnownFolder backup. It checks the existing NTFS paths, owners, ACLs, clean
  layout, size, deadline and fixed in-memory SQLite schema. It shows the most
  recent 16 threads by source row order; signal `has_more` explicitly if there
  are more. A row contains the exact opaque thread ID, original title, UTC
  timestamp, and count of matching messages only. The catalog SQL authorizer
  cannot select message bodies, configuration, tasks, or attachments. If
  wiring later, title strings are plain text, not links, markup or commands.
- Wait for successful SQLite close, final native recheck, and checked native
  closes before showing these rows. A failed catalog is different from a
  correctly read empty backup or a conversation with zero messages.
- Retain the catalog in the trusted local controller with its original
  selection, not in a renderer, API, log or disk. Exact backup leaf, owner
  SID, volume plus identities for the KnownFolder, vendor, created backup
  directory and main file, image size and standard SHA-256 digest are
  privately bound to that catalog. Digest equality is a change check,
  not provenance, device authorization, or proof of future custody.
- Call `project_catalog_selection(catalog, thread_id, confirmed=True)` only
  after a new explicit selection of one shown row, not its title, underlying
  position, or IDs from elsewhere. The call uses a fresh private read handle
  and rejects any change in identity **or** bytes. It validates and projects
  that same held image, compares the resulting conversation metadata/count
  to the chosen row, and returns only one typed chat after successful SQLite
  close, native recheck, and checked native closes. Failure returns no data;
  a zero-message conversation still returns its one thread.
  Use the original UI request ticket and
  discard late completions on close, cancellation or reselection. Do not
  keep native handles open while a person considers the list or pass a stale
  result to the presenter's current ticket. The established message preview
  caps still apply; a catalog count does not promise an unlimited preview.

No actual profile, installed launcher, picker, model, endpoint, persistence,
restoration or independent Win32 custody claim is added. The synthetic tests
exercise real SQLite and the checked close path with substituted NTFS
observations. Keeping unrelated contents and the existing locator contract
unchanged is intentional.
