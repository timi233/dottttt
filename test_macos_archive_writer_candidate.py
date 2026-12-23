"""Linux synthetic controls only; APFS claims need the separate real hosted gate."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ordinary_history_archive import ArchiveLocationRefused, ArchivePublicationUnconfirmed, encode_history

ROOT = Path(__file__).resolve().parent / 'evidence' / 'desktop'
spec = spec_from_file_location('pa_unshipped_candidate_writer', ROOT / 'macos_archive_writer.py')
writer = module_from_spec(spec)
spec.loader.exec_module(writer)
DOC = encode_history('试验', [('user','  这是原话\n'),('assistant','🙂')])
OK, EXISTS, REFUSED, UNKNOWN = 0, 11, 12, 13


@unittest.skipUnless(sys.platform == 'linux', 'portable negative control uses synthetic Linux scratch')
class Wrapper(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fd = os.open(self.directory, os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,self.fd)
        (self.directory / 'macos_archive_writer_helper').write_bytes(b'test only, never executed')
        (self.directory / 'macos_archive_writer_helper').chmod(0o500)

    def call(self, data=DOC, leaf='合成记录.json', relative='.'):
        return writer.write_archive(self.fd, self.fd, relative, leaf, data)

    def test_linux_never_spawns_and_noncanonical_rejected_before_darwin_helper(self):
        with patch.object(writer.subprocess, 'run', side_effect=AssertionError('must not start')):
            with self.assertRaises(ArchiveLocationRefused):
                self.call()
            with patch.object(writer.sys, 'platform', 'darwin'):
                for bad in (b'{}', DOC.rstrip(), b' '+DOC, DOC.replace(b'"role":',b'"role": '),
                            b'{"format":"dottttt-chat-history","version":1,"title":"x","messages":[],"extra":[]}', b'x'*(1024*1024+1)):
                    with self.assertRaises(ValueError):
                        self.call(bad)
                for leaf in ('../name.json','.name.json','a/b.json','r\\x.json','a\0b.json','a:b.json','x.txt'):
                    with self.assertRaises(ValueError):
                        self.call(leaf=leaf)
                for rel in ('../dir','/abs','x//y','x/./y','a\u202eb'):
                    with self.assertRaises(ValueError):
                        self.call(relative=rel)

    def test_actual_framing_scope_and_ambiguous_worker_results_do_not_retry(self):
        with patch.object(writer.sys,'platform','darwin'), patch.object(writer,'__file__',str(self.directory / 'macos_archive_writer.py')):
            for disposition, error in ((OK,None),(EXISTS,FileExistsError),(REFUSED,ArchiveLocationRefused),
                                      (UNKNOWN,ArchivePublicationUnconfirmed),(-9,ArchivePublicationUnconfirmed),
                                      (subprocess.TimeoutExpired('private-helper',20),ArchivePublicationUnconfirmed)):
                calls=[]
                def run(argv, **kw):
                    calls.append(argv)
                    self.assertEqual(argv[0],str(self.directory/'macos_archive_writer_helper'))
                    dirs=kw['pass_fds']
                    self.assertEqual(len(set(dirs)),2)
                    self.assertTrue(all(os.path.samestat(os.fstat(fd),self.directory.stat()) for fd in dirs))
                    self.assertEqual(argv[1:],list(map(str,dirs)))
                    self.assertTrue(kw['close_fds'])
                    self.assertEqual(kw['env'],{'LC_ALL':'C'})
                    payload=kw['input']
                    self.assertEqual(payload[:8],b'PAARCHW1')
                    name='合成记录.json'.encode()
                    self.assertEqual(struct.unpack('>HHI',payload[8:16]),(1,len(name),len(DOC)))
                    self.assertEqual(payload[16:],b'.'+name+DOC)
                    if isinstance(disposition,BaseException):
                        raise disposition
                    return subprocess.CompletedProcess(argv,disposition)
                with patch.object(writer.subprocess,'run',side_effect=run):
                    if error is None: self.assertIsNone(self.call())
                    else:
                        with self.assertRaises(error): self.call()
                self.assertEqual(len(calls),1)

    def test_private_helper_and_selected_directory_are_required(self):
        with patch.object(writer.sys,'platform','darwin'), patch.object(writer,'__file__',str(self.directory/'w.py')), \
                patch.object(writer.subprocess,'run',side_effect=AssertionError('no process')):
            f=self.directory/'ordinary'
            f.write_bytes(b'untouched')
            with f.open('rb') as opened, self.assertRaises(ArchiveLocationRefused):
                writer.write_archive(opened.fileno(),self.fd,'.','saved.json',DOC)
            (self.directory/'macos_archive_writer_helper').chmod(0o777)
            with self.assertRaises(ArchiveLocationRefused): self.call()
            self.assertEqual(f.read_bytes(),b'untouched')


# The *external* shims below exercise the real C state machine on synthetic
# Linux files, not the Apple SDK, file clone implementation, ACLs or APFS.
_SHIM = r"""
#ifndef TEST_CUSTODY
#define TEST_CUSTODY
#include <unistd.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#define st_flags st_gid
#define st_gen st_rdev
#define st_ctimespec st_ctim
#define st_mtimespec st_mtim
static int test_clone_calls=0;
struct pa_archive_dir { int parent; };
static int pa_archive_dir_open(struct pa_archive_dir *d,int a,int b,const char *rel) {
    struct stat x,y; d->parent=b;
    return a<3||b<3||a==b||strcmp(rel,".")||fstat(a,&x)||fstat(b,&y)||x.st_ino!=y.st_ino;
}
static int pa_archive_dir_check(const struct pa_archive_dir *d){return d->parent<3;}
static int pa_archive_parent(const struct pa_archive_dir *d){return d->parent;}
static void pa_archive_dir_close(struct pa_archive_dir *d){(void)d;}
static int pa_archive_file_check(const struct pa_archive_dir *d,int fd,int n) {
    struct stat x; return pa_archive_dir_check(d)||fstat(fd,&x)||!S_ISREG(x.st_mode)||
      (x.st_mode & 07777)!=0600||x.st_nlink!=(nlink_t)n||
      (test_clone_calls && getenv("PA_TEST_POSTFAIL")!=NULL);
}
#endif
"""
_CLONE = r"""
#include <errno.h>
static int fclonefileat(int stage,int dir,const char *leaf,int flags) {
    struct stat s; test_clone_calls++;
    if(flags||fstat(stage,&s)||s.st_nlink!=0||s.st_size<1||test_clone_calls!=1){errno=EINVAL;return -1;}
    if(getenv("PA_TEST_CLONEFAIL")){errno=ENOTSUP;return -1;}
    int out=openat(dir,leaf,O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW,0600);
    if(out<0)return -1;
    if(getenv("PA_TEST_PARTIAL")){close(out);errno=EIO;return -1;}
    char b[1024];off_t i=0;ssize_t n;
    while((n=pread(stage,b,sizeof(b),i))>0){if(write(out,b,(size_t)n)!=n){close(out);return -1;}i+=n;}
    return close(out);
}
"""


@unittest.skipUnless(sys.platform=='linux' and shutil.which('cc'),'Linux-only C state-machine analog')
class NativeStateMachine(unittest.TestCase):
    def setUp(self):
        self.directory=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.selected=self.directory/'selected'
        self.selected.mkdir(mode=0o700)
        inc=self.directory/'sys'
        inc.mkdir()
        (inc/'clonefile.h').write_text(_CLONE)
        (self.directory/'macos_archive_custody.h').write_text(_SHIM)
        src=self.directory/'writer.c'; src.write_bytes((ROOT/'macos_archive_writer.c').read_bytes())
        self.exe=self.directory/'process'
        subprocess.run(['cc','-std=c11','-D_GNU_SOURCE','-Wall','-Wextra','-Werror',
                        '-I',str(self.directory),str(src),'-o',str(self.exe)],check=True,timeout=20)
        self.fd=os.open(self.selected,os.O_RDONLY|os.O_DIRECTORY)
        self.other=os.dup(self.fd)
        self.addCleanup(os.close,self.fd); self.addCleanup(os.close,self.other)

    def packet(self,body=DOC,name=b'held.json',rel=b'.'):
        return b'PAARCHW1'+struct.pack('>HHI',len(rel),len(name),len(body))+rel+name+body

    def run_packet(self,payload,**env):
        if os.geteuid()==0:
            self.skipTest('helper refuses elevated root')
        proc=subprocess.run([str(self.exe),str(self.fd),str(self.other)],input=payload,pass_fds=(self.fd,self.other),
                             capture_output=True,timeout=10,env=env)
        self.assertEqual((proc.stdout,proc.stderr),(b'',b''))
        return proc.returncode

    def test_preclone_short_long_bad_frame_and_refused_clone_publish_nothing(self):
        for payload in (self.packet()[:-1],self.packet()+b'X',self.packet(name=b'../bad.json'),self.packet(rel=b'/x'),
                        self.packet(name=b'.hidden.json'),self.packet(body=b'z'*(1024*1024+1))):
            self.assertEqual(self.run_packet(payload),REFUSED)
            self.assertEqual(list(self.selected.iterdir()),[])
        self.assertEqual(self.run_packet(self.packet(),PA_TEST_CLONEFAIL='1'),REFUSED)
        self.assertEqual(list(self.selected.iterdir()),[])

    def test_analog_success_and_collisions_never_replace(self):
        self.assertEqual(self.run_packet(self.packet()),OK)
        result=self.selected/'held.json'
        before=result.stat()
        self.assertEqual(result.read_bytes(),DOC)
        self.assertEqual(self.run_packet(self.packet()),EXISTS)
        self.assertEqual(result.stat().st_ino,before.st_ino)
        symlink=self.selected/'link.json'
        symlink.symlink_to(result)
        self.assertEqual(self.run_packet(self.packet(name=b'link.json')),EXISTS)
        self.assertTrue(symlink.is_symlink())
        self.assertEqual(result.read_bytes(),DOC)

    def test_even_failed_clone_with_new_leaf_or_postcheck_is_uncertain_no_delete(self):
        for leaf, fault, expected in ((b'partial.json','PA_TEST_PARTIAL',b''),
                                     (b'saved.json','PA_TEST_POSTFAIL',DOC)):
            self.assertEqual(self.run_packet(self.packet(name=leaf),**{fault:'1'}),UNKNOWN)
            self.assertEqual((self.selected/leaf.decode()).read_bytes(),expected)
