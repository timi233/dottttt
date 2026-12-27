# Exact Word table evidence opening

## Gate and scope

The R74 fresh offline answer exercise demonstrated a separate usability
failure: the exact Word table/row/columns in a successful mixed literal-field
answer could not be opened from the original slot (HTTP 409). This exercise
uses the same frozen questions, gold scorer and stock-file generator, without
altering the expected answers. It separately verifies source opening, not a
second real-model benchmark.

The new route handling retains the existing explicit same-origin POST with
empty JSON body, task UUID and zero-based original slot. A successful
Word-table response must bind the exact completed mixed deterministic
result to the filename, SHA-256, attachment number, physical table and
row, field column 1, value column 2, and the literal pair. Only the exact
pair actually cited by an agreement/difference result is projected. This
is not a Word renderer, paragraph navigation, an arbitrary row selector or
a full-table preview. A missing/ambiguous/incomplete/unsupported result
cannot disclose a partial value via the new table response. Specifically,
the original R74 missing-field result remains a strict usable *answer*,
but its missing Word table reference has no cited pair to open; count the
HTTP 409 as a protected denial, not a successful source opening.

The independent suite also generates fresh stock tables, each containing
two physical tables with Chinese and English headers and a repeated
near-match field before the real target in table 2, row 4. Three files in
each task have the same names as their counterparts in a different
same-title conversation; the two Word originals within each task also
have identical names. Their data and digests differ. It checks all four
exact selected pairs and verifies that rearranging only the saved result
manifest or the registered manifest (in this disposable SQLite fixture)
cannot return the previously displayed source. Restoration must recover
the exact original. The other task is never a fallback.

Every batch is submitted once through the ordinary direct chat HTTP
attachment API. The service is stopped and opened against the same
synthetic SQLite before any successful evidence read. Results and
Markdown bytes, original TXT preview, XLSX metadata and local original
XLSX download remain exact. Every relevant logical SQLite row in 17
tables (including original BLOBs, events, outbox, tasks, links and alerts)
is compared before and after the reads. No extra task, event, upload,
message, proposal, reminder, memory entry, consent attempt or model call.

## Observed results

Exact R75 source baseline
`24204809e418bd5c2e7abfe4a9d827068ef59f3f`: the separately written test
failed on the first cited Word table in both the frozen R74 case and
the fresh two-table fixture, with the actual HTTP 409 message
“保存的 Word 正文无法核对，未显示原文。” (two unittest methods,
5.701 seconds). The expected text/cell location was not weakened.

With the candidate backend, the same suite SHA-256
`31bbcd7de10e39a6b79ba531412b92ee6d30d7f95b9bc780dc2970ab26e3a4be`
passed both unittest methods in 10.855 seconds:
- R74 mixed answer utility: **3/3** unchanged.
- R74 cited Word pairs opened: **2/2**. Missing/no-citation conditional
  refusal: **1/1**, no partial values.
- Fresh two-table, same-filename, same-title cases: **4/4** exact selected
  pairs opened at physical table 2, row 4; **2/2** altered-manifest
  refusals, each restored original read correctly and the unrelated
  owner's separately selected original remained exact.
- No new work or provider request; TXT/XLSX behavior unchanged in all
  three original cases.

This was actual isolated Linux loopback HTTP/SQLite with stock
python-docx 1.2.0 and openpyxl 3.1.5 already present. The network
namespace had only verified loopback, no model inference or external
asset downloads. No physical phone, installed native app, native Word
engine, open-ended document QA or real-model accuracy was exercised.
The source-open gate is limited to supported cited literal table pairs;
the missing result still offers no whole-original table preview.

```sh
python -B -m unittest -v test_word_table_source_acceptance
```

The table-specific methods explicitly skip when the already installed
stock writer (and, for the frozen XLSX set, openpyxl) is unavailable;
substituting a paragraph silently would not be evidence of table
source navigation. No dependency is downloaded to run this gate.
