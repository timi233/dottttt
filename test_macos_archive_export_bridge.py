"""Portable fail-closed controls, *not* macOS code-signing or APFS proof."""
import array
import ctypes
import importlib.util
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from ordinary_history_archive import ArchiveLocationRefused, ArchivePublicationUnconfirmed, encode_history

BASE = Path(__file__).resolve().parent / 'evidence' / 'desktop'
spec = importlib.util.spec_from_file_location('_qa_held_bridge', BASE/'macos_archive_export_bridge.py')
b = importlib.util.module_from_spec(spec); spec.loader.exec_module(b)
DOC = encode_history('私有样本', [('user','行一\n行二'),('assistant','仅作合成测试')])
PIN = '3a' * 20
HELPER = '/fake-package/macos_archive_capability_writer'


class Default(unittest.TestCase):
    def test_product_gate_cannot_be_configured_from_environment(self):
        with patch.object(b.sys, 'platform','darwin'), patch.object(b.ctypes,'CDLL',side_effect=AssertionError), \
                patch.dict(os.environ,{'PA_ARCHIVE_HELPER':HELPER, 'PA_ARCHIVE_PIN':PIN}):
            with self.assertRaises(ArchiveLocationRefused):
                b.export_archive(None,None,'archives','x.json',DOC)


@unittest.skipUnless(sys.platform=='linux','isolated POSIX socketpair controls only')
class Bridge(unittest.TestCase):
    def setUp(self):
        t = self.enterContext(tempfile.TemporaryDirectory()); self.root = Path(t)
        self.dest=self.root/'archives'; self.dest.mkdir(mode=0o700)
        self.a=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.d=os.open(self.dest,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.a); self.addCleanup(os.close,self.d)
        self.enterContext(patch.object(b.sys,'platform','darwin'))

    def call(self, *args, **kw):
        options = dict(anchor_fd=self.a,selected_fd=self.d,relative_directory='archives',
                       leaf='合成.json',data=DOC,helper_path=HELPER,cdhash_hex=PIN,native=None)
        options.update(kw); return b._export_from_layout(**options)

    def test_preflight_does_not_open_candidate_or_start_helper(self):
        alts=[{'relative_directory':'.'},{'relative_directory':'other'},{'leaf':'a/../b.json'},
              {'leaf':'a\\b.json'},{'leaf':'\u202e.json'},{'leaf':'.private.json'},
              {'leaf':'猫'*90+'.json'},{'data':b' '+DOC},{'data':bytearray(DOC)},
              {'cdhash_hex':'A'*40},{'cdhash_hex':'ff'},{'helper_path':'relative'},
              {'helper_path':'/tmp/../tmp/macos_archive_capability_writer'},
              {'helper_path':'/tmp/arbitrary'},{'selected_fd':self.a}]
        with patch.object(b,'_native_api',side_effect=AssertionError):
            for opts in alts:
                with self.subTest(opts=list(opts)), self.assertRaises(ValueError): self.call(**opts)
            os.set_inheritable(self.a,True)
            with self.assertRaises(ArchiveLocationRefused): self.call()
            os.set_inheritable(self.a,False)
            (self.root/'ordinary').write_text('not a dir')
            with (self.root/'ordinary').open() as f, self.assertRaises(ArchiveLocationRefused):
                self.call(anchor_fd=f.fileno())
            self.dest.rename(self.root/'stale')
            self.dest.symlink_to(self.root/'stale',target_is_directory=True)
            with self.assertRaises(ArchiveLocationRefused): self.call()

    def exercise(self, rc=0, greeting=b'M', stale=False, reject=False, want=DOC):
        received=[]; pins=[]; errors=[]; calls=[]; frames=[]; spawned=[]
        def worker(sock):
            try:
                with sock:
                    if stale:
                        self.dest.rename(self.root/'old')
                        self.dest.mkdir(mode=0o700)
                    sock.sendall(greeting)
                    raw,anc,flags,_=sock.recvmsg(1,socket.CMSG_SPACE(8))
                    if not raw:
                        return
                    assert raw==b'D' and not flags
                    assert len(anc)==1
                    lvl,typ,buf=anc[0]; assert (lvl,typ)==(socket.SOL_SOCKET,socket.SCM_RIGHTS)
                    vs=array.array('i');vs.frombytes(buf)
                    try: received.extend((os.fstat(fd).st_dev,os.fstat(fd).st_ino) for fd in vs)
                    finally:
                        for fd in vs: os.close(fd)
                    chunks=[]
                    while chunk:=sock.recv(4096): chunks.append(chunk)
                    frames.append(b''.join(chunks))
            except BaseException as e: errors.append(e)
        def start(name,pin,channel):
            calls.append('start'); pins.append((name,bytes(pin)))
            if reject: return None
            sock=socket.socket(fileno=os.dup(channel));sock.settimeout(3)
            th=threading.Thread(target=worker,args=(sock,));th.start();spawned.append(th)
            return 1
        def end(handle,ms):
            self.assertEqual(handle,1); self.assertTrue(0<=ms<=20000);calls.append('end')
            spawned[0].join(3); self.assertFalse(spawned[0].is_alive())
            return rc
        with patch.object(b,'_native_api',return_value=(start,end)):
            exc=ArchiveLocationRefused if reject or stale or greeting!=b'M' or rc==12 else \
                FileExistsError if rc==11 else ArchivePublicationUnconfirmed if rc!=0 else None
            if exc:
                with self.assertRaises(exc):self.call(data=want)
            else:self.assertIsNone(self.call(data=want))
        self.assertEqual(pins,[(HELPER.encode(),bytes.fromhex(PIN))]);self.assertEqual(errors,[])
        self.assertEqual(calls,['start'] if reject else ['start','end'])
        if not (reject or stale or greeting!=b'M'):
            self.assertEqual(received,[(os.fstat(f).st_dev,os.fstat(f).st_ino) for f in (self.a,self.d)])
            name='合成.json'.encode();self.assertEqual(frames,[
                b'PAARCHW1'+struct.pack('>HHI',8,len(name),len(want))+b'archives'+name+want])
        else:
            self.assertEqual((received,frames),([],[]))

    def test_complete_framing_and_exactly_one_finish(self): self.exercise()
    def test_occupied_refused_and_unknown_are_never_retried(self):
        for rc in (11,12,13,-9,224):
            with self.subTest(rc=rc): self.exercise(rc=rc)
    def test_launch_and_wrong_hello_release_neither_bytes_nor_directory_rights(self):
        self.exercise(reject=True);self.exercise(greeting=b'?')
    def test_changed_selection_after_hello_releases_nothing(self): self.exercise(stale=True)
    def test_unavailable_symbols_never_call_an_external_loader(self):
        with self.assertRaises(ArchiveLocationRefused):self.call(native=object())



