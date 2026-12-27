"""Synthetic held-FD reader candidate; never prove Aqua picker acquisition.

Real hosted Darwin tests use the unchanged Apple custody/I/O-policy code and
private APFS fixtures. Linux only compiles the portable control with a
separate read-only metadata substitute; it is not ACL/APFS/Apple evidence.
"""
from hashlib import sha256
import os
from pathlib import Path
import select
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest

from evidence.desktop import macos_archive_held_reader as reader
from ordinary_history_archive import ArchiveLocationRefused, MAX_FILE_BYTES, encode_history


ROOT = Path(__file__).resolve().parent / "evidence/desktop"
DOC = encode_history("合成存档", (("user", "原文\n😀 <tag>"), ("assistant", "独立只读")))
FRAME = struct.Struct(">8sQQI32s")
HOSTED = (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("RUNNER_OS") == "macOS")
PORTABLE = (sys.platform == "linux" and shutil.which("cc") and Path("/usr/include/openssl/sha.h").is_file())


def frame(raw=DOC, identity=(100,200)):
    return FRAME.pack(b"PAHREAD1", *identity, len(raw), sha256(raw).digest()) + raw


class HeldReaderFrame(unittest.TestCase):
    def test_strict_complete_exit_identity_digest_and_v1_codec(self):
        good = frame()
        self.assertIsNone(reader.review_held_archive_frame(0,good,b"",expected_identity=(100,200)))
        out = reader.review_held_archive_frame(0,good,b"",expected_identity=(100,200),synthetic_fixture=True)
        self.assertEqual((out.file_identity,out.byte_count,out.sha256),((100,200),len(DOC),sha256(DOC).hexdigest()))
        self.assertEqual(out.literal.messages,(("user","原文\n😀 <tag>"),("assistant","独立只读")))
        for rc, payload, err, ident in (
            (12,good,b"", (100,200)), (0,good,b"unexpected", (100,200)),
            (0,good[:-1],b"", (100,200)), (0,good+b"x",b"", (100,200)),
            (0,good[:-1]+bytes([good[-1]^1]),b"", (100,200)),
            (0,good,b"", (100,201)), (0,frame(b"SQLite format 3\0"),b"", (100,200)),
            (0,frame(b'{"format":"dottttt-chat-history","version":1,"title":"x","messages":[],"extra":0}'),b"", (100,200)),
            (0,frame(b"x"*(MAX_FILE_BYTES+1)),b"", (100,200)), (False,good,b"", (100,200)),
            (0,bytearray(good),b"", (100,200)), (0,good,b"", [100,200])):
            self.assertIsNone(reader.review_held_archive_frame(rc,payload,err,
                expected_identity=ident,synthetic_fixture=True))
        with self.assertRaises(ArchiveLocationRefused):
            reader.read_archive(3, synthetic_fixture=True)


