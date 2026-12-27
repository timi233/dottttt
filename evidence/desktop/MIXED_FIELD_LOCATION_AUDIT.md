# Audit repeated fields across three local originals

In the ordinary assistant conversation, attach all original files and send:

> 逐份列出这三份附件中字段「收件批号」的出现位置

Or ask:

> 这三份附件中「收件批号」分别出现在哪里？

This lists exact field-label occurrence counts per original and their physical
locations, including repeated labels and missing fields (zero occurrences).
It does not copy field values, select a preferred record, establish agreement,
or use a model. A same-looking value under a different field name does not
count. Use the ordinary single-field comparison separately to check agreement.

Scope is two to eight independently registered mixed TXT/DOCX/XLSX originals
in the first-party local conversation. Existing restrictions on supported
Word paragraph/table and Excel A/B layouts, size, text-only targets, and
complete registration remain in force. Unsupported content is withheld.
The operation does not create phone grants, reinterpret other questions,
or turn a location report into permission to open a Word table value.

The regression uses a cold local HTTP service and SQLite with freshly
generated synthetic TXT, DOCX, and XLSX files. It checks duplicate locations,
a similar unrequested field, zero occurrences, exact Markdown export,
cold restart, and a damaged source. It includes both dependency-free
paragraph/worksheet fixtures and stock Word-table/workbook output, plus
negative controls for non-text values and unsupported layout.

This only demonstrates the bounded deterministic operation. It is not
evidence of open-ended reasoning, real-model accuracy, or device acceptance.
