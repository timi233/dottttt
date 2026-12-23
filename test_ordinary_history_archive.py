import json
import os
from pathlib import Path
import socket
import sqlite3
import stat
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import ordinary_history_archive as a


class HistoryCodecTest(TestCase):
    def test_portable_exact_order_and_unicode_no_private_metadata(self):
        rows = [("assistant", "Previous literal\r\n\t👩‍💻"), ("user", '你好 {"role":"system"} <b>not HTML</b>'),
                ("user", "  whitespace preserved  ")]
        with patch.object(socket, "socket", side_effect=AssertionError("model")), \
                patch.object(sqlite3, "connect", side_effect=AssertionError("store")):
            raw = a.encode_history("归档📖", rows)
            self.assertEqual(a.decode_history(raw), ("归档📖", tuple(rows)))
            self.assertEqual(json.loads(raw), {"version": 1, "format": a.FORMAT, "title": "归档📖",
                "messages": [{"role": r, "text": t} for r,t in rows]})
            self.assertEqual(a.decode_history(a.encode_history("独立记录", [])), ("独立记录", ()))

    def test_no_metadata_roles_or_hidden_controls(self):
        standard = json.loads(a.encode_history("title", [("user", "text")]))
        for key, value in (("path", "/irrelevant"), ("thread_id","A"), ("tasks", []),
                           ("format", "other"), ("version", True), ("version", 2), ("title","a\nrole"),
                           ("messages",[{"role":"user","text":"hi","id":"01"}]),
                           ("messages",[{"role":"tool","text":"hi"}]), ("messages",[{"role":"system","text":"hi"}])):
            with self.subTest(key=key,value=value), self.assertRaises(ValueError):
                a.decode_history(json.dumps({**standard,key:value}).encode())
        for text in ("abc\x00","abc\x1b[0m","text\rrewind","A\u202eB","A\u2069B","A\u2028B","\udc00","\u200d"):
            with self.subTest(text=repr(text)), self.assertRaises(ValueError):
                a.encode_history("ok",[("assistant",text)])

    def test_duplicate_keys_strict_utf8_one_document_no_recursive_or_wide_decode(self):
        for data in (b'{"format":"dottttt-chat-history","version":1,"version":1,"title":"x","messages":[]}',
                     b'{"format":"dottttt-chat-history","version":1,"title":"x",'
                     b'"messages":[{"role":"user","role":"assistant","text":"x"}]}',
                     b"[]", b"{}", b'{ "x":NaN }', b'\xff', b"\xef\xbb\xbf{}",
                     b"["*45000+b"]"*45000, b"["+b"0,"*700000+b"0]", a.encode_history("t",[])+b"{}"):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                a.decode_history(data)
        with self.assertRaises(ValueError):
            a.decode_history(bytearray(a.encode_history("t",[])))

    def test_limits_refuse_whole_history_without_trimming(self):
        rows = [("assistant","A"*16000)] * 500
        for title, bad in (("x"*161,[]), ("t", [("user","a")] * 501), ("t",[("user","a"*16001)]),
                           ("t",rows),("t",[{"role":"user","text":"str","data":"file"}])):
            with self.subTest(length=len(bad)), self.assertRaises(ValueError):
                a.encode_history(title,bad)
        self.assertEqual(len(a.decode_history(a.encode_history("t",[("user","1")] * 500))[1]),500)
        self.assertEqual(len(a.decode_history(a.encode_history("t",[("assistant","a"*16000)]))[1][0][1]),16000)