# Explicit portable metadata substitute for the real Apple SDK. The reader's
# original C read/check/frame body is compiled unmodified apart from the
# platform path-query and digest API names. No claim of ACL, APFS or I/O policy.
_SHIM = r"""
#include <stdio.h>
#include <unistd.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <limits.h>
#include <stdint.h>
#define st_gen st_rdev
#define st_flags st_rdev
#define st_ctimespec st_ctim
#define st_mtimespec st_mtim
struct pa_archive_dir { int anchor, selected; char anchor_location[PATH_MAX]; };
static int test_path(int fd,char path[PATH_MAX]) {
    char proc[64];
    int n=snprintf(proc,sizeof(proc),"/proc/self/fd/%d",fd);
    if(n<=0||n>=(int)sizeof(proc))return -1;
    ssize_t len=readlink(proc,path,PATH_MAX-1);
    if(len<=0||len>=PATH_MAX-1)return -1;
    path[len]=0; return 0;
}
static int pa_custody_same(const struct stat *a,const struct stat *b) {
    return a->st_ino&&a->st_dev==b->st_dev&&a->st_ino==b->st_ino;
}
static int pa_archive_dir_check(const struct pa_archive_dir *d) {
    struct stat a,b,n; char p[PATH_MAX];
    return fstat(d->anchor,&a)||fstat(d->selected,&b)||!S_ISDIR(a.st_mode)||!S_ISDIR(b.st_mode)||
        a.st_uid!=geteuid()||b.st_uid!=geteuid()||(a.st_mode&07777)!=0700||(b.st_mode&07777)!=0700||
        a.st_dev!=b.st_dev||test_path(d->anchor,p)||strcmp(p,d->anchor_location)||
        fstatat(d->anchor,"archives",&n,AT_SYMLINK_NOFOLLOW)||!S_ISDIR(n.st_mode)||!pa_custody_same(&n,&b);
}
static int pa_archive_dir_open(struct pa_archive_dir *d,int a,int b,const char *rel) {
    d->anchor=a;d->selected=b;
    return strcmp(rel,"archives")||test_path(a,d->anchor_location)||pa_archive_dir_check(d);
}
static void pa_archive_dir_close(struct pa_archive_dir *d) {(void)d;}
static int pa_archive_parent(const struct pa_archive_dir *d) {
    return pa_archive_dir_check(d)?-1:d->selected;
}
static int pa_custody_fd(const struct pa_archive_dir *d,int fd,int links,struct stat *out) {
    struct stat s,p;
    if(pa_archive_dir_check(d)||fstat(fd,&s)||fstat(d->selected,&p)||!S_ISREG(s.st_mode)||
       s.st_uid!=geteuid()||s.st_dev!=p.st_dev||s.st_nlink!=(nlink_t)links||
       ((s.st_mode&07777)!=0600&&(s.st_mode&07777)!=0400))return -1;
    if(out)*out=s;
    return 0;
}
/* Genuine read + explicit synthetic rendezvous; only the test's other
 * process can mutate the held source while the reader is paused. */
static ssize_t test_pread(int fd,void *p,size_t n,off_t off) {
    ssize_t got=pread(fd,p,n,off);
    static int sampled=0;
    const char *notify=getenv("PA_HELD_TEST_NOTIFY"), *go=getenv("PA_HELD_TEST_GO");
    if(got>0&&!sampled&&notify&&go) {
        char c;
        sampled=1;
        if(write(atoi(notify),"Y",1)!=1||read(atoi(go),&c,1)!=1||c!='Y')return -1;
    }
    return got;
}
#define pread test_pread
"""


