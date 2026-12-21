# Chat backup preview presenter (not connected to an app)

A trusted local UI owner can create a single-thread `BackupChatPreview` and call
`begin(leaf, ids, confirmed=True)` **only for the owner's explicit selection**.
Keep the returned ticket with that exact request. After the protected native
`project_selected_ordinary_backup_chats` call has returned, supply that result
(or `None` on failure) and its original ticket to `finish` on the UI thread.
The presenter does **not** perform the read. Never relabel a result with the
current ticket; a projection alone does not name its backup or prove origin.
Tickets arbitrate freshness, not trust. External input, IPC and API receipts are
not inputs to this module. No production caller is enabled.

Bind the current `view` to **plain-text** controls. Do not interpret a field as
HTML, Markdown, Tcl source, a URL or an action; roles and notices are separate
fixed UI strings. Newlines in message bodies remain line breaks. Other control
characters and bidi overrides have explicit visible labels; this is display only.
On the picker map each separate row (same titles allowed) to its full `chat.id`.
Use the separate detail label (ordinal and count) to distinguish identical titles. On click
use the *row's originating* ticket with that exact ID, never a title/index.
A single explicitly selected chat opens automatically; multiple chats show no
body until one is chosen. The UI should immediately discard the old view at
every new selection and on close; previously copied values cannot be erased by
the presenter. Failed or stale completions do not supply alternate content.

This is a bounded in-memory presentation handoff, not an authenticity check,
restoration, export, grant, launcher, installed UI or independently observed
Win32 access. No disk writes, worker, command dispatch or model call are added.

The separate, currently unconnected `BackupChatDialog(parent)` is a native Tk
view of this presenter. Call `begin` and `finish` on its owning UI thread;
it does not obtain data and must never relabel a result with a different ticket.
The list shows a distinct numbered label alongside the title, and routes only
the chosen row's exact ID. Return opens messages; Escape goes back to the same
row, then closes the preview. “关闭预览” always closes only this window. A
replacement selection immediately destroys the old widgets. Message bodies
are disabled plain text, not markup or actionable controls. There is no
application menu, file picker, restore, export, or command executor here.

With a disposable native Tk display, run
`python -B -m unittest evidence.desktop.test_ordinary_backup_chat_dialog`.
This is UI evidence from synthetic rows, not verification of backup origin,
ordinary installation, a real Windows desktop, or any recovery operation.
