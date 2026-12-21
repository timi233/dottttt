# Ordinary keyboard entry and focus identity

Baseline `5548865`, tree `2c0b4d482f2d03c3594220bd4596e4eba9c513fe`.
On a real X11/Tk installed-style window, the initial empty conversation left
focus on the window rather than its composer; plain Tab in the composer
inserted a literal tab. Changing only the initial intra-window focus and this
composer's Tab traversal lets the first keystrokes reach the intended draft.
Enter stays multiline, Ctrl+Enter sends, and refreshing or reopening a dialog
is not an initial-focus trigger. Other editable text widgets are unchanged.

On real Chromium, the existing first-Tab skip link already focused the Web
message input. Two separate focus losses were confirmed: the Workbench's real
2.5 s poll rebuilt unchanged task buttons, and a real assistant snapshot with
an unrelated memory change rebuilt the file approval buttons. In both cases
the exact focused button disappeared and the browser fell back to BODY.

- **Workbench** retains each task's button by its ID through actual polls and
  list insertions. Outside focus is untouched; if the focused row leaves the
  100-record list, focus returns to the non-destructive New Task control with
  an explanation (the test still retrieves the old row by its exact ID).
  Keyboard-only selection, attaching to the visibly selected exact thread,
  and reopening that same task use the existing HTTP operations.
- **File approval** retains the exact card/control only while its ID,
  binding, state, title, path, full body and receipt metadata still match.
  A real refresh with another proposal preserves the same control. If that
  action is no longer reviewable, focus falls back to the section summary,
  never to the same-looking button on another card. The browser test cancels
  the original exact native browser confirmation, observes an external decline
  in the disposable service, and checks that the other preview stays pending
  and both files remain absent. This does not change server authorization.

Run `python -B -m unittest -v test_native_keyboard_entry` with a native Tk
session and `CHROME=/path/to/chromium python -B -m unittest -v
 evidence.browser.test_keyboard_entry_browser` (one command line). Both use
synthetic loopback records. The local gate uses actual X11 Tk (not a packaged
Windows/macOS app), Chromium, and the offline service, not a real account,
phone, screen reader, model, IME, or real user files.

The mismatched-turn-receipt and Workbench-focus cases start from existing
synthetic records created through the real writers before any server or
browser starts. The Workbench focus case stages two initial collecting tasks
and a third unrelated row in the same database. The real list GET initially
serves a controlled older view without the third task. Both the unchanged
poll and the unmodified three-row poll run the same real page callback, HTTP
route and DOM renderer. The test requires that the new row was absent and
then appears without replacing the focused node, and that keyboard linking
still acts on the original task. There is no fixture POST during this focus
check; creation receipts and their original deadlines remain covered by a
separate live-HTTP test. A pass isolates focus behavior and is not evidence
of a Windows SQLite timing fix, installed-app readiness or phone support.