# Exercise the real C socket/ancillary adapter. The separately substituted packet
# consumer deliberately does not touch files, and makes no APFS/SDK/signature claim.
@unittest.skipUnless(sys.platform=='linux','Linux isolated native transport control')
class NativeTransport(unittest.TestCase):
    def test_actual_directory_rights_and_invalid_frame(self):
        import shutil
        import subprocess
        if not shutil.which('cc') or not os.geteuid():
            self.skipTest('requires non-elevated compiler fixture')
        scratch=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (scratch/'adapter.c').write_bytes((BASE/'macos_archive_capability_writer.c').read_bytes())
        (scratch/'macos_archive_writer.c').write_text(r"""
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/resource.h>
#define W_REFUSE 12
static int pa_custody_policy(void){return 1;}
static int pa_custody_start_policy(void){return 0;}
static int all_write(int fd,const unsigned char *p,size_t n){return write(fd,p,n)!=(ssize_t)n;}
int main(int argc, char **argv){
 struct stat a,s,n; unsigned char buf[24];
 return (argc==3 && !fstat(atoi(argv[1]),&a) && !fstat(atoi(argv[2]),&s)
  && !fstatat(atoi(argv[1]),"archives",&n,0) && S_ISDIR(a.st_mode) && S_ISDIR(s.st_mode)
  && s.st_ino!=a.st_ino && s.st_ino==n.st_ino && s.st_dev==n.st_dev
  && read(0,buf,sizeof(buf))==(ssize_t)sizeof(buf)) ? 23 : W_REFUSE;
}
""")
        exe=scratch/'qa-writer'
        subprocess.run(['cc','-std=c11','-D_GNU_SOURCE','-Wall','-Wextra','-Werror',
                        str(scratch/'adapter.c'),'-o',str(exe)],check=True,timeout=20)
        (scratch/'archives').mkdir(mode=0o700)
        a=os.open(scratch,os.O_RDONLY|os.O_DIRECTORY)
        s=os.open(scratch/'archives',os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,a);self.addCleanup(os.close,s)
        good=b'PAARCHW1'+struct.pack('>HHI',8,6,6)+b'archives'
        for tag,rights,body,expected in ((b'D',[a,s],good,23),(b'?',[],good,12),
                (b'D',[a],good,12),(b'D',[a,s,s],good,12),
                (b'D',[a,s],good[:16]+b'elsewhere',12),(b'D',[a,s],good[:14],12)):
            with self.subTest(tag=tag,n=len(rights),size=len(body)):
                peer,child=socket.socketpair()
                with peer,child,subprocess.Popen([str(exe)],stdin=child,stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,close_fds=True) as worker:
                    child.close();peer.settimeout(3)
                    self.assertEqual(peer.recv(1),b'M')
                    # Send tag + bytes together to exercise correct stream framing.
                    anc=[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',rights))] if rights else []
                    self.assertEqual(peer.sendmsg([tag,body],anc),1+len(body))
                    peer.shutdown(socket.SHUT_WR)
                    self.assertEqual(worker.wait(timeout=3),expected)


if __name__=='__main__': unittest.main()
