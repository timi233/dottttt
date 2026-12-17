# Private command trial (not an app entry)

Rehearsal for the 598ee4f checkout plus the private command-session candidate.
Do not add it to a launcher, shortcut, installer or default desktop controls.

1. Confirm in a distinct window. Existing sessions, draft, files and model
   preferences are not read or moved. Enter on the default does nothing.
2. Creation and construction do not imply ready. The session owner-thread
   must publish READY before the window enables an explicit local action.
   Closing or timeout first invalidates UI delivery. Pending cleanup keeps
   new attempts blocked. No locator, endpoint or resume is saved.
3. Create a new local conversation explicitly; save user text only. Never
   send to a model. An immutable matching Ticket + exact message identity,
   conversation and content are required to clear only the unchanged draft.
   An unknown write is not treated as unwritten; no replay.
4. Read-only recap is a distinct action and display. Its exact same-session
   projection preserves the editor and cannot become a write receipt. A
   foreign conversation or wrong ticket is rejected. Original data never
   participates.
5. Pending or dirty close defaults to keep. Explicit discard cannot let a
   late receipt re-open the window. Clean retirement is shown only on CLOSED
   and includes release of the owned reservation. Unknown retirement and an
   unconfirmed write are separate uncertainties.

The Linux/X11 integration uses real Tk, real command engine, real
Workbench and AssistantStore/SQLite; only new-workspace custody and the
platform check are replaced by a disposable POSIX fixture. It blocks
networking, normal launch, models, and old data in the command path. The
pure contract test uses a session double to force negative transitions.
Actual native Windows anchored creation + Tk and true installation remain
future acceptance. No user data/device, port or model endpoint.

Run on an isolated real Tk display with the approved command candidate on
PYTHONPATH, rather than adding it to the installed app:

```bash
python -BS -m unittest -v evidence.desktop.test_windows_private_offline_command_trial evidence.desktop.test_windows_private_offline_direct_tk
```
