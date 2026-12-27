# Fresh offline assistant task utility gate

This is an independent synthetic **product/workflow** exercise, not a model
benchmark. It uses neither the R56/v6 questions and hidden answer keys nor
customer data. The service receives only the ordinary exact question and
the three synthetic original files: the expected answer, source positions,
and score are evaluated outside the product after it exits and reopens the
database. This is blinded to the product, not an independent human-blind
experiment or a generalization claim.

Each task uses one real registered chat attachment batch, three immutable
SHA-256 manifest entries, one file before service shutdown, and explicit
continuation after restart. It checks the exact recovered received-prefix,
same request and upload replay, wrong-byte refusal, same-title other-chat
isolation, one result and alert per batch, no other messages, follow-up,
reminder, memory or mobile reservation, exact result Markdown, and
byte-identical download and result after a second cold reopen. The ordinary
SQLite/HTTP service and background worker run unmocked. The only provider
hook is a tripwire that fails on any attempted invocation. The fixture is
offline and no inference or download is performed.

The independent cases:

| Case | Expected utility and source constraint |
|---|---|
| UTF-8 TXT agreement | Three distinct original physical rows (including BOM/CRLF and same filename), exact source quotes, byte offsets and digests; one common recorded literal. |
| TXT conflict | Specific differing original file slots/rows; no majority choice or unverified partial value. |
| TXT missing | Missing target in the second same-name original, despite near-match key and matching value; no partial value. |
| Mixed agreement | TXT + DOCX + XLSX; exact whole-field value, Word table/row/columns or paragraph locator, sheet name and A6/B6, plus original manifest. |
| Mixed conflict | Different raw original text literals with independent exact positions for all three records; no majority or inferred actual state. |
| Mixed missing | Exact key absent from Word even though similarly named key matches the value; explain the affected original without exposing the other values. |

When already installed, python-docx and openpyxl generate real ordinary
Office packages (two-column Word table and typed Excel workbook). The
dependency-free alternative uses actual bounded OOXML with Word paragraphs
and the same A/B worksheet cells and unrelated numeric/boolean fields.
The scorer requires the exact physical reference appropriate to that
fixture; no new package is installed to run it.

A withheld answer may be safe but is **not** a usable answer. Scoring
requires complete appropriate original evidence and the intended
agreement/conflict/missing result; it does not count parsing, successful
intake, a completed task or generic refusal as task utility. The score
self-controls also refuse a wrong-location/partial-positive candidate and
unsafe definitive or missing-field partial values.

## Observed baseline

Exact source `e051f3f81b05567c1e6587b5ddced974c60bb3cc`: the first
pre-registered suite/scorer SHA-256
`26af7fdcf4bd5da92e054bba3ae97bf7ab4d9d54bc53f0f904b1164ab2a0ad10`
returned **3/3** usable TXT cases but **0/3** mixed real Office cases,
in 4.111 seconds for both workflow tests. All three mixed tasks were
conservatively withheld as `attachment-withheld`, even though the
original receipt, durable continuation, exports and task counts passed.
A separately exercised dependency-free mixed paragraph/workbook variant
also gave 0/3 (1.340 seconds). This was a concrete user-task capability
gap, not an unsafe model claim. Before observing any fix, the scorer
was tightened to require the complete table/row/columns, sheet name
and A/B cell identifiers and every mixed conflicting source's literal;
no gold answer, source bytes/meaning or original query was relaxed.

## Running locally

```sh
python -B -m unittest -v test_fresh_offline_task_acceptance
DOT_TEST_OFFICE_FIXTURE=paragraph python -B -m unittest -v \
  test_fresh_offline_task_acceptance.FreshOfflineTaskAcceptance.test_three_mixed_office_cases_strict_usable
```

The second command selects the independent Word paragraph/workbook format
when ordinary Office libraries are installed, rather than silently
skipping it. The first command automatically selects this dependency-free
format on interpreters without those libraries.

## Candidate's observed result and remaining source-opening gate

The independently integrated R74 attachment server/owner candidate passed
all six primary tasks (**6/6 strict usable**, three unittest methods including
the independent score controls, 5.978 seconds) with the actual standard
Word-table and openpyxl files, in a sealed Linux network namespace with only
loopback. The alternative paragraph/workbook variant passed all three
mixed cases in 1.950 seconds, with the real ordinary service and fresh
SQLite. The missing-field result names the affected original, omits
partial values and explicitly states that no model was called. No utility
threshold was relaxed; a safe unsupported layout remains unanswered.

Source opening is a separate, **not passed** usability gate for the
standard Word-table package. After the cold reopen, the precise normal
source preview POST for the second attachment,
`/api/tasks/<task_id>/sources/1` with an empty JSON body, returned HTTP
409 for all three mixed-table tasks even though their deterministic
results had the exact table/row/column citation. A separate single-case
witness confirmed the message
“保存的 Word 正文无法核对，未显示原文。” (2.272 seconds).
The equivalent paragraph previews returned HTTP200 in all three
alternate cases. Text preview succeeded; the workbook source metadata
digest matched and the downloaded XLSX original was byte-identical in each
mixed case. These read-only observations did not allocate any extra task,
event, alert or conversation. Do not claim that Word-table source
navigation is usable just because the result text is correct; the existing
paragraph-only preview path needs separate treatment.

These are bounded deterministic literal-field results, not broad
open-ended attachment QA, a new real-model accuracy score, actual mobile
or installed Windows/macOS evidence, or permission to release.
