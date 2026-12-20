"""Hosted synthetic QA only: validate the result of one explicit native Copy.

The parent driver has verified the exact visible menu action and its copy
acknowledgment. Return only a fixed exit status, never clipboard contents.
"""
import ctypes
from ctypes import wintypes
import os
import sys


UNAVAILABLE, UNEXPECTED, LOCAL_SCOPE_ONLY, DIRECTORY_NOT_PROVED, PRIMARY_NOT_PROVED = (2, 3, 4, 5, 6)
_MAX_BYTES = 2048

_PREFIX = "本机核对清单（不代表手机已连接）\n"
_MIDDLE = ("\n本机模型：未配置。\n"
           "配对：未启动。本窗口没有可给手机使用的配对卡。\n"
           "手机续聊：Windows 安装版还没有能连接真机的入口，证书检查通过也不能连接。\n"
           "手机上传三份文件：尚不可用。桌面仍可处理支持的文本附件。\n")
_DENIAL = "本机工作区：未能确认是否私有，未检查会话。"
_DENIAL_NEXT = "下一步：返回桌面版即可，无需更换会话、选择证书或修改工作区。"
_CHECKLISTS = {
    _PREFIX + _DENIAL + "未能确认数据目录，未检查主数据库。" + _MIDDLE +
    _DENIAL_NEXT: DIRECTORY_NOT_PROVED,
    _PREFIX + _DENIAL + "数据目录已核对，未能确认主数据库。" + _MIDDLE +
    _DENIAL_NEXT: PRIMARY_NOT_PROVED,
    _PREFIX + "本机工作区：已核对选中的会话。" + _MIDDLE +
    "下一步：保留此结果，等待安装版支持私有配对。这一步不用选证书。": LOCAL_SCOPE_ONLY,
}


def classify(data):
    # CF_UNICODETEXT is NUL-terminated UTF-16; GlobalSize may include padding.
    # Accept just the Windows line ending conversion and otherwise exact text.
    stop = next((i for i in range(0, len(data) - 1, 2) if data[i:i + 2] == b"\0\0"), None)
    if stop is None:
        return UNEXPECTED
    try:
        text = data[:stop].decode("utf-16-le").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return UNEXPECTED
    return _CHECKLISTS.get(text, UNEXPECTED)


def read_checklist(u, k, pid, panel):
    def thread(hwnd):
        owner = wintypes.DWORD()
        tid = u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)) if hwnd else 0
        return tid if owner.value == pid else 0

    tid = thread(panel)
    if not tid or not u.OpenClipboard(None):
        return UNAVAILABLE
    try:
        # Check the owner *with the clipboard open*, before requesting
        # CF_UNICODETEXT or invoking its delayed renderer. Tk can own the
        # clipboard through a hidden HWND on the same GUI thread.
        if thread(u.GetClipboardOwner()) != tid:
            return UNAVAILABLE
        data = u.GetClipboardData(13)  # CF_UNICODETEXT, no other format
        if not data:
            return UNAVAILABLE
        size = k.GlobalSize(data)
        if not 2 <= size <= _MAX_BYTES:
            return UNEXPECTED
        ptr = k.GlobalLock(data)
        if not ptr:
            return UNAVAILABLE
        try:
            return classify(ctypes.string_at(ptr, size))
        finally:
            k.GlobalUnlock(data)
    finally:
        u.CloseClipboard()


def main(args):
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted" or len(args) != 2):
        return UNAVAILABLE
    try:
        pid, panel = map(int, args)
    except ValueError:
        return UNAVAILABLE
    if not 0 < pid <= 0x7fffffff or not 0 < panel <= 0xffffffff:
        return UNAVAILABLE
    u, k = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    signatures = (
        (u.GetWindowThreadProcessId, (wintypes.HWND, ctypes.POINTER(wintypes.DWORD)), wintypes.DWORD),
        (u.GetClipboardOwner, (), wintypes.HWND),
        (u.OpenClipboard, (wintypes.HWND,), wintypes.BOOL),
        (u.CloseClipboard, (), wintypes.BOOL),
        (u.GetClipboardData, (wintypes.UINT,), wintypes.HANDLE),
        (k.GlobalSize, (wintypes.HANDLE,), ctypes.c_size_t),
        (k.GlobalLock, (wintypes.HANDLE,), ctypes.c_void_p),
        (k.GlobalUnlock, (wintypes.HANDLE,), wintypes.BOOL),
    )
    for fn, params, result in signatures:
        fn.argtypes, fn.restype = params, result
    return read_checklist(u, k, pid, panel)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
