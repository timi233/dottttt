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
                patch.dict(os.environ,{'PA_ARCHIVE_HELPER':HELPER, 'PA_ARCHIVE_PIN':PIN}), \
                patch.object(b,'_BUILD_HELPER',HELPER), patch.object(b,'_BUILD_CDHASH',PIN):
            with self.assertRaises(ArchiveLocationRefused):
                b.export_archive(None,None,'archives','x.json',DOC,anchor_absolute=None)


@unittest.skipUnless(sys.platform=='linux','isolated POSIX socketpair controls only')
class Bridge(unittest.TestCase):
    def setUp(self):
        t = self.enterContext(tempfile.TemporaryDirectory()); self.root = Path(t)/'workspace'
        self.root.mkdir(mode=0o700)
        self.dest=self.root/'archives'; self.dest.mkdir(mode=0o700)
        self.a=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
        self.d=os.open(self.dest,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.a); self.addCleanup(os.close,self.d)
        self.enterContext(patch.object(b.sys,'platform','darwin'))

    def call(self, *args, **kw):
        options = dict(anchor_fd=self.a,selected_fd=self.d,relative_directory='archives',
                       leaf='合成.json',data=DOC,helper_path=HELPER,cdhash_hex=PIN,native=None,anchor_absolute=self.root)
        options.update(kw); return b._export_from_layout(**options)

    def test_preflight_does_not_open_candidate_or_start_helper(self):
        alts=[{'relative_directory':'.'},{'relative_directory':'other'},{'leaf':'a/../b.json'},
              {'leaf':'a\\b.json'},{'leaf':'\u202e.json'},{'leaf':'.private.json'},
              {'leaf':'猫'*90+'.json'},{'data':b' '+DOC},{'data':bytearray(DOC)},
              {'cdhash_hex':'A'*40},{'cdhash_hex':'ff'},{'helper_path':'relative'},
              {'helper_path':'/tmp/../tmp/macos_archive_capability_writer'},
              {'helper_path':'/tmp/arbitrary'},{'selected_fd':self.a},
              {'anchor_absolute':'.'},{'anchor_absolute':self.root/'archives'},
              {'anchor_absolute':'/tmp//workspace'},{'anchor_absolute':'/tmp/../workspace'},
              {'anchor_absolute':'/tmp/'+'z'*1024},{'anchor_absolute':None}]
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

    def exercise(self, rc=0, greeting=b'M', stale=False, reject=False, want=DOC,
                 ready=b'A', move=None, mismatch_at=None):
        received=[]; pins=[]; errors=[]; calls=[]; frames=[]; spawned=[]; claims=[]; attestations=[]
        def relocate():
            self.root.rename(self.root.parent/'moved')
            self.root.mkdir(mode=0o700)
            (self.root/'archives').mkdir(mode=0o700)
        def exact(sock,n):
            result=b''
            while len(result)<n:
                chunk=sock.recv(n-len(result))
                assert chunk
                result+=chunk
            return result
        def worker(sock):
            try:
                with sock:
                    if stale:
                        self.dest.rename(self.root/'old')
                        self.dest.mkdir(mode=0o700)
                    if move=='before-rights': relocate()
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
                    header=exact(sock,10)
                    claims.append(header+exact(sock,struct.unpack('>H',header[8:])[0]))
                    if move=='after-rights':
                        relocate()
                    sock.sendall(ready)  # even a stale worker claiming ready cannot override parent check
                    chunks=[]
                    while chunk:=sock.recv(4096): chunks.append(chunk)
                    frames.append(b''.join(chunks))
                    if move=='after-payload': relocate()
            except BaseException as e: errors.append(e)
        def start(name,pin,channel):
            calls.append('start'); pins.append((name,bytes(pin)))
            if reject: return None
            sock=socket.socket(fileno=os.dup(channel));sock.settimeout(3)
            th=threading.Thread(target=worker,args=(sock,));th.start();spawned.append(th)
            return 1
        def attest(handle):
            self.assertEqual(handle,1)
            calls.append('attest')
            attestations.append(handle)
            return 12 if len(attestations)==mismatch_at else 0
        def end(handle,ms):
            self.assertEqual(handle,1); self.assertTrue(0<=ms<=20000);calls.append('end')
            spawned[0].join(3); self.assertFalse(spawned[0].is_alive())
            return rc
        with patch.object(b,'_native_api',return_value=(start,attest,end)):
            exc=ArchiveLocationRefused if (reject or stale or greeting!=b'M' or rc==12 or ready!=b'A'
                or move in ('before-rights','after-rights') or mismatch_at) else \
                FileExistsError if rc==11 else ArchivePublicationUnconfirmed if rc!=0 or move=='after-payload' else None
            if exc:
                with self.assertRaises(exc):self.call(data=want)
            else:self.assertIsNone(self.call(data=want))
        self.assertEqual(pins,[(HELPER.encode(),bytes.fromhex(PIN))]);self.assertEqual(errors,[])
        # Attestation must happen before either capability or payload release.
        expected_checks=0 if reject or greeting!=b'M' else 1
        if expected_checks and not (stale or move=='before-rights' or mismatch_at==1 or ready!=b'A'):
            expected_checks=2
        self.assertEqual(calls,['start'] if reject else ['start']+['attest']*expected_checks+['end'])
        if not (reject or stale or greeting!=b'M' or move=='before-rights' or mismatch_at==1):
            self.assertEqual(received,[(os.fstat(f).st_dev,os.fstat(f).st_ino) for f in (self.a,self.d)])
            raw=os.fsencode(self.root)
            self.assertEqual(claims,[b'PAANCHR1'+struct.pack('>H',len(raw))+raw])
            name='合成.json'.encode()
            self.assertEqual(frames,[b''] if ready!=b'A' or move=='after-rights' or mismatch_at==2 else [
                b'PAARCHW1'+struct.pack('>HHI',8,len(name),len(want))+b'archives'+name+want])
        else:
            self.assertEqual((received,frames,claims),([],[],[]))

    def test_complete_framing_and_exactly_one_finish(self): self.exercise()
    def test_occupied_refused_and_unknown_are_never_retried(self):
        for rc in (11,12,13,-9,224):
            with self.subTest(rc=rc): self.exercise(rc=rc)
    def test_launch_and_wrong_hello_release_neither_bytes_nor_directory_rights(self):
        self.exercise(reject=True);self.exercise(greeting=b'?')
    def test_changed_selection_after_hello_releases_nothing(self): self.exercise(stale=True)
    def test_worker_cannot_release_archive_before_fixed_origin_ack(self): self.exercise(ready=b'?')
    def test_moved_workspace_after_launch_but_before_rights(self): self.exercise(move='before-rights')
    def test_moved_workspace_between_rights_and_payload(self): self.exercise(move='after-rights')
    def test_moved_workspace_after_native_success_is_unconfirmed(self): self.exercise(move='after-payload')
    def test_wrong_live_identity_at_ready_releases_no_rights_or_data(self):
        self.exercise(mismatch_at=1)
    def test_changed_live_identity_after_directory_ack_releases_no_content(self):
        self.exercise(mismatch_at=2)
    def test_unavailable_symbols_never_call_an_external_loader(self):
        with self.assertRaises(ArchiveLocationRefused):self.call(native=object())
        class OldABI:
            def launch(*args): raise AssertionError('old ABI must not start')
            def finish(*args): raise AssertionError('old ABI must not start')
            pa_archive_launch_v1 = staticmethod(launch)
            pa_archive_finish_v1 = staticmethod(finish)
        with self.assertRaises(ArchiveLocationRefused):self.call(native=OldABI())



