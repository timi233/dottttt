"""Default publication boundary for Workbench model tasks with attachments.

Use only after the trusted Workbench resolves its deterministic field/source
paths. A model, matching quote, or positive test score cannot authorize
semantic claims. No API in this module takes a draft, question, provider, or
claim of verification. Only provenance and a fixed disposition are public.
"""
import re
from pathlib import PurePath

from inbox import MAX_FILES, _filename
from literal_fields import _LIMIT, _unsafe
from xlsx_query import MAX_CITATION_CELLS, valid_address


ATTACHMENT_WITHHELD_MODE = "attachment-withheld"
ATTACHMENT_WITHHELD_LABEL = "附件问答 · 未给出结论"
ATTACHMENT_WITHHELD_TEXT = (
    "这次没有给出结论：尚不能核实附件能否支持这个问题。"
    "可打开原文核对，或指定需要逐份核对的原文字段。"
)
ATTACHMENT_WITHHELD_NOTE = "未核验的模型文字不会作为任务结论显示。"
_SHA256 = re.compile(r"[a-f0-9]{64}")


def _checked_manifest(manifest, *, require_files):
    if type(manifest) is not list or not int(require_files) <= len(manifest) <= MAX_FILES:
        raise ValueError("invalid attachment manifest")
    files = []
    for row in manifest:
        if type(row) is not dict or row.keys() != {"filename", "sha256"}:
            raise ValueError("invalid attachment manifest row")
        name, digest = row["filename"], row["sha256"]
        if (type(name) is not str or type(digest) is not str
                or _SHA256.fullmatch(digest) is None):
            raise ValueError("invalid attachment manifest entry")
        _filename(name)
        files.append({"filename": name, "sha256": digest})
    return files


def withhold_attachment_draft(manifest):
    """Return the only publishable open-ended attachment model result today.

    The manifest must already be SHA-checked/source-authorized by Workbench
    (or issued by it for a saved task); shape checks are not re-authorization.
    No content, claim status, or auxiliary model fields cross this boundary.
    """
    files = _checked_manifest(manifest, require_files=True)
    return {"mode": ATTACHMENT_WITHHELD_MODE, "text": ATTACHMENT_WITHHELD_TEXT, "files": files}


def _check_word_citations(bundle, files):
    """This envelope is emitted only by the app's deterministic Word reader."""
    if (type(bundle) is not dict or bundle.keys() != {"task_id", "sources"}
            or type(bundle["task_id"]) is not str or not re.fullmatch(r"[a-f0-9]{32}", bundle["task_id"])
            or type(bundle["sources"]) is not list or not 1 <= len(bundle["sources"]) <= len(files)
            or any(PurePath(file["filename"]).suffix.lower() != ".docx" for file in files)):
        raise ValueError("invalid Word citation receipt")
    previous = total = 0
    for entry in bundle["sources"]:
        if type(entry) is not dict or entry.keys() != {"attachment", "paragraph", "quote", "sha256"}:
            raise ValueError("invalid Word citation")
        attachment, paragraph, quote = entry["attachment"], entry["paragraph"], entry["quote"]
        if (type(attachment) is not int or not previous < attachment <= len(files)
                or type(paragraph) is not int or not 1 <= paragraph <= 512
                or type(quote) is not str or _unsafe(quote) or "\t" in quote
                or not 1 <= (size := len(quote.encode("utf-8"))) <= _LIMIT
                or entry["sha256"] != files[attachment - 1]["sha256"]):
            raise ValueError("invalid Word citation source")
        previous = attachment
        total += size
    if total > 24 * 1024:
        raise ValueError("Word citation receipt exceeds its size limit")


def _check_xlsx_citations(bundle, files):
    """One original workbook and only the cells of its exact filter result."""
    if (type(bundle) is not dict or bundle.keys() != {"task_id", "attachment", "sha256", "sheet", "cells"}
            or type(bundle["task_id"]) is not str or not re.fullmatch(r"[a-f0-9]{32}", bundle["task_id"])
            or type(bundle["attachment"]) is not int or bundle["attachment"] != 1
            or len(files) != 1 or PurePath(files[0]["filename"]).suffix.lower() != ".xlsx"
            or bundle["sha256"] != files[0]["sha256"]
            or type(bundle["sheet"]) is not str or not 1 <= len(bundle["sheet"]) <= 31 or _unsafe(bundle["sheet"])
            or type(bundle["cells"]) is not list or not 1 <= len(bundle["cells"]) <= MAX_CITATION_CELLS
            or not all(valid_address(cell) for cell in bundle["cells"])
            or len(set(bundle["cells"])) != len(bundle["cells"])):
        raise ValueError("invalid XLSX citation receipt")


def project_attachment_result(result):
    """Sanitize both new and legacy results at public read/export boundaries.

    Pass through only trusted deterministic/excerpt records and known pure-text
    local model tasks. Never turn model output into a new missing or conflict
    claim. A caller must not recover the original result if validation fails.
    """
    if type(result) is not dict:
        raise ValueError("invalid workbench result")
    mode, manifest = result.get("mode"), result.get("files")
    if type(mode) is not str or type(manifest) is not list:
        raise ValueError("invalid workbench result scope")
    if mode == ATTACHMENT_WITHHELD_MODE or (mode == "local-model" and manifest):
        return withhold_attachment_draft(manifest)
    keys = {"mode", "text", "files"}
    if mode == "literal-fields" and "word_citations" in result:
        keys.add("word_citations")
    if mode == "literal-fields" and "xlsx_citations" in result:
        keys.add("xlsx_citations")
    if (mode not in {"local-model", "offline", "literal-fields"}
            or result.keys() != keys
            or type(result["text"]) is not str or not result["text"].strip()):
        raise ValueError("invalid workbench result")
    files = _checked_manifest(manifest, require_files=mode == "literal-fields")
    if "word_citations" in keys:
        _check_word_citations(result["word_citations"], files)
    if "xlsx_citations" in keys:
        _check_xlsx_citations(result["xlsx_citations"], files)
    return result
