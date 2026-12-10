"""Deterministic exact-field replay for explicitly admitted CSV/JSON bytes.

This evidence module has no filesystem or model calls. It does not turn prose
into selectors, reason about field meaning, or certify document accuracy.
Source coordinates are zero-based and scoped to the original-byte digest.
"""
import csv
import hashlib
import io
import json
import unicodedata

MAX_ATTACHMENTS = 12
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_PATH_SEGMENTS = 12
MAX_KEY_BYTES = 128
MAX_VALUE_BYTES = 8192


class _Number(str):
    """JSON number's unmodified lexical form; no float rounding/coercion."""


class _BadData(ValueError):
    pass


def _text_ok(value, limit, *, empty=False):
    if type(value) is not str or len(value) > limit or (not empty and not value):
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


def _key(value):
    return _text_ok(value, MAX_KEY_BYTES) and not any(
        unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value
    )


def _index(value):
    return type(value) is int and 0 <= value <= MAX_FILE_BYTES


def _refuse(reason):
    return {"status": "refused", "reason": reason}


def _select(selector):
    if type(selector) is not dict or len(selector) not in {2, 3, 4}:
        return None
    kind = selector.get("format")
    file_index = selector.get("file_index")
    if "file_index" in selector and not _index(file_index):
        return None
    if kind == "csv":
        if not {"format", "column"} <= selector.keys() <= {"format", "column", "row_index", "file_index"}:
            return None
        if not _key(selector["column"]) or "row_index" in selector and not _index(selector["row_index"]):
            return None
    elif kind == "json":
        if not {"format", "path"} <= selector.keys() <= {"format", "path", "file_index"}:
            return None
        path = selector["path"]
        if (
            type(path) not in {list, tuple}
            or not 1 <= len(path) <= MAX_PATH_SEGMENTS
            or not all(_key(x) or _index(x) for x in path)
        ):
            return None
    else:
        return None
    return kind, file_index


def _attachments(admitted):
    # A pair is (declared format, exact source bytes); positional identity keeps
    # the verifier independent of paths, basename guesses and case folding.
    if type(admitted) not in {list, tuple} or len(admitted) > MAX_ATTACHMENTS:
        raise ValueError("invalid admitted attachment list")
    total = 0
    for source in admitted:
        if type(source) not in {list, tuple} or len(source) != 2:
            raise ValueError("invalid admitted attachment")
        kind, raw = source
        if kind not in ("csv", "json") or type(raw) is not bytes:
            raise ValueError("invalid admitted attachment")
        total += len(raw)
        if len(raw) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("admitted attachments exceed byte limits")


def _csv_hits(text, selector):
    records = csv.reader(io.StringIO(text, newline=""), strict=True)
    header = next(records, None)
    if not header or any(not _key(col) for col in header) or len(set(header)) != len(header):
        raise _BadData("invalid or duplicate CSV header")
    index = header.index(selector["column"]) if selector["column"] in header else None
    requested_row = selector.get("row_index")
    matches = []
    for row_number, row in enumerate(records):
        if len(row) != len(header):
            raise _BadData("nonrectangular CSV")
        if index is not None and (requested_row is None or requested_row == row_number):
            # Keep only enough to prove ambiguity, but validate the whole file.
            if len(matches) < 2:
                matches.append((row[index], {"row_index": row_number, "column_index": index}))
    return matches


def _unique_json_pairs(pairs):
    result = {}
    for k, v in pairs:
        if not _key(k) or k in result:
            raise _BadData("invalid or duplicate JSON key")
        result[k] = v
    return result


def _json_constant(_):
    raise _BadData("nonstandard JSON constant")


def _json_number(token):
    if len(token) > 128:
        raise _BadData("JSON number too long")
    return _Number(token)