# Exercise the actual native adapter AND writer C state machine. These
# Linux-only test shims substitute unavailable filesystem APIs, not IPC or
# policy/receipt transitions. They are NOT evidence for macOS or APFS.
@unittest.skipUnless(sys.platform=='linux','Linux isolated native transport control')
class NativeTransport(unittest.TestCase):
    def test_actual_directory_rights_anchor_relocation_and_invalid_frame(self):
        import shutil
        import subprocess
        from test_macos_archive_writer_candidate import _CLONE
        if not shutil.which('cc') or not os.geteuid():
            self.skipTest('requires non-elevated compiler fixture')
        scratch=Path(self.enterContext(tempfile.TemporaryDirectory()))
        (scratch/'adapter.c').write_bytes((BASE/'macos_archive_capability_writer.c').read_bytes())
        (scratch/'macos_archive_writer.c').write_bytes((BASE/'macos_archive_writer.c').read_bytes())
        (scratch/'sys').mkdir()
        (scratch/'sys'/'clonefile.h').write_text(_CLONE)
        (scratch/'macos_archive_custody.h').write_text(r"""
#include <string.h>
#include <stdlib.h>
#include <stdio.h>
#include <unistd.h>
#include <fcntl.h>
#include <limits.h>
#include <sys/stat.h>
#include <sys/resource.h>
#define st_flags st_gid
#define st_gen st_rdev
#define st_ctimespec st_ctim
#define st_mtimespec st_mtim
static int test_clone_calls=0;
struct pa_archive_dir {int a,parent; char anchor_location[PATH_MAX];};
static int path_for(int fd,char *path){
 char proc[64];
 snprintf(proc,sizeof(proc),"/proc/self/fd/%d",fd);
 ssize_t n=readlink(proc,path,PATH_MAX-1);
 if(n<=0||n==PATH_MAX-1)return -1;
 path[n]=0;return 0;
}
static int pa_custody_policy(void){return 1;}
static int pa_custody_start_policy(void){return 0;}
static int pa_archive_dir_check(const struct pa_archive_dir *d){
 struct stat a,s,n; char path[PATH_MAX];
 return path_for(d->a,path) || strcmp(path,d->anchor_location)
   || fstat(d->a,&a) || fstat(d->parent,&s)
   || fstatat(d->a,"archives",&n,AT_SYMLINK_NOFOLLOW)
   || !S_ISDIR(a.st_mode) || !S_ISDIR(s.st_mode)
   || s.st_ino==a.st_ino || s.st_ino!=n.st_ino || s.st_dev!=n.st_dev;
}
static int pa_archive_dir_open(struct pa_archive_dir *d,int a,int b,const char *rel) {
 d->a=a;d->parent=b;
 return strcmp(rel,"archives") || path_for(a,d->anchor_location) || pa_archive_dir_check(d);
}
static int pa_archive_parent(const struct pa_archive_dir *d){return d->parent;}
static void pa_archive_dir_close(struct pa_archive_dir *d){(void)d;}
static int pa_archive_file_check(const struct pa_archive_dir *d,int fd,int n){
 struct stat x;
 return pa_archive_dir_check(d) || fstat(fd,&x) || !S_ISREG(x.st_mode)
   || (x.st_mode&07777)!=0600 || x.st_nlink!=(nlink_t)n;
}
""")
        exe=scratch/'qa-writer'
        subprocess.run(['cc','-std=c11','-D_GNU_SOURCE','-Wall','-Wextra','-Werror',
                        '-I',str(scratch),str(scratch/'adapter.c'),'-o',str(exe)],check=True,timeout=20)
        for name,tag,count,claim_kind,move,expected in (
                ('valid',b'D',2,'valid',None,0),
                ('wrong-tag',b'?',0,'valid',None,12),
                ('missing-right',b'D',1,'valid',None,12),
                ('extra-right',b'D',3,'valid',None,12),
                ('wrong-anchor',b'D',2,'different',None,12),
                ('wrong-protocol',b'D',2,'legacy',None,12),
                ('truncated-anchor',b'D',2,'truncated',None,12),
                ('before-ack',b'D',2,'valid','before-ack',12),
                ('after-ack',b'D',2,'valid','after-ack',12),
                ('wrong-relative',b'D',2,'valid','wrong-relative',12)):
            with self.subTest(name=name):
                root=scratch/name;root.mkdir(mode=0o700)
                (root/'archives').mkdir(mode=0o700)
                a=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
                s=os.open(root/'archives',os.O_RDONLY|os.O_DIRECTORY)
                self.addCleanup(os.close,a);self.addCleanup(os.close,s)
                def relocate():
                    root.rename(scratch/(name+'-moved'))
                    root.mkdir(0o700); (root/'archives').mkdir(0o700)
                raw=os.fsencode(root)
                if claim_kind=='different': raw+=b'-other'
                claim=b'PAANCHR1'+struct.pack('>H',len(raw))+raw
                if claim_kind=='legacy':claim=b'PAARCHW1'
                if claim_kind=='truncated':claim=claim[:-1]
                rel=b'wrongdir' if move=='wrong-relative' else b'archives'
                leaf=b'saved.json'
                frame=b'PAARCHW1'+struct.pack('>HHI',len(rel),len(leaf),len(DOC))+rel+leaf+DOC
                peer,child=socket.socketpair()
                with peer,child,subprocess.Popen([str(exe)],stdin=child,stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,close_fds=True) as worker:
                    child.close();peer.settimeout(3)
                    self.assertEqual(peer.recv(1),b'M')
                    rights=([a,s,a])[:count]
                    anc=[(socket.SOL_SOCKET,socket.SCM_RIGHTS,array.array('i',rights))] if rights else []
                    if move=='before-ack': relocate()
                    self.assertEqual(peer.sendmsg([tag,claim],anc),1+len(claim))
                    ack_expected=tag==b'D' and count==2 and claim_kind=='valid' and move!='before-ack'
                    if ack_expected:
                        self.assertEqual(peer.recv(1),b'A')
                        if move=='after-ack': relocate()
                        peer.sendall(frame)
                    peer.shutdown(socket.SHUT_WR)
                    if not ack_expected:
                        try: self.assertEqual(peer.recv(1),b'')
                        except ConnectionResetError: pass
                    self.assertEqual(worker.wait(timeout=3),expected)
                out=root/'archives'/'saved.json'
                if expected==0: self.assertEqual(out.read_bytes(),DOC)
                else:
                    self.assertEqual(list((root/'archives').iterdir()),[])
                    if move in ('before-ack','after-ack'):
                        self.assertEqual(list((scratch/(name+'-moved')/'archives').iterdir()),[])


if __name__=='__main__': unittest.main()
