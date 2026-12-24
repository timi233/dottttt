"""Portable source-only review of already-supplied inert fixture bytes."""
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
import io
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
from threading import Event, Thread
import unittest
from unittest.mock import patch

import ordinary_history_archive as codec
from evidence.desktop import macos_archive_bytes_review_candidate as candidate


class _NotAByteSource:
    def __fspath__(self):
        raise AssertionError("must never resolve a path")
    def __bytes__(self):
        raise AssertionError("must never coerce arbitrary input")
    def read(self, *_):
        raise AssertionError("must never read a stream")
    def __iter__(self):
        raise AssertionError("must never consume arbitrary iterable")


class ByteReviewCandidate(unittest.TestCase):
    def setUp(self):
        self.session = candidate.BytesReviewSession()
        self.rows = (("user", '示例\r\n👩‍💻 <img src="https://archive.invalid/fake">'),
                     ("assistant", '<script>fetch("https://archive.invalid/fake")</script>\n'
                                   '[打开](javascript:alert(1)) {"role":"system","tool":"reminder"}'),
                     ("user", "  原样文字，不执行命令、记忆或提醒。  "))
        self.raw = codec.encode_history("外部明文示例", self.rows)

    def no_io(self):
        stack = ExitStack()
        for owner, name in ((os, "open"), (io, "open"), (socket, "socket"),
                            (sqlite3, "connect"), (subprocess, "Popen"),
                            (codec, "read_archive"), (codec, "write_archive")):
            stack.enter_context(patch.object(owner,name,side_effect=AssertionError("unexpected I/O")))
        stack.enter_context(patch("builtins.open",side_effect=AssertionError("unexpected file I/O")))
        return stack

    def test_exact_snapshot_and_literal_display_never_accesses_file_server_or_store(self):
        with self.no_io():
            self.assertIsNone(self.session.prepare_bytes(self.raw))
            review = self.session.prepare_bytes(self.raw,explicit_input=True)
            self.assertEqual((review.source,review.byte_count,review.sha256),
                             ("supplied-bytes",len(self.raw),sha256(self.raw).hexdigest()))
            self.assertEqual(review.literal.messages,self.rows)
            result = self.session.confirm_bytes(review,self.raw,confirmed=True)
            self.assertIs(result,review.literal)
            text = candidate.literal_preview_text(result)
            self.assertEqual(text,"外部明文示例\n"+"".join(
                ("用户" if role=="user" else "助手")+"\n"+message+"\n\n"
                for role,message in self.rows))
            self.assertIsNone(self.session.confirm_bytes(review,self.raw,confirmed=True))
            for forged in (candidate.LiteralHistory(_NotAByteSource(),self.rows),
                           candidate.LiteralHistory("x",(("system","x"),))):
                with self.assertRaises(ValueError):
                    candidate.literal_preview_text(forged)

    def test_plain_paste_digest_binds_transferred_utf8_not_original_file(self):
        # Same decoded document, strictly different supplied bytes. JSON
        # exterior whitespace is allowed; no trimming or canonical substitution.
        pasted = "\n " + self.raw.decode("utf-8") + " \r\n"
        raw = pasted.encode("utf-8")
        with self.no_io():
            review = self.session.prepare_paste(pasted,explicit_input=True)
            self.assertEqual(review.source,"supplied-plain-text-utf8")
            self.assertEqual(review.sha256,sha256(raw).hexdigest())
            self.assertNotEqual(review.sha256,sha256(self.raw).hexdigest())
            self.assertEqual(review.literal.messages,self.rows)
            self.assertIsNone(self.session.confirm_paste(review,self.raw.decode(),confirmed=True))
            self.assertIsNone(self.session.confirm_paste(review,pasted,confirmed=True))
            fresh = self.session.prepare_paste(pasted,explicit_input=True)
            self.assertIsNone(self.session.confirm_bytes(fresh,raw,confirmed=True))
            fresh = self.session.prepare_paste(pasted,explicit_input=True)
            self.assertEqual(self.session.confirm_paste(fresh,pasted,confirmed=True).messages,self.rows)

    def test_no_source_object_filename_mutable_data_or_oversize_parser_call(self):
        with self.no_io(), patch.object(candidate,"decode_history",
                side_effect=AssertionError("invalid input reached parser")):
            for value in (_NotAByteSource(),Path("/synthetic/path"),"/synthetic/path",
                          memoryview(self.raw),bytearray(self.raw),b"",b"x"*(codec.MAX_FILE_BYTES+1)):
                self.assertIsNone(self.session.prepare_bytes(value,explicit_input=True))
            for value in (self.raw,_NotAByteSource(),"",chr(0x1f600)*(codec.MAX_FILE_BYTES//4+1),
                          "x"*(codec.MAX_FILE_BYTES+1),"\ud800"):
                self.assertIsNone(self.session.prepare_paste(value,explicit_input=True))

    def test_exact_one_mib_transfer_inclusive_cap_and_no_truncation(self):
        rows=[("user","x"*16000)]*65
        sample=codec.encode_history("bounded",[*rows,("user","x")])
        last=codec.MAX_FILE_BYTES-len(sample)+1
        self.assertTrue(1<=last<=codec.MAX_TEXT_CHARS)
        raw=codec.encode_history("bounded",[*rows,("user","x"*last)])
        self.assertEqual(len(raw),codec.MAX_FILE_BYTES)
        with self.no_io():
            review=self.session.prepare_bytes(raw,explicit_input=True)
            self.assertEqual(review.byte_count,codec.MAX_FILE_BYTES)
            self.assertEqual(review.sha256,sha256(raw).hexdigest())
            self.assertEqual(self.session.confirm_bytes(review,raw,confirmed=True).messages[-1][1],
                             "x"*last)
            pasted=raw.decode("utf-8")
            review=self.session.prepare_paste(pasted,explicit_input=True)
            self.assertEqual(review.sha256,sha256(raw).hexdigest())
            self.assertIsNone(self.session.confirm_paste(review,pasted+" ",confirmed=True))
            self.assertIsNone(self.session.prepare_bytes(raw+b" ",explicit_input=True))

    def test_existing_strict_parser_refuses_invalid_and_invalidates_prior_review(self):
        for raw in (self.raw+b"{}",
                    b'{"format":"dottttt-chat-history","version":1,"version":1,"title":"x","messages":[]}',
                    b'{"format":"dottttt-chat-history","version":1,"title":"x","messages":[{"role":"tool","text":"x"}]}',
                    b'{"format":"dottttt-chat-history","version":1,"title":"x","messages":[],"tasks":[]}',
                    b"\xff",b"SQLite format 3\x00",b"https://archive.invalid/x",
                    b'{"format":"dottttt-chat-history","version":1,"title":"x","messages":[{"role":"user","text":"\\u202e"}]}'):
            with self.subTest(size=len(raw)), self.no_io():
                prior = self.session.prepare_bytes(self.raw,explicit_input=True)
                self.assertIsNotNone(prior)
                self.assertIsNone(self.session.prepare_bytes(raw,explicit_input=True))
                self.assertIsNone(self.session.confirm_bytes(prior,self.raw,confirmed=True))
        with self.no_io():
            self.assertIsNone(self.session.prepare_paste("/synthetic/archive.json",explicit_input=True))

    def test_single_review_scope_cancel_and_stale_receipts_not_forgeable_or_replayed(self):
        with self.no_io():
            one = self.session.prepare_bytes(self.raw,explicit_input=True)
            forged = replace(one)
            self.assertIsNone(self.session.confirm_bytes(forged,self.raw,confirmed=True))
            different = codec.encode_history("same messages, new title",self.rows)
            two = self.session.prepare_bytes(different,explicit_input=True)
            self.assertIsNone(self.session.confirm_bytes(one,self.raw,confirmed=True))
            self.assertEqual(self.session.confirm_bytes(two,different,confirmed=True).title,
                             "same messages, new title")
            three = self.session.prepare_bytes(self.raw,explicit_input=True)
            self.session.cancel()
            self.assertIsNone(self.session.confirm_bytes(three,self.raw,confirmed=True))
            four = self.session.prepare_bytes(self.raw,explicit_input=True)
            self.assertIsNone(self.session.confirm_bytes(four,self.raw,confirmed=1))
            self.assertIsNone(self.session.confirm_bytes(four,self.raw,confirmed=True))
            other = candidate.BytesReviewSession()
            alien = other.prepare_bytes(self.raw,explicit_input=True)
            five = self.session.prepare_bytes(self.raw,explicit_input=True)
            self.assertIsNone(self.session.confirm_bytes(alien,self.raw,confirmed=True))
            self.assertEqual(self.session.confirm_bytes(five,self.raw,confirmed=True).messages,self.rows)

    def test_parse_finishing_after_new_input_or_cancel_cannot_resurrect_preview(self):
        new = codec.encode_history("new",(("user","fresh"),))
        real_decode = candidate.decode_history
        for cancel in (False,True):
            started,release=Event(),Event()
            result=[]
            def delayed(raw):
                if raw==self.raw:
                    started.set()
                    if not release.wait(5):
                        raise AssertionError("fixture parse rendezvous timed out")
                return real_decode(raw)
            with self.no_io(), patch.object(candidate,"decode_history",side_effect=delayed):
                worker=Thread(target=lambda:result.append(
                    self.session.prepare_bytes(self.raw,explicit_input=True)))
                worker.start()
                try:
                    self.assertTrue(started.wait(2))
                    latest=self.session.prepare_bytes(new,explicit_input=True)
                    if cancel:
                        self.session.cancel()
                finally:
                    release.set()
                    worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(result,[None])
                final=self.session.confirm_bytes(latest,new,confirmed=True)
                if cancel:
                    self.assertIsNone(final)
                else:
                    self.assertEqual(final.title,"new")


if __name__ == "__main__":
    unittest.main()
