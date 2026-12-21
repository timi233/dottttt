# Explicit local ordinary backup inspection (dormant source API)

`inspect_selected_ordinary_backup(leaf, confirmed=True)` accepts only an explicit
`backup-…` leaf in the current user's fixed LocalAppData/Dottttt. It does not
search for a backup or touch the existing `data` workspace. It returns **only**
a conversation count and a message count, or `None` if not verified. A valid
zero count is distinct from refusal. No paths, IDs, messages, titles, routes,
credentials, schema, handles or connection are returned or logged.

All parent checks are read-only. The folder and its only `assistant.sqlite`
are checked for current private ACL, normal non-reparse paths, fixed NTFS,
same volume, distinct stable identities and one file link. Keep a native read
handle that shares neither writing nor deletion through all observations.
Only bytes from that handle (clean rollback-mode header; at most 64 MiB) go to
an in-memory SQLite connection; no database pathname is reopened by SQLite.
The fixed schema includes all 73 table, index and trigger records of the
reviewed ordinary fresh-store format, not a list inferred from the selected
file. Also require no extra payload bytes, recognized application/user version,
empty excluded tables, full SQLite integrity and foreign-key checks, a time
budget and final custody/layout checks. There is no repair or best-effort
fallback. A different SQLite schema or a build without `deserialize` refuses.

This recognizes data structure, **not** who wrote or approved the file, whether
its user-provided contents are trustworthy, or whether a later process can open
it. It is neither a restore tool nor an authorization for restoration, service
restart, mobile pairing, data migration or installation. No default integration,
workflow dispatch or new native Windows acceptance is included. Linux tests
use real synthetic producer databases / SQLite and stand-in NTFS operations;
they cannot certify Win32 ACL, sharing or ordinary installed behavior.
