# Never guess the wall time of an ordinary reminder or follow-up

On exact `489ad06b499faf33a33eb4f5891f037c5071d1c7`, a real native
Tk input dialog and a real ordinary WebKitGTK form both silently resolved
nonexistent/repeated New York local clock times. In the isolated 2099 rules,
`03-08 02:30` (a spring gap) became `07:30 UTC`, actually `03:30` local;
`11-01 01:30` (a fall fold) became `05:30 UTC` without choosing which 01:30.
Both reminder and follow-up forms really POSTed those values. The WebKit
fixture found six durable plans where only the two uniquely timed plans
should have been admitted. The native conversion also accepted both of
Lord Howe's half-hour gap/fold controls. This was not a scheduler failure;
it saved the wrong absolute time before the scheduler ever ran.

Now the native local-time conversion considers both folds of the host's
actual local date, converts to UTC, and requires that exactly one candidate
round-trip to precisely the user's wall time. The Web form similarly
requires exact local date/time fields and exactly one corresponding instant:
it checks possible minute offsets within ±24 hours against the actual
engine timezone, without assuming a one-hour DST shift. Zero or multiple
valid instants are refused with a reason to choose an explicit different
wall time. A missing/invalid time or past time retains the existing input
validation; an untimed follow-up is unchanged. No guess, offset fallback,
new authorization, schedule, duplicate POST, or external communication.
Already saved UTC receipts are not reinterpreted or modified.

Actual isolated native dialogs check four rejected gap/fold submissions
(zero POSTs) and two uniquely timed submissions (each exact `14:00 UTC`),
then close and restart the same private DB in another synthetic host zone
to verify its saved absolute instants remain unchanged. Real WebKitGTK
lifetimes independently select New York, Lord Howe, UTC and Asia/Shanghai;
missing/repeated times never POST, preserve the editor, and uniquely timed
values (including those same wall dates when unambiguous in UTC/China)
commit their exact expected UTC and linked plan. The host timezone itself
is never changed: each fixture uses per-process TZ only. Provider traffic is
not involved. These are ordinary Linux source/real-browser tests, not a
new Windows or macOS installed acceptance of daylight-saving controls.

Reproduce with the existing private X11 evaluator for
`test_ordinary_reminder_local_time`, and
`bash evidence/mobile/run_webkit_relay_draft.sh reminder-local-time` for the
real private WebKit checks. No external font, package, model or timezone
file is downloaded; the tests use already available system timezone data.
