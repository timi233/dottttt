"""Unshipped Darwin archive writer candidate; trusted local QA caller only.

Consumes two already-held directory witnesses, not an arbitrary save path.
The canonical codec runs before the isolated filesystem helper sees any data;
the fixed sibling executable is built from reviewed source in a private QA
directory. No shell, user device, archive importer, app wiring or fallback.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import unicodedata

from ordinary_history_archive import (ArchiveLocationRefused, ArchivePublicationUnconfirmed,
                                      decode_history, encode_history)


def _names(directory, leaf):
    def component(s):
        return (type(s) is str and s not in ('', '.', '..') and len(s.encode('utf-8', 'strict')) <= 255
                and not any(c in '/:\\' or unicodedata.category(c) in ('Cc','Cf','Cs','Zl','Zp') for c in s))
    if (type(directory) is not str or not directory or len(directory) > 1023 or
            (directory != '.' and (len(parts := directory.split('/')) > 16 or not all(map(component, parts)))) or
            not component(leaf) or leaf.startswith('.') or not leaf.endswith('.json')):
        raise ArchiveLocationRefused("请选择已核对的本机目录和新的 .json 归档名称。")
    path = directory.encode('utf-8')
    if len(path) > 1023:
        raise ArchiveLocationRefused("所选目录过长。")
    return path, leaf.encode('utf-8')


def write_archive(anchor_fd, selected_fd, relative_directory, leaf, data):
    """Publish one canonical archive or refuse. Never overwrite or automatically retry."""
    if sys.platform != 'darwin':
        raise ArchiveLocationRefused("这个未发布的候选仅支持 macOS。")
    title, rows = decode_history(data)
    if encode_history(title, rows) != data:
        raise ValueError("归档必须是标准的完整格式。")
    rel, name = _names(relative_directory, leaf)
    packet = b'PAARCHW1' + struct.pack('>HHI', len(rel), len(name), len(data)) + rel + name + data
    # Never dup and close a non-directory descriptor in the parent process:
    # doing so to an application SQLite inode could release its POSIX locks.
    for fd in (anchor_fd, selected_fd):
        if type(fd) is not int or fd < 3 or not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise ArchiveLocationRefused("没有可用的本机目录选择。")
    helper = Path(__file__).resolve().with_name("macos_archive_writer_helper")
    try:
        p, h = helper.parent.stat(), helper.lstat()
        if (p.st_uid != os.geteuid() or stat.S_IMODE(p.st_mode) != 0o700 or not stat.S_ISREG(h.st_mode)
                or h.st_uid != p.st_uid or h.st_nlink != 1 or h.st_mode & 0o7022 or not h.st_mode & 0o100):
            raise OSError()
    except OSError:
        raise ArchiveLocationRefused("未找到私有目录中的已准备写入助手。") from None
    with ExitStack() as held:
        if anchor_fd == selected_fd:
            selected_fd = os.dup(anchor_fd)
            held.callback(os.close, selected_fd)
        try:
            child = subprocess.run([str(helper), str(anchor_fd), str(selected_fd)], input=packet,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env={'LC_ALL':'C'}, cwd='/', close_fds=True,
                                   pass_fds=(anchor_fd, selected_fd), timeout=20, check=False)
        except subprocess.TimeoutExpired:
            raise ArchivePublicationUnconfirmed("操作超时，请先核对所选文件；不会重试。") from None
        except OSError:
            # Includes startup/IPC errors. Never infer the target is absent.
            raise ArchivePublicationUnconfirmed("无法确认助手操作结果，请先核对所选文件。") from None
    if child.returncode == 0:
        return
    if child.returncode == 11:
        raise FileExistsError("目标已存在，没有覆盖。")
    if child.returncode == 12:
        raise ArchiveLocationRefused("未发布归档：本机 APFS、目录权限、有效内容或稳定性未通过核验。")
    raise ArchivePublicationUnconfirmed("无法确认是否已成功保存，请先核对所选文件；不会重试。")