class _HeldFixture:
    def setUp(self):
        if os.geteuid() == 0 or os.geteuid() != os.getuid():
            self.skipTest("non-elevated synthetic file owner required")
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.build))).resolve()
        self.anchor = self.temp/"workspace"
        self.archives = self.anchor/"archives"
        self.archives.mkdir(parents=True)
        for folder in (self.anchor,self.archives):
            self.private(folder,0o700)
        self.a = self.hold(self.anchor,os.O_RDONLY|os.O_DIRECTORY)
        self.b = self.hold(self.archives,os.O_RDONLY|os.O_DIRECTORY)
        source = self.archives/"合成.json"
        self.source = source
        source.write_bytes(DOC)
        self.private(source,0o600)
        # Independently known newly-created fixture source, NOT a native
        # chooser or an example of safe acquisition from arbitrary names.
        self.file = self.hold(source,os.O_RDONLY|os.O_NOFOLLOW)
        excluded = self.anchor/"live.sqlite"
        excluded.write_bytes(b"synthetic separately excluded identity")
        self.private(excluded,0o600)
        self.exclude = self.identity(excluded.stat())

    def private(self, p,mode):
        if sys.platform == "darwin":
            subprocess.run(["/bin/chmod","-N",str(p)],check=True,timeout=5,capture_output=True)
        p.chmod(mode)

    def hold(self,path,flags):
        fd=os.open(path,flags)
        self.addCleanup(os.close,fd)
        return fd

    @staticmethod
    def identity(st):
        return st.st_dev,st.st_ino

    def packet(self,anchor=None,leaf=None):
        a=os.fsencode(self.anchor) if anchor is None else anchor
        b=os.fsencode(self.source.name) if leaf is None else leaf
        return struct.pack(">8sHH",b"PAHSEL1\0",len(a),len(b))+a+b

    def arguments(self,fd=None,identity=None,exclude=None):
        fd=self.file if fd is None else fd
        expected=self.identity(os.fstat(fd)) if identity is None else identity
        denied=self.exclude if exclude is None else exclude
        if denied and isinstance(denied[0],tuple):
            denied=tuple(value for pair in denied for value in pair)
        return [str(self.exe),*map(str,(self.a,self.b,fd,*expected,*denied))],(self.a,self.b,fd),expected

    def child(self,fd=None,identity=None,exclude=None,packet=None):
        argv,fds,expected=self.arguments(fd,identity,exclude)
        p=subprocess.run(argv,input=self.packet() if packet is None else packet,pass_fds=fds,close_fds=True,
                         capture_output=True,timeout=15,env={"LC_ALL":"C"})
        review=reader.review_held_archive_frame(p.returncode,p.stdout,p.stderr,
                                                expected_identity=expected,synthetic_fixture=True)
        return p,review

    def refuse(self,**kw):
        p,review=self.child(**kw)
        self.assertEqual((p.returncode,p.stdout,p.stderr,review),(12,b"",b"",None))

    def test_actual_exact_fd_bytes_frame_readonly_and_no_mutation(self):
        before = self.source.stat()
        p,out = self.child()
        self.assertEqual(p.returncode,0)
        self.assertIsNotNone(out)
        self.assertEqual((out.file_identity,out.byte_count,out.sha256),
                         (self.identity(before),len(DOC),sha256(DOC).hexdigest()))
        self.assertEqual(p.stdout,frame(DOC,self.identity(before)))
        after=self.source.stat()
        self.assertEqual((before.st_ino,before.st_size,before.st_ctime_ns,before.st_mtime_ns),
                         (after.st_ino,after.st_size,after.st_ctime_ns,after.st_mtime_ns))
        self.assertEqual(os.lseek(self.file,0,os.SEEK_CUR),0) # child used pread

    def test_wrong_identity_exclusion_names_links_mode_open_access_and_wire_refused(self):
        ident=self.identity(os.fstat(self.file))
        self.refuse(identity=(ident[0],ident[1]+1))
        self.refuse(exclude=ident)
        self.refuse(exclude=(self.exclude,ident))
        self.refuse(exclude=(self.exclude,self.exclude))
        self.refuse(exclude=())
        self.refuse(fd=self.hold(self.source,os.O_RDWR|os.O_NOFOLLOW))
        self.refuse(packet=self.packet(leaf=b"../escape.json"))
        self.refuse(packet=self.packet()+b"x")
        hard=self.archives/"another.json"; os.link(self.source,hard)
        self.refuse()
        hard.unlink()
        self.source.chmod(0o644)
        self.refuse()
        self.source.chmod(0o600)
        self.source.rename(hard); self.source.symlink_to(hard.name)
        self.refuse()
        self.assertTrue(self.source.is_symlink())

    def test_exact_bytes_malformed_archive_not_a_rendered_review(self):
        self.source.write_bytes(b"bad synthetic archive")
        p,out=self.child()
        self.assertEqual(p.returncode,0) # FD proof alone never implies codec validity
        self.assertIsNone(out)
        self.source.write_bytes(b"x"*(MAX_FILE_BYTES+1))
        self.refuse()

    def test_exact_one_mib_source_not_truncated_or_relaxed(self):
        rows=[("user","x"*16000)]*65
        sample=encode_history("bounded",[*rows,("user","x")])
        last=MAX_FILE_BYTES-len(sample)+1
        raw=encode_history("bounded",[*rows,("user","x"*last)])
        self.assertEqual(len(raw),MAX_FILE_BYTES)
        self.source.write_bytes(raw)
        p,review=self.child()
        self.assertEqual(p.returncode,0)
        self.assertEqual(review.byte_count,MAX_FILE_BYTES)
        self.assertEqual(review.sha256,sha256(raw).hexdigest())
        self.assertEqual(review.literal.messages[-1][1],"x"*last)
        self.source.write_bytes(raw+b" ")
        self.refuse()

    def test_protected_actual_sqlite_inode_refused_while_parent_write_lock_held(self):
        live=self.archives/"protected.json"
        db=sqlite3.connect(live)
        db.close()
        self.private(live,0o600)
        fd=self.hold(live,os.O_RDONLY|os.O_NOFOLLOW)  # before taking actual SQLite lock
        self.source=live
        with sqlite3.connect(live,isolation_level=None) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.refuse(fd=fd,exclude=self.identity(os.fstat(fd)))
            # Independent process, no shared connection or in-process lock.
            code="import sqlite3,sys\nc=sqlite3.connect(sys.argv[1],timeout=0)\ntry:c.execute('BEGIN IMMEDIATE')\nexcept sqlite3.OperationalError as e:sys.exit(3 if e.sqlite_errorcode&255==5 else 4)\nelse:sys.exit(9)"
            p=subprocess.run([sys.executable,"-IB","-c",code,str(live)],timeout=5,capture_output=True)
            self.assertEqual(p.returncode,3)
            writer.rollback()
        writer.close()