@skipUnless(a.FILE_IO_SUPPORTED, "only verified local Linux file semantics")
class HistoryDiskTest(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.dest = self.home / "my-chat.json"
        self.raw = a.encode_history("合成", [("user","from the chosen thread")])
        self.enterContext(patch.object(socket,"socket",side_effect=AssertionError("no network")))
        self.enterContext(patch.object(sqlite3,"connect",side_effect=AssertionError("no live DB")))

    def test_true_private_create_and_exact_read_never_overwrites(self):
        previous = os.umask(0)
        try:
            self.assertIsNone(a.write_archive(self.dest, self.raw))
        finally:
            os.umask(previous)
        self.assertEqual(list(self.home.iterdir()), [self.dest])
        self.assertEqual((stat.S_IMODE(self.dest.stat().st_mode),self.dest.stat().st_nlink), (0o600,1))
        self.assertEqual(self.dest.read_bytes(), self.raw)
        old = self.dest.stat()
        self.assertEqual(a.read_archive(self.dest), a.decode_history(self.raw))
        with self.assertRaises(FileExistsError): a.write_archive(self.dest, a.encode_history("new",[]))
        self.assertEqual(self.dest.read_bytes(), self.raw)
        self.assertEqual((self.dest.stat().st_ino,self.dest.stat().st_mtime_ns), (old.st_ino,old.st_mtime_ns))
        self.dest.chmod(0o400)
        self.assertEqual(a.read_archive(self.dest), a.decode_history(self.raw))

    def test_special_aliased_public_or_oversized_records_rejected(self):
        other = self.home / "elsewhere"; other.write_bytes(self.raw); other.chmod(0o600)
        for kind in ("symlink", "hardlink", "fifo", "directory", "oversize", "public", "bad"):
            with self.subTest(kind=kind):
                if kind == "symlink": self.dest.symlink_to(other)
                elif kind == "hardlink": os.link(other,self.dest)
                elif kind == "fifo": os.mkfifo(self.dest,0o600)
                elif kind == "directory": self.dest.mkdir()
                else:
                    self.dest.write_bytes((b"x"*(a.MAX_FILE_BYTES+1)) if kind == "oversize" else
                                          self.raw if kind == "public" else b"arbitrary")
                    self.dest.chmod(0o644 if kind == "public" else 0o600)
                with self.assertRaises((OSError,ValueError)): a.read_archive(self.dest)
                with self.assertRaises(FileExistsError): a.write_archive(self.dest,self.raw)
                self.dest.rmdir() if kind == "directory" else self.dest.unlink()
        self.assertEqual(other.read_bytes(), self.raw)

    def test_ownership_invalid_path_and_active_descriptor_never_open_for_read(self):
        for raw in (str(self.home) + "/../" + self.home.name + "/foo", "relative.json",
                    "//tmp/file",str(self.home) + "/a\nfile", str(self.home) + "/missing/new"):
            with self.assertRaises((OSError, ValueError)): a.write_archive(raw,self.raw)
        real = self.home/"private"; real.mkdir(mode=0o700)
        alias = self.home/"link"; alias.symlink_to(real,target_is_directory=True)
        with self.assertRaises((ValueError,OSError)): a.write_archive(alias/"file.json",self.raw)
        real.chmod(0o777)
        with self.assertRaises((ValueError,OSError)): a.write_archive(real/"file.json",self.raw)
        real.chmod(0o700)
        a.write_archive(self.dest,self.raw)
        with self.dest.open("rb"):
            with patch.object(a,"_read_fd", side_effect=AssertionError("read active selected file")):
                with self.assertRaises(ValueError): a.read_archive(self.dest)

    def test_atomic_no_replace_even_if_target_appears_during_staging(self):
        real_link = os.link
        def occupied(src, dst, **kw):
            self.dest.write_text("another legitimate file")
            return real_link(src, dst, **kw)
        with patch.object(os,"link",side_effect=occupied), self.assertRaises(FileExistsError):
            a.write_archive(self.dest,self.raw)
        self.assertEqual(list(self.home.iterdir()),[self.dest])
        self.assertEqual(self.dest.read_text(),"another legitimate file")

    def test_failure_or_stale_selection_before_publish_leaves_no_partial_artifact(self):
        with patch.object(os,"write",side_effect=OSError("no space")), self.assertRaises(OSError):
            a.write_archive(self.dest,self.raw)
        self.assertEqual(list(self.home.iterdir()),[])
        folder = self.home/"selected"; folder.mkdir(mode=0o700)
        original = self.home/"former"
        fsync = os.fsync
        def moved(fd):
            fsync(fd)
            if not original.exists():
                folder.rename(original); folder.mkdir(mode=0o700)
        with patch.object(os,"fsync",side_effect=moved), self.assertRaises((ValueError,OSError)):
            a.write_archive(folder/"selected.json",self.raw)
        self.assertFalse(list(original.iterdir()) or list(folder.iterdir()))
        with self.assertRaises(ValueError): a.write_archive(self.dest,b"arbitrary")
        self.assertFalse(self.dest.exists())

    def test_uncertain_directory_sync_retains_complete_file_and_refuses_overwrite(self):
        fsync = os.fsync
        def no_dir_sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("synthetic failure")
            fsync(fd)
        with patch.object(os,"fsync",side_effect=no_dir_sync), self.assertRaisesRegex(OSError,"无法确认"):
            a.write_archive(self.dest,self.raw)
        self.assertEqual(self.dest.read_bytes(),self.raw)
        with self.assertRaises(FileExistsError): a.write_archive(self.dest,self.raw)

    def test_read_rechecks_original_inode_after_load_before_display(self):
        a.write_archive(self.dest,self.raw)
        load = a._read_fd
        def moved(fd, size):
            raw = load(fd,size)
            self.dest.rename(self.home/"previous")
            self.dest.write_bytes(raw); self.dest.chmod(0o600)
            return raw
        with patch.object(a,"_read_fd",side_effect=moved), self.assertRaises(ValueError):
            a.read_archive(self.dest)

    def test_unknown_filesystem_or_os_fails_closed(self):
        with patch("file_watch._mount_type", return_value="nfs4"), self.assertRaises(ValueError):
            a.write_archive(self.dest, self.raw)
        with patch.object(a,"FILE_IO_SUPPORTED",False), self.assertRaises(ValueError):
            a.write_archive(self.dest,self.raw)
        self.assertFalse(self.dest.exists())
