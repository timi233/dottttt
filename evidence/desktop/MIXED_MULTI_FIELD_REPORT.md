# Compare several exact fields across one ordinary mixed attachment task

Attach all originals to the local assistant conversation and ask, for example:

> 这三份附件的「归档代号」、「交接状态」、「复核人」和「凭证标记」一致吗？

This reuses the existing explicit-count, exact-quoted-field operation. It
generates one ordered result and Markdown export, not separate jobs. The
bounded mixed-source path accepts two to eight fully registered TXT, DOCX,
and XLSX files and two to eight distinct keys.

Each requested field is independently checked in every original. Agreement
and differences require unique supported literal records across all sources;
the report shows physical line, paragraph, table row or worksheet coordinates.
For a field whose records are missing, repeated, empty or incomplete, the report
lists every original's disposition and does not reveal any partial values for
that field. Independently complete fields still get their own comparison.
Unsupported layouts or non-text target values withhold this mixed report.
No value is inferred, ranked, normalized across types or asserted to be true.

Original-byte and registration verification is performed again before the
saved result or Markdown is published. The existing narrower Word-table
preview does not gain multi-field value-opening authority. Phone/model scopes,
text-only comparison, and the prior single-field receipt format are unchanged.

Fresh synthetic tests run real local HTTP and SQLite task registration,
three-file upload, result, Markdown export, cold restart, and damaged-original
denial; both dependency-free and ordinary stock Office writers are covered.
This is a deterministic task capability, not a model evaluation.
