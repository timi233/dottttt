"""Dormant in-process presenter. Plain-text display only, never recovery."""
from dataclasses import dataclass
import unicodedata

from windows_ordinary_backup_chat_projection import (
    _BACKUP_NAME, _ChatProjection, _ChatThread, _ChatMessage, _id, _selected_ids,
    _stamp, _text, _TITLE_CHARS, _MESSAGE_CHARS, _MAX_MESSAGES, _MAX_TEXT_BYTES,
)


@dataclass(frozen=True, slots=True, repr=False)
class PreviewChat:
    id: str  # Sole selection key. Titles, dates and positions can be identical.
    title: str
    created_at: str
    message_count: int
    detail: str  # Distinguishes even identical titles, dates and counts on screen.


@dataclass(frozen=True, slots=True, repr=False)
class PreviewMessage:
    speaker: str
    text: str
    created_at: str


@dataclass(frozen=True, slots=True, repr=False)
class PreviewView:
    heading: str = "聊天备份预览（只读，未恢复）"
    notice: str = "尚未选择备份。"
    backup: str = ""
    chats: tuple = ()
    selected_id: str | None = None
    messages: tuple = ()


def _literal(value, *, multiline):
    # A native plain-text value, not HTML/Markdown/Tcl source. Keep printable
    # spelling and Unicode (including emoji ZWJ); expose terminal and bidi
    # controls so stored text cannot conceal or reverse its surrounding UI.
    def safe(ch):
        if ch == "\n" and multiline:
            return ch
        if (unicodedata.category(ch) in ("Cc", "Zl", "Zp")
                or ch in "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"):
            return f"⟨U+{ord(ch):04X}⟩"
        return ch
    return "".join(map(safe, value))


def _index(result, ids):
    """Refuse partial/mixed data. Exact Python types are not proof of custody."""
    if (type(result) is not _ChatProjection or type(result.threads) is not tuple
            or len(result.threads) != len(ids) or type(result.messages) is not tuple
            or len(result.messages) > _MAX_MESSAGES):
        return None
    messages, seen = {}, set()
    previous = total = 0
    for r in result.threads:
        if (type(r) is not _ChatThread or type(r.rowid) is not int or r.rowid <= previous
                or not _id(r.id) or r.id not in ids or r.id in messages
                or not _text(r.title, _TITLE_CHARS) or not _stamp(r.created_at)):
            return None
        previous = r.rowid
        total += len(r.title.encode()) + len(r.id) + len(r.created_at)
        messages[r.id] = []
    previous = 0
    for r in result.messages:
        if (type(r) is not _ChatMessage or type(r.rowid) is not int or r.rowid <= previous
                or not _id(r.id) or r.id in seen or not _id(r.thread_id) or r.thread_id not in messages
                or type(r.role) is not str or r.role not in ("user", "assistant")
                or not _text(r.text, _MESSAGE_CHARS) or not _stamp(r.created_at)):
            return None
        seen.add(r.id)
        previous = r.rowid
        total += len(r.text.encode()) + len(r.id) + len(r.thread_id) + len(r.role) + len(r.created_at)
        if total > _MAX_TEXT_BYTES:
            return None
        messages[r.thread_id].append(r)
    return messages


class BackupChatPreview:
    """Single-owner UI-thread state; no reader, renderer, listener or callback.

    Trusted owner uses the same local ticket for the *matching* explicitly
    selected native read and completion; never accept rows or tickets from a
    client. A ticket arbitrates that one UI selection, not origin or grants.
    """

    def __init__(self):
        self.close()

    @property
    def view(self):
        return self._view

    def close(self):
        self._ticket = self._ids = self._messages = None
        self._view = PreviewView()

    def begin(self, backup, ids, *, confirmed=False):
        self.close()  # Even a cancelled or invalid replacement hides old data.
        if (confirmed is not True or type(backup) is not str
                or _BACKUP_NAME.fullmatch(backup) is None or not _selected_ids(ids)):
            return None
        self._ticket, self._ids = object(), ids
        self._view = PreviewView(backup=backup, notice="正在核对所选会话。")
        return self._ticket

    def finish(self, ticket, result):
        if ticket is None or ticket is not self._ticket or self._ids is None:
            return False
        ids, self._ids = self._ids, None  # consume even on failure
        try:
            messages = _index(result, ids)
        except UnicodeEncodeError:
            messages = None
        if messages is None:
            self._view = PreviewView(backup=self._view.backup, notice="无法预览所选会话，未更改工作区。")
            return False
        chats = tuple(
            PreviewChat(r.id, _literal(r.title, multiline=False), r.created_at, len(messages[r.id]),
                        f"会话 {index} · {len(messages[r.id])} 条消息")
            for index, r in enumerate(result.threads, 1)
        )
        self._messages = messages
        self._view = PreviewView(backup=self._view.backup, chats=chats, notice="请选择一段会话查看消息。")
        if len(chats) == 1:
            self.choose(ticket, chats[0].id)
        return True

    def back(self, ticket):
        if (ticket is None or ticket is not self._ticket or self._messages is None
                or self._view.selected_id is None):
            return False
        self._view = PreviewView(backup=self._view.backup, chats=self._view.chats,
                                 notice="请选择一段会话查看消息。")
        return True

    def choose(self, ticket, thread_id):
        if ticket is None or ticket is not self._ticket or self._messages is None:
            return False
        current = self._view
        if not _id(thread_id) or thread_id not in self._messages:
            self._view = PreviewView(backup=current.backup, chats=current.chats, notice="请选择列表中的会话。")
            return False
        rows = tuple(PreviewMessage("你" if r.role == "user" else "助手", _literal(r.text, multiline=True),
                                    r.created_at) for r in self._messages[thread_id])
        self._view = PreviewView(backup=current.backup, chats=current.chats, selected_id=thread_id,
                                 messages=rows, notice="以下是备份中的消息。" if rows else "这段会话没有消息。")
        return True