def _json_hits(text, selector):
    obj = json.loads(text, object_pairs_hook=_unique_json_pairs, parse_int=_json_number,
                     parse_float=_json_number, parse_constant=_json_constant)
    coordinate = []
    for element in selector["path"]:
        if type(obj) is dict and type(element) is str and element in obj:
            index = next(i for i, key in enumerate(obj) if key == element)
            coordinate.append({"member_index": index})
            obj = obj[element]
        elif type(obj) is list and _index(element) and element < len(obj):
            coordinate.append({"item_index": element})
            obj = obj[element]
        else:
            return []
    return [(obj, {"path": coordinate})]


def _typed(value):
    if type(value) is _Number:
        return "number", str(value)
    if type(value) is bool:
        return "boolean", value
    if value is None:
        return "null", None
    if _text_ok(value, MAX_VALUE_BYTES, empty=True):
        # Escape/render values as data if subsequently displayed in another
        # medium. No Unicode invisible/control content is surfaced by replay.
        if any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} and c not in "\t\r\n"
               for c in value):
            return None
        return "string", value
    return None


def extract(admitted, selector):
    """Exact lookup with a unique whole-document scope; return value or refusal.

    admitted: sequence of (declared format "csv"/"json", trusted source bytes)
    selector: {"format":"csv","column":str,"row_index"?:int,"file_index"?:int}
        or {"format":"json","path":[str|int,...],"file_index"?:int}.
    No file_index asks for a unique exact match across all files of that kind;
    no CSV row_index asks for a unique record. Missing/duplicate/invalid source
    evidence never falls back to fuzzy matching, an adjacent field, or another
    format. All selected documents must be structurally well-formed.
    """
    _attachments(admitted)
    shape = _select(selector)
    if shape is None:
        return _refuse("explicit_selector_required")
    kind, target = shape
    if target is not None and (target >= len(admitted) or admitted[target][0] != kind):
        return _refuse("source_not_admitted_for_selector")
    matches = []
    for file_index, (source_kind, raw) in enumerate(admitted):
        if source_kind != kind or target is not None and target != file_index:
            continue
        try:
            text = raw.decode("utf-8")
            if kind == "csv":
                hits = _csv_hits(text, selector)
            else:
                hits = _json_hits(text, selector)
        except (UnicodeDecodeError, _BadData, csv.Error, json.JSONDecodeError, RecursionError):
            return _refuse("malformed_selected_source")
        for value, coordinates in hits:
            if len(matches) < 2:
                matches.append((file_index, raw, value, coordinates))
    if not matches:
        return _refuse("exact_field_absent")
    if len(matches) != 1:
        return _refuse("ambiguous_exact_field")
    position, raw, value, coordinates = matches[0]
    result = _typed(value)
    if result is None:
        return _refuse("value_not_supported_scalar")
    value_type, literal = result
    return {
        "status": "extracted",
        "value_type": value_type,
        "value": literal,
        "source": {"file_index": position, "format": kind, "sha256": hashlib.sha256(raw).hexdigest(),
                   **coordinates},
    }


# Fresh, bilingual, fictional replay. Values are present only in attachments.
ADMITTED_FIXTURE = (
    ("csv", "项目,备料箱数,State\r\n北厅,37,OPEN\r\n南厅,19,HOLD\r\n".encode()),
    ("json", '{"项目":"北厅","批准":{"状态":"待复核","Reviewer":"Maya"},'
             '"备料":[{"编号":"MAPLE-844","数量":19.00}]}'.encode()),
    ("json", '{"项目":"南厅","批准":{"状态":"已放行","Reviewer":"Vera"}}'.encode()),
)


def replay():
    requests = {
        "exact_csv": {"format": "csv", "column": "备料箱数", "row_index": 1},
        "exact_json": {"format": "json", "path": ["备料", 0, "数量"]},
        "ambiguous_status": {"format": "json", "path": ["批准", "状态"]},
        "pinned_status": {"format": "json", "path": ["批准", "状态"], "file_index": 1},
        "absent": {"format": "json", "path": ["批准", "工位"]},
        "natural_language_only": "明天我到底能不能开放北厅？需要补哪些步骤？",
    }
    return {k: extract(ADMITTED_FIXTURE, v) for k, v in requests.items()}


if __name__ == "__main__":
    print(json.dumps(replay(), ensure_ascii=False, indent=2))
