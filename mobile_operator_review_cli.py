"""Human review for an exact, temporary phone operation on the trusted console.

No command-line invocation, automatically granted authority, or transport.
Pass an actual native review, not a reconstructed request or a relay claim.
Default to denial. Do not run this prompt in a logged terminal with real data.
"""
import json
import sys
import unicodedata


def _visible_literal(value):
    # Quote and escape line/terminal controls. Keep useful Chinese/Unicode
    # text legible, but escape direction overrides and RTL reordering as
    # code points so the scope and message boundaries cannot be disguised.
    quoted = json.dumps(value, ensure_ascii=False)
    encoded = []
    for ch in quoted:
        category = unicodedata.category(ch)
        bidi = unicodedata.bidirectional(ch)
        cp = ord(ch)
        if category[0] in {"C", "M"} or (category[0] == "Z" and ch != " ") or bidi in {"R", "AL", "AN"}:
            if cp <= 0xFFFF:
                encoded.append(f"\\u{cp:04x}")
            else:
                cp -= 0x10000
                encoded.append(f"\\u{0xd800 + (cp >> 10):04x}\\u{0xdc00 + (cp & 1023):04x}")
        else:
            encoded.append(ch)
    return "".join(encoded)


_LABELS = (
    ("服务", "deployment"), ("电脑", "desktop"), ("手机", "device"),
    ("会话凭据标签", "session"), ("工作区", "workspace"), ("对话", "thread_id"),
    ("授权代次", "generation"),
)


class _Console:
    def usable(self):
        return sys.stdin.isatty() and sys.stdout.isatty()

    def write(self, line):
        print(line, flush=True)

    def read(self):
        return input("输入 APPROVE 允许本次发送和原回复读取；回车取消：")


def review_operation(operator, review, *, _terminal=None):
    """Return the grant only after a precise, explicit local operator decision."""
    from mobile_native_operation_authority import NativeOperationReview, _Operator

    if (type(operator) is not _Operator or type(review) is not NativeOperationReview
            or operator.pending(review) is not True):
        return None
    terminal = _Console() if _terminal is None else _terminal
    choice = None
    try:
        if terminal.usable() is True:
            terminal.write("手机续聊：这条消息尚未执行。")
            for caption, key in _LABELS:
                terminal.write(f"{caption}：{_visible_literal(review.scope[key])}")
            terminal.write(f"请求编号：{_visible_literal(review.operation_id)}")
            terminal.write("完整上行消息（引号和转义用于原样呈现，不是消息内容）：")
            terminal.write(_visible_literal(review.prompt))
            terminal.write("仅允许这一条新消息交给选定电脑，并读取对应回复；不共享历史、附件或记忆。")
            terminal.write("转发服务能读取这一条消息和回复；取消或超时不执行。")
            choice = terminal.read()
    except (EOFError, KeyboardInterrupt, OSError, UnicodeError):
        pass
    allowed = type(choice) is str and choice == "APPROVE"
    # The authority rechecks object identity, expiry and the exact scope.
    # A failed/closed terminal never keeps a reusable positive decision.
    return operator.confirm(review, confirmed=allowed, allow_send=allowed, allow_original_reply=allowed)
