# Windows native outbound boundary

This is a disabled-by-default, source-level desktop operation control, not a
phone connection, installation feature, or relay deployment.

## What the existing paths prove

- The coordinator's TLS client-certificate registry opens a private **POSIX**
  SQLite directory. The desktop does **not** need that directory, a POSIX file
  path, the registration DB, or the coordinator's private key. The desktop
  presents its own certificate and independently checks the preselected
  server leaf and hostname on the existing TLS transport.
- The existing DesktopOutbound worker and Windows Backend already pin a
  native-selected private workspace and its existing conversation. Pass the new
  open_native_desktop_operation_control result as the transport's existing
  operation_control argument. It has no kernel IPC or network action. Only
  after the real local desktop review binds an exact route can native code
  prepare a review with a separately supplied new operation, show the original
  text, and affirm both the SEND and original-reply rights. No poll response
  can confer consent. The actual model and reply handoffs keep the local
  exact grant live, with no history, files, or tools.
- The original inherited Linux GEN/operation channels and ordinary
  transport behavior are unchanged. New native-control sessions require
  fresh TLS 1.3 and one dedicated server CA, still dial literal 127.0.0.1, and are permanently retired
  on loss of authority. Local withdrawal is not a remote drain receipt.

The test_mobile_windows_native_operation suite runs the existing POSIX
coordinator and existing desktop Backend using real loopback TLS, genuinely
independent coordinator and desktop grants, and a synthetic local text
provider. It shows the same durable conversation receives only one current
prompt, has one original reply, and rejects relay allow flags or altered
text without exact local consent. It also checks withdrawal after local work
began. Using the Windows Backend class on Linux is not a Windows device test.

## The remaining cross-machine dependency

1. Provide a separately reviewed reachable first-party coordinator binding
   and actual mutually verified desktop enrollment for the target Windows
   computer, with native workspace/credential permissions checked there.
   The current client and coordinator only use literal loopback. This is not
   solved by selecting a Windows window or by substituting a certificate file
   for an active, authenticated channel.
2. Provide an independent scope/generation and exact-operation control
   between the native desktop and coordinator, plus expiry/revocation
   semantics across their distinct lifetimes. Existing inherited Linux
   control handles cannot cross hosts or be used on Windows. The portable
   local operation control consumes a local native decision; it does not
   transmit or register it. Do not allow the relay to issue both authorities.
3. Connect the enrolled handset's explicitly granted new text and status
   to that coordinator's existing mailbox instead of the existing
   co-resident-only enrolled text worker, and verify exact operation
   recovery and both withdrawal boundaries end to end. The test above
   uses the existing coordinator pairing/mailbox, not that new mount.

No new listener, remote connection, Windows ACL change, credentials, or
production route is introduced here.
