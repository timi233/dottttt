"""Default publication boundary for Workbench model tasks with attachments.

Use only after the trusted Workbench resolves its deterministic field/source
paths. A model, matching quote, or positive test score cannot authorize
semantic claims. No API in this module takes a draft, question, provider, or
claim of verification. Only provenance and a fixed disposition are public.
"""
import re

from inbox import MAX_FILES, _filename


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
    if (mode not in {"local-model", "offline", "literal-fields"}
            or result.keys() != {"mode", "text", "files"}
            or type(result["text"]) is not str or not result["text"].strip()):
        raise ValueError("invalid workbench result")
    _checked_manifest(manifest, require_files=mode == "literal-fields")
    return result
