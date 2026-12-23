"""Narrow local context reader for a future explicitly authorized mobile model turn.

Nothing configures a model, resolves device grants, creates a turn, reads files
or executes a tool. This is NOT an authorization endpoint. Only a trusted
local coordinator, AFTER checking the exact current device/session/consent and
its immutable turn binding, may construct selections from its own records.
Never instantiate them from phone input or return the result to a phone.

Selection is a read snapshot, not a lease on disclosure: release the mobile
authorization/store locks before inference, and revalidate the original
authorization and exact attempt before fenced reply completion and readback.
"""
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
import re
import sqlite3
from types import MappingProxyType

from assistant_store import AssistantStore, PROPOSAL_ID, TURN_ID, utc


MAX_PRIOR = 6
MAX_TEXT_CHARS = 8000
MAX_CONTEXT_BYTES = 32768
MAX_CONTEXT_CHARS = 20000  # Match the existing local model's retained input budget.
_ID = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _matches(pattern, value):
    return type(value) is str and len(value) <= 64 and pattern.fullmatch(value) is not None


@dataclass(frozen=True, repr=False)
class SelectedPriorUserText:
    """An individually approved exact prior tracked user message (ID and text digest)."""

    message_id: str
    text_sha256: str


@dataclass(frozen=True, repr=False)
class TrustedTurnSelection:
    """Local binding for one live worker attempt, not a device credential."""

    thread_id: str
    operation_id: str
    attempt_id: str
    current_text_sha256: str
    prior_user_texts: tuple[SelectedPriorUserText, ...] = ()


@dataclass(frozen=True, repr=False)
class MobileModelContext:
    """Internal model input only, not a transport response or authorization."""

    history: tuple[MappingProxyType, ...]

    @property
    def memory(self):
        return ()


def _valid(selection):
    if (type(selection) is not TrustedTurnSelection
            or not _matches(_ID, selection.thread_id)
            or not _matches(TURN_ID, selection.operation_id)
            or not _matches(PROPOSAL_ID, selection.attempt_id)
            or not _matches(_DIGEST, selection.current_text_sha256)
            or type(selection.prior_user_texts) is not tuple
            or len(selection.prior_user_texts) > MAX_PRIOR):
        return False
    ids = set()
    for item in selection.prior_user_texts:
        if (type(item) is not SelectedPriorUserText or not _matches(_ID, item.message_id)
                or not _matches(_DIGEST, item.text_sha256) or item.message_id in ids):
            return False
        ids.add(item.message_id)
    return True


def _exact_bytes(text, expected_digest):
    if (type(text) is not str or not text.strip() or "\0" in text
            or len(text) > MAX_TEXT_CHARS):
        return None
    encoded = text.encode("utf-8")
    return encoded if compare_digest(sha256(encoded).hexdigest(), expected_digest) else None


def read_mobile_model_context(store, selection, *, enabled=False):
    """Return an immutable least-privilege context or identical None denial.

    No implicit history, global memory, attachments, paths, or tool fields.
    Even an explicitly selected older row must be a genuine tracked user
    message in this exact thread before the current anchor. Historical
    assistant output may include previously injected private memory or file
    data; it stays excluded until durable per-message provenance and separate
    consent are available. The caller must not supplement this context.
    """
    if enabled is not True or type(store) is not AssistantStore or not _valid(selection):
        return None
    try:
        with store._tx():  # Never claim, repair, retry, or persist a context.
            moment = utc()
            operation = store._turn_row(selection.thread_id, selection.operation_id)
            if (store._is_native_turn(operation["id"]) or operation["state"] != "running"
                    or not _matches(PROPOSAL_ID, operation["attempt_id"])
                    or not compare_digest(operation["attempt_id"], selection.attempt_id)
                    or operation["lease_until"] <= moment or operation["expires_at"] <= moment
                    or store._turn_has_newer_user(operation)):
                return None
            current = store._db.execute("""
                SELECT rowid, text FROM assistant_messages
                WHERE id=? AND thread_id=? AND role='user'
            """, (operation["user_message_id"], selection.thread_id)).fetchone()
            if current is None:
                return None
            current_bytes = _exact_bytes(current["text"], selection.current_text_sha256)
            if current_bytes is None:
                return None

            requested = {item.message_id: item.text_sha256 for item in selection.prior_user_texts}
            prior = ()
            if requested:
                slots = ",".join("?" for _ in requested)
                prior = store._db.execute(f"""
                    SELECT m.id, m.text FROM assistant_messages m
                    JOIN assistant_turn_operations t
                      ON t.user_message_id=m.id AND t.thread_id=m.thread_id
                    WHERE m.thread_id=? AND m.role='user' AND m.rowid < ? AND m.id IN ({slots})
                      AND NOT EXISTS (SELECT 1 FROM assistant_native_turn_origins n WHERE n.operation_id=t.id)
                    ORDER BY m.rowid
                """, (selection.thread_id, current["rowid"], *requested)).fetchall()
                # No partial answers: one wrong/out-of-scope selection denies the bundle.
                if len(prior) != len(requested):
                    return None
            texts = []
            size, chars = len(current_bytes), len(current["text"])
            for item in prior:
                checked = _exact_bytes(item["text"], requested[item["id"]])
                if checked is None:
                    return None
                size += len(checked)
                chars += len(item["text"])
                if size > MAX_CONTEXT_BYTES or chars > MAX_CONTEXT_CHARS:
                    return None
                texts.append(item["text"])
            texts.append(current["text"])
            return MobileModelContext(tuple(MappingProxyType({"role": "user", "text": t})
                                            for t in texts))
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return None
