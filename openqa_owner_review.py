"""Process-local owner consent for a *private*, model-free attachment candidate.

No app route, tool endpoint, provider, IO or publication authority. The host
must supply its own current authorized snapshot (never accept pins from a
message/provider); this controller only enforces one-shot consent continuity.
"""
from dataclasses import dataclass
from enum import Enum
import re
from threading import Lock

_PIN = re.compile("[0-9a-f]{64}", re.ASCII)


@dataclass(frozen=True, repr=False)
class OwnerScope:
    """Three canonical SHA-256 pins, not identity/authentication credentials.

    batch_binding: owner, session/task, ordered original IDs and digests.
    model_generation: a non-reused config epoch + validated local model config.
    original_reference: immutable question/original reply seal. Change away
    and back requires a new epoch. On revoked access pass None, not an old pin.
    """
    batch_binding: str
    model_generation: str
    original_reference: str

    def __post_init__(self):
        if not all(type(s) is str and _PIN.fullmatch(s) for s in (
                self.batch_binding, self.model_generation, self.original_reference)):
            raise ValueError("expected three canonical scope pins")


class ReviewStatus(str, Enum):
    WITHHELD = "withheld"
    REVIEW = "review"
    ALLOWED = "allowed_once"
    USED = "consumed"
    RECHECKED = "verification_consumed"
    CANCELED = "canceled"
    CHANGED = "scope_changed"
    EXPIRED = "expired"

    @property
    def text(self):
        return _STATUS_TEXT[self]


_STATUS_TEXT = {
    ReviewStatus.WITHHELD: "默认不读取附件做这项试验，原任务仍未给出结论。",
    ReviewStatus.REVIEW: "尚未同意。只有你选择允许，才可为这一次私有核对读取原文。",
    ReviewStatus.ALLOWED: "已允许本次候选处理读取原文一次、核对候选时重读原件一次。尚未使用许可。",
    ReviewStatus.USED: "首次读取许可已使用，只余一次同批原件复核许可。不会再次派发。",
    ReviewStatus.RECHECKED: "原件复核许可也已使用。不能再读或重试；这不表示候选已通过核验。",
    ReviewStatus.CANCELED: "已取消。此许可不能再用于读取或查看候选结果。",
    ReviewStatus.CHANGED: "任务、附件、原始答复、模型设置或访问权限已变化或无法核对。旧许可已失效。",
    ReviewStatus.EXPIRED: "这次核对已失效。没有沿用其他核对的许可。",
}


class OwnerReview:
    """One review per local owner instance, no serialization or background work.

    Tickets are opaque object identities; a stale dialog cannot cancel a newer
    review. Granting is separate from consuming. Only consume permits the first
    body read. Only consume_verification permits one same-scope body reread
    for verification, never provider dispatch. still_current checks metadata,
    never another body read. Caller must synchronize the final check with
    display, and re-read authoritative metadata at each boundary.
    """
    def __init__(self):
        self._lock = Lock()
        self._ticket = self._scope = None
        self._status = ReviewStatus.WITHHELD
        self._reason = None

    @property
    def status(self):
        with self._lock:
            return self._status

    def status_for(self, ticket):
        with self._lock:
            return self._status if ticket is not None and ticket is self._ticket else ReviewStatus.EXPIRED

    def explanation_for(self, ticket):
        with self._lock:
            if ticket is None or ticket is not self._ticket:
                return ReviewStatus.EXPIRED.text
            return self._reason or self._status.text

    def begin(self, scope):
        with self._lock:
            self._scope, self._ticket, self._reason = None, None, None
            if type(scope) is not OwnerScope:
                self._status = ReviewStatus.CHANGED
                raise ValueError("current review scope is unavailable")
            self._scope, self._ticket = scope, object()
            self._status = ReviewStatus.REVIEW
            return self._ticket

    def _matches(self, ticket, current):
        if ticket is None or ticket is not self._ticket or self._scope is None:
            return False
        if type(current) is not OwnerScope or current != self._scope:
            if type(current) is not OwnerScope:
                self._reason = "无法再核对当前选择或访问权限。旧许可已失效。"
            else:
                changes = [label for label, key in (("任务或附件批次", "batch_binding"),
                           ("本机模型设置", "model_generation"), ("原始请求或答复", "original_reference"))
                           if getattr(current, key) != getattr(self._scope, key)]
                self._reason = "、".join(changes) + "已变更。旧许可已失效。"
            self._scope, self._status = None, ReviewStatus.CHANGED
            return False
        return True

    def observe(self, ticket, current_scope):
        """Refresh scope only; never grant or consume a read."""
        with self._lock:
            self._matches(ticket, current_scope)
            return self._status if ticket is not None and ticket is self._ticket else ReviewStatus.EXPIRED

    def allow_once(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.REVIEW:
                return False
            self._status = ReviewStatus.ALLOWED
            return True

    def consume(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.ALLOWED:
                return False
            self._status = ReviewStatus.USED
            return True

    def consume_verification(self, ticket, current_scope):
        with self._lock:
            if not self._matches(ticket, current_scope) or self._status is not ReviewStatus.USED:
                return False
            self._status = ReviewStatus.RECHECKED
            return True

    def still_current(self, ticket, current_scope):
        with self._lock:
            return self._matches(ticket, current_scope) and self._status in (ReviewStatus.USED, ReviewStatus.RECHECKED)

    def cancel(self, ticket):
        with self._lock:
            if ticket is None or ticket is not self._ticket or self._scope is None:
                return False
            self._scope, self._status = None, ReviewStatus.CANCELED
            return True
