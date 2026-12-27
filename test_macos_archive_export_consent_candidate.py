"""Linux synthetic real owner/SQLite and private bridge socket controls.
No APFS, Security.framework, Mac code execution or actual archive release.
"""
from array import array
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import socket
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from ordinary_history_archive import ArchiveLocationRefused, ArchivePublicationUnconfirmed, encode_history
from evidence.desktop import macos_archive_export_consent_candidate as candidate
from evidence.desktop import macos_archive_export_bridge as bridge
import test_ordinary_history_snapshot as projection


@unittest.skipUnless(sys.platform == 'linux', 'private Linux owner/SQLite and IPC control')
class ReviewedExport(unittest.TestCase):
    def setUp(self):
        # Real stock Linux owner, actual SQLite transaction and independently
        # rendered witness, adapted only in this fixture. No Mac activation.
        projection.ProjectionTests.setUp(self)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.dest = self.root/'archives'; self.dest.mkdir(mode=0o700)
        self.anchor = os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.selected = os.open(self.dest,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.anchor);self.addCleanup(os.close,self.selected)
        self.token = object()
        def snapshot():
            (thread,epoch,stamp,rows),title,messages = self.src._read()
            return candidate.ExportSnapshot(thread,epoch,stamp,rows,title,messages)
        self.snapshot = snapshot
        self.consent = candidate.ExportConsentSession(snapshot_reader=snapshot,
            current_owner=lambda:self.token if self.owner._profile() else None,
            anchor_fd=self.anchor,selected_fd=self.selected,anchor_absolute=str(self.root))
        self.addCleanup(self.consent.cancel)

    def review(self,leaf='selected.json'):
        review=self.consent.prepare(leaf,explicit=True)
        self.assertIsNotNone(review)
        return review

    def permit(self,leaf='selected.json'):
        shown=self.review(leaf)
        permit=self.consent.confirm(shown,confirmed=True)
        self.assertIsNotNone(permit)
        return permit

    def handoff(self,permit):
        return self.consent._handoff_reviewed_fixture(permit,
            helper_path='/fixture/macos_archive_capability_writer',cdhash_hex='3a'*20,native=None)

    def changed(self):
        self.store.append(self.a,"assistant","晚到合成回复")
        self.view=(*self.view[:3],self.view[3]+(("assistant","晚到合成回复"),))

    def test_review_exact_current_owner_and_canonical_bytes_no_io(self):
        original=self.view
        review=self.review()
        data=encode_history(original[2],original[3])
        self.assertEqual((review.thread_id,review.selection_epoch,review.title,review.messages,
                          review.anchor_absolute,review.leaf,review.byte_count,review.sha256),
                         (*original,str(self.root),'selected.json',len(data),sha256(data).hexdigest()))
        self.assertTrue(self.consent.pending(review))
        self.assertIsNone(self.consent.confirm(replace(review),confirmed=True))
        self.assertTrue(self.consent.pending(review))
        self.assertEqual(list(self.dest.iterdir()),[])
        p=self.consent.confirm(review,confirmed=True)
        self.assertIsNotNone(p)
        self.assertFalse(self.consent.pending(review))
        self.assertIsNone(self.consent.confirm(review,confirmed=True))
        self.assertFalse(self.consent.dismiss(review))
        self.assertEqual(list(self.dest.iterdir()),[])
        self.assertEqual(self.store.history(self.b)[0]['text'],'别的会话不可导出')

    def test_old_review_dismiss_and_expiry_do_not_promote_or_consume_new_review(self):
        old=self.review(); new=self.review('other.json')
        self.assertFalse(self.consent.dismiss(old))
        self.assertIsNone(self.consent.confirm(old,confirmed=True))
        self.assertTrue(self.consent.pending(new))
        with patch.object(candidate,"monotonic",return_value=self.consent._deadline+1):
            self.assertFalse(self.consent.pending(new))
            self.assertIsNone(self.consent.confirm(new,confirmed=True))
        self.assertIsNone(self.consent.confirm(new,confirmed=True))
        r=self.review()
        self.assertIsNone(self.consent.confirm(r,confirmed=False))
        self.assertFalse(self.consent.pending(r))
        r=self.review()
        self.assertTrue(self.consent.dismiss(r))
        self.assertIsNone(self.consent.confirm(r,confirmed=True))

    def test_same_title_other_selection_epoch_and_owner_replacements(self):
        original=self.view
        for changed in ((self.b,original[1]+1,original[2],(("assistant","别的会话不可导出"),)),
                        (self.a,original[1]+1,*original[2:])):
            review=self.review()
            self.view=changed
            self.assertIsNone(self.consent.confirm(review,confirmed=True))
            self.view=original
            self.assertIsNone(self.consent.confirm(review,confirmed=True))
        r=self.review(); old=self.token; self.token=object()
        self.assertIsNone(self.consent.confirm(r,confirmed=True))
        self.token=old
        self.assertIsNone(self.consent.confirm(r,confirmed=True))

    def test_same_visible_text_but_new_database_row_identity_invalidates(self):
        review=self.review()
        before=self.store.history(self.a)
        # Actual ordinary row identity changes; the rendered text and epoch
        # still look exactly alike. No replacement text can rescue old review.
        self.c.execute("UPDATE assistant_messages SET rowid=rowid+100 WHERE thread_id=?",(self.a,))
        self.assertEqual(self.store.history(self.a),before)
        self.assertIsNone(self.consent.confirm(review,confirmed=True))
        self.assertIsNotNone(self.review())

    def test_occupied_leaf_and_directory_swap_restore_fail_closed(self):
        review=self.review()
        (self.dest/'selected.json').write_bytes(b'untouched')
        self.assertIsNone(self.consent.confirm(review,confirmed=True))
        self.assertEqual((self.dest/'selected.json').read_bytes(),b'untouched')
        self.assertIsNone(self.consent.prepare('selected.json',explicit=True))
        r=self.review('other.json')
        renamed=self.root/'old'
        self.dest.rename(renamed);self.dest.mkdir(mode=0o700)
        self.dest.rmdir();renamed.rename(self.dest)
        self.assertIsNone(self.consent.confirm(r,confirmed=True))
        self.assertEqual(list(self.dest.iterdir()),[self.dest/'selected.json'])

    def test_unsafe_names_and_different_live_permits_never_dispatch(self):
        for name in ('../x.json','x.txt','.hidden.json','x\0.json','猫'*90+'.json'):
            self.assertIsNone(self.consent.prepare(name,explicit=True))
        old=self.permit(); current=self.permit('new.json')
        with patch.object(bridge,'_native_api',side_effect=AssertionError('must not start')):
            with self.assertRaises(ArchiveLocationRefused):self.handoff(old)
            self.consent.cancel()
            with self.assertRaises(ArchiveLocationRefused):self.handoff(current)
        self.assertEqual(list(self.dest.iterdir()),[])

    def wire(self,permit,*,at_ack=None,on_exit=None,rc=0):
        """A real private socketpair receives rights/anchor/packet, not a Mac writer."""
        calls,frames,errors,threads=[],[],[],[]
        def exact(sock,n):
            raw=b''
            while len(raw)<n:
                part=sock.recv(n-len(raw))
                if not part:raise AssertionError('short fixture envelope')
                raw+=part
            return raw
        def worker(sock):
            try:
                with sock:
                    sock.sendall(b'M')
                    marker,anc,flags,_=sock.recvmsg(1,socket.CMSG_SPACE(8))
                    self.assertEqual(marker,b'D')
                    self.assertEqual(flags,0)
                    self.assertEqual(len(anc),1)
                    level,kind,body=anc[0]
                    self.assertEqual((level,kind),(socket.SOL_SOCKET,socket.SCM_RIGHTS))
                    ids=array('i');ids.frombytes(body)
                    try:
                        self.assertEqual([os.fstat(fd).st_ino for fd in ids],
                                         [os.fstat(self.anchor).st_ino,os.fstat(self.selected).st_ino])
                    finally:
                        for fd in ids:os.close(fd)  # actual borrowed directory rights only
                    header=exact(sock,10)
                    self.assertEqual(header[:8],b'PAANCHR1')
                    self.assertEqual(exact(sock,struct.unpack('>H',header[8:])[0]),os.fsencode(self.root))
                    sock.sendall(b'A')
                    parts=[]
                    while part:=sock.recv(4096):parts.append(part)
                    frames.append(b''.join(parts))
            except BaseException as e:errors.append(e)
        def start(name,pin,channel):
            calls.append('start')
            sock=socket.socket(fileno=os.dup(channel));sock.settimeout(4)
            t=Thread(target=worker,args=(sock,),daemon=True);threads.append(t);t.start()
            return 1
        def attest(handle):
            calls.append('attest')
            if calls.count('attest')==2 and at_ack:at_ack()
            return 0
        def finish(handle,ms):
            calls.append('finish')
            threads[0].join(4)
            self.assertFalse(threads[0].is_alive())
            if on_exit:on_exit()
            return rc
        error=None
        with patch.object(bridge.sys,'platform','darwin'),patch.object(bridge,'_native_api',return_value=(start,attest,finish)):
            try:self.handoff(permit)
            except (ArchiveLocationRefused,ArchivePublicationUnconfirmed,FileExistsError) as e:error=e
        self.assertEqual(errors,[])
        return error,calls,frames

    def test_one_exact_handoff_to_real_private_socket_and_never_second_attempt(self):
        p=self.permit()
        data=encode_history(self.view[2],self.view[3])
        err,calls,frames=self.wire(p)
        self.assertIsNone(err)
        self.assertEqual(calls,['start','attest','attest','finish'])
        name=b'selected.json'
        self.assertEqual(frames,[b'PAARCHW1'+struct.pack('>HHI',8,len(name),len(data))+b'archives'+name+data])
        self.assertEqual(list(self.dest.iterdir()),[])  # transport control, not publication
        with patch.object(bridge,'_native_api',side_effect=AssertionError('no replay')):
            with self.assertRaises(ArchiveLocationRefused):self.handoff(p)

    def test_source_changed_or_cancelled_after_native_ack_discloses_no_body(self):
        for change in (self.consent.cancel,self.changed):
            p=self.permit()
            err,calls,frames=self.wire(p,at_ack=change)
            self.assertIsInstance(err,ArchiveLocationRefused)
            self.assertEqual(calls,['start','attest','attest','finish'])
            self.assertEqual(frames,[b''])
            self.assertEqual(list(self.dest.iterdir()),[])
        self.assertEqual(self.store.history(self.a)[-1]['text'],'晚到合成回复')

    def test_post_body_source_or_cancel_makes_synthetic_success_nonreplayable_unknown(self):
        for change in (self.consent.cancel,self.changed):
            p=self.permit()
            err,calls,frames=self.wire(p,on_exit=change)
            self.assertIsInstance(err,ArchivePublicationUnconfirmed)
            self.assertEqual(calls,['start','attest','attest','finish'])
            self.assertTrue(frames[0].startswith(b'PAARCHW1'))
            with patch.object(bridge,'_native_api',side_effect=AssertionError('no retry')):
                with self.assertRaises(ArchiveLocationRefused):self.handoff(p)

    def test_public_mac_entry_remains_hard_disabled_even_after_review(self):
        p=self.permit()
        with patch.object(bridge.sys,'platform','darwin'):
            with self.assertRaises(ArchiveLocationRefused):
                bridge.export_archive(self.anchor,self.selected,'archives','selected.json',
                    encode_history(self.view[2],self.view[3]),anchor_absolute=str(self.root))
        self.assertEqual(list(self.dest.iterdir()),[])