@unittest.skipUnless(PORTABLE,"Linux portable C compiler/OpenSSL header control required")
class PortableHeldReader(_HeldFixture,unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build=Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        (cls.build/"macos_archive_custody.h").write_text(_SHIM)
        shutil.copyfile(ROOT/"macos_archive_picker_label.h",cls.build/"macos_archive_picker_label.h")
        raw=(ROOT/"macos_archive_held_reader.c").read_text()
        raw=raw.replace("#include <CommonCrypto/CommonDigest.h>",
            "#include <openssl/sha.h>\n#define CC_SHA256 SHA256\ntypedef unsigned int CC_LONG;")
        raw=raw.replace("return fcntl(fd, F_GETPATH, path);","return test_path(fd,path);")
        src=cls.build/"reader.c"; src.write_text(raw)
        cls.exe=cls.build/"candidate"
        subprocess.run(["cc","-std=c11","-D_GNU_SOURCE","-DPA_HELD_READER_SYNTHETIC=1",
                        "-Wall","-Wextra","-Werror",str(src),"-lcrypto","-o",str(cls.exe)],
                       check=True,timeout=20)

    def test_mutation_between_real_pread_and_final_check_exposes_zero_bytes(self):
        notify_r,notify_w=os.pipe()
        go_r,go_w=os.pipe()
        argv,fds,_=self.arguments()
        try:
            with subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                pass_fds=(*fds,notify_w,go_r),close_fds=True,
                env={"LC_ALL":"C","PA_HELD_TEST_NOTIFY":str(notify_w),"PA_HELD_TEST_GO":str(go_r)}) as child:
                try:
                    child.stdin.write(self.packet()); child.stdin.close(); child.stdin=None
                    self.assertTrue(select.select([notify_r],[],[],5)[0])
                    self.assertEqual(os.read(notify_r,1),b"Y")
                    self.assertEqual(select.select([child.stdout],[],[],0)[0],[])
                    with self.source.open("r+b") as changing:
                        changing.seek(0); changing.write(b"X"); changing.flush(); os.fsync(changing.fileno())
                    os.write(go_w,b"Y")
                    out,err=child.communicate(timeout=8)
                    self.assertEqual((child.returncode,out,err),(12,b"",b""))
                finally:
                    if child.poll() is None:
                        child.kill(); child.wait(timeout=2)
        finally:
            for fd in (notify_r,notify_w,go_r,go_w):os.close(fd)


@unittest.skipUnless(HOSTED,"actual disposable Apple SDK/APFS hosted fixture required")
class DarwinHeldReader(_HeldFixture,unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build=Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]))).resolve()
        cls.exe=cls.build/"candidate"
        subprocess.run(["/usr/bin/xcrun","--sdk","macosx","clang","-std=c11","-D_DARWIN_C_SOURCE",
                        "-DPA_HELD_READER_SYNTHETIC=1","-Wall","-Wextra","-Werror",
                        str(ROOT/"macos_archive_held_reader.c"),"-o",str(cls.exe)],check=True,timeout=30)
        from evidence.desktop.macos_archive_c_dependency_gate import audit_compiled_c_helper
        seal = audit_compiled_c_helper(cls.exe)
        print("hosted C archive held reader exact system direct load table sha256=" + seal, flush=True)
        probe=cls.build/"policy"
        subprocess.run(["/usr/bin/xcrun","--sdk","macosx","clang","-std=c11","-D_DARWIN_C_SOURCE",
                        "-Wall","-Wextra","-Werror",str(ROOT/"macos_archive_custody_witness.c"),"-o",str(probe)],
                       check=True,timeout=30)
        result=subprocess.run([str(probe),"policy-probe"],capture_output=True,timeout=8,check=False)
        if (result.returncode,result.stdout,result.stderr)==(0,b"POLICY_OK\n",b""):
            cls.policy=True
        elif (result.returncode,result.stdout,result.stderr)==(77,b"POLICY_UNAVAILABLE\n",b""):
            cls.policy=False
        else:
            raise AssertionError("unexpected native policy evidence")

    def setUp(self):
        super().setUp()
        if not self.policy:
            self.refuse()
            self.skipTest("NO-GO: actual hosted OS refused required native I/O policy")

    def test_real_darwin_acl_added_to_source_or_archives_is_refused(self):
        for p in (self.source,self.archives):
            permission="everyone allow read" if p==self.source else "everyone allow list"
            subprocess.run(["/bin/chmod","+a",permission,str(p)],check=True,timeout=5,capture_output=True)
            self.refuse()
            self.private(p,0o600 if p==self.source else 0o700)


if __name__ == "__main__":
    unittest.main()
