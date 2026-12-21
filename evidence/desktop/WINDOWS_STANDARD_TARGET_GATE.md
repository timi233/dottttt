# Screening the future Windows 11 standard-user test environment

This read-only check is for an **already authorized disposable QA desktop**.
It is separate from the broader supported-client preflight. Never substitute
a hosted Server runner, a personal profile, or a newly provisioned account.
From the reviewed checkout run `python -B -m evidence.desktop.windows_standard_target_gate`.
There are no path, token, process or remote-target arguments. It does not
inspect the profile, enumerate accounts, start the installer, open a network
connection, modify a token or change any machine setting.

The probe inspects **its own process**, not the proposed installer:

- Require a workstation on one of the reviewed Windows 11 base builds from
  [Microsoft's release table](https://learn.microsoft.com/en-us/windows/release-health/windows11-release-information).
  Unknown builds stop for review. The build allowlist identifies the OS family,
  not patch support. Check native and process machine with
  [IsWow64Process2](https://learn.microsoft.com/en-us/windows/win32/api/wow64apiset/nf-wow64apiset-iswow64process2).
- Require a nonzero matching process/token session; a primary medium-integrity
  token without elevation, a linked token, restrictions, UIAccess or AppContainer.
  Do not accept an impersonating thread. The query does not open a linked token.
  [TokenElevationTypeDefault means no linked token](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ne-winnt-token_elevation_type);
  a filtered administrator is not the target.
- Read only the returned token group buffer, without account-name lookups.
  Interactive and local-account markers must be enabled. Any presence of the
  local Administrators or local-account-and-administrator group (even disabled
  or deny-only) prevents a match. See [Microsoft's well-known SIDs](https://learn.microsoft.com/en-us/windows/security/identity-protection/access-control/security-identifiers).
  No SID, account name, identifier or raw diagnostic is emitted.

Only `candidate_process_context_only` exits zero. `ineligible_target`,
`ineligible_token` or `observation_unavailable` exit nonzero. A matching
snapshot is **not** a certificate of account provisioning, account database
membership, effective rights for all resources, absence of every delegated
privilege, or continuous token state. The QA owner must independently know
this is a fresh disposable desktop with a preconfigured local standard user;
domain/unknown account provisioning does not qualify. Recheck the exact
launched process independently. This probe confers no permission to install,
pair, release, or claim first-write/restart custody. It is not in CI or
the stock application. Portable fixtures test decision and failure paths,
not the native Win32 adapter or a Windows 11 machine.
