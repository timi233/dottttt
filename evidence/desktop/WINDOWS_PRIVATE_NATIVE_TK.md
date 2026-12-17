# Windows native private Tk acceptance

Source evidence only. This does not add an entry to the shipped app or
demonstrate installer behavior, restart recovery, phone pairing, or a person’s PC.

The suite requires fixed NTFS and a native Windows Tk desktop. It allocates a
disposable profile strictly under the hosted runner's RUNNER_TEMP and
overrides only account-folder lookup. No data, settings, or drafts from the
usual workspace are accessed. Windows storage guard, same-call publication,
the real private command owner, lease, and SQLite are not substituted. Server,
network, model and phone entry points are blocked in-process.

- Default Return cancels, even if a callback from the dismissed review
  arrives later. No final or staging slot is created.
- Deliberate confirm waits for the real session to become active. Verify
  no-delete custody and busy lease. Save exact Chinese characters, CRLF,
  tabs and whitespace, preserving a second draft already in the editor.
  Explicit recap is read-only, and does not contain the unsaved draft.
- The dirty-close prompt defaults to keep. After deliberate exit, verify
  the visible closed receipt, release of all three native no-delete guards,
  and independent acquisition of the lease. Inspect the disposable SQLite
  App read-only: exactly one persisted user record, matching the raw text.

From the checkout root in a disposable Windows runner with Python 3.12 Tk:

```powershell
$env:TEMP = (Get-Item -LiteralPath $env:RUNNER_TEMP -ErrorAction Stop).FullName
$env:TMP = $env:TEMP
python -E -S -B -Werror::ResourceWarning -c "import unittest; s=unittest.defaultTestLoader.loadTestsFromName('evidence.desktop.test_windows_private_offline_native_tk.NativeWindowsDirectTk'); r=unittest.TextTestRunner(verbosity=2).run(s); raise SystemExit(0 if r.wasSuccessful() and r.testsRun == 2 and not r.skipped else 1)"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
```

No skip for Tk/display failure; no substitute windowing platform; no socket
or HTTP health check. Running on Linux may provide source-only regression,
not this Windows evidence.
