"""Synthetic private directory selection only. Not picker UI or package acceptance."""
import os
from pathlib import Path
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parent / "evidence" / "desktop"
HOST = (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "macOS")


def _label_output_state(path):
    # Sample only the two expected output names in this fresh private directory.
    # No read/execute of a possibly partial binary, and no following links.
    try:
        result = path.lstat()
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unavailable"
    if not stat.S_ISREG(result.st_mode):
        return "not-regular"
    return "nonempty" if result.st_size else "empty"


def _compile_label(exe, source):
    try:
        subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror","-I",str(BASE),"-x","c","-",
                        "-o",str(exe)],input=source,check=True,timeout=20)
    except subprocess.TimeoutExpired:
        # run() killed/waited for its direct child. Either output spelling may
        # exist at this point; neither its presence nor absence proves the
        # stage of that child at the deadline, or a successful completed link.
        raise TimeoutError("portable label cc exceeded 20s; post-timeout output: "
                           f"labels={_label_output_state(exe)}, "
                           f"labels.exe={_label_output_state(exe.with_suffix('.exe'))}; "
                           "byte checks not run") from None


class PortableReviewLabel(unittest.TestCase):
    def test_compile_timeout_reports_only_output_shape_and_still_fails(self):
        for suffix, content, expected in (
                (None, None, "labels=absent, labels.exe=absent"),
                ("", b"", "labels=empty, labels.exe=absent"),
                (".exe", b"synthetic partial output", "labels=absent, labels.exe=nonempty")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                exe = Path(tmp) / "labels"
                if suffix is not None:
                    exe.with_suffix(suffix).write_bytes(content)
                error = subprocess.TimeoutExpired("synthetic compiler command", 20)
                with patch.object(subprocess, "run", side_effect=error) as run:
                    with self.assertRaises(TimeoutError) as caught:
                        _compile_label(exe, b"fixture")
                run.assert_called_once()
                self.assertEqual(run.call_args.kwargs, dict(input=b"fixture", check=True, timeout=20))
                self.assertEqual(str(caught.exception), "portable label cc exceeded 20s; "
                                 "post-timeout output: " + expected + "; byte checks not run")

    @unittest.skipUnless(shutil.which("cc"), "local C compiler needed for portable label-only check")
    def test_actual_c_label_accepts_unambiguous_target_and_rejects_confusing_bytes(self):
        code = ('#include "macos_archive_picker_label.h"\n#include <stdio.h>\n'
                'int main(int c,char**v) { unsigned char b[4096]; size_t n=fread(b,1,sizeof(b),stdin);'
                'return !(c==2 && pa_picker_label((char*)b,n,v[1][0]==\'p\')); }')
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "labels"
            _compile_label(exe, code.encode())
            valid = [("p", "/Users/test/Application Support/工作区/archives"),("f","聊天记录-7.json")]
            invalid = [("f", "/tmp/a"),("f","a b.json"),("f","a\u202eb.json"),("p","/a\nb"),
                       ("f",b"a\0b"),("f",b"\xe4"),("f",b"\xe4\xff\xff"),
                       ("f",b"\xe4\x80\x80"),("f",b"\xff"),("f","")]
            for want, pairs in ((0, valid),(1, invalid)):
                for flag, value in pairs:
                    with self.subTest(value=value):
                        value = value.encode() if isinstance(value,str) else value
                        rc = subprocess.run([str(exe),flag],input=value,check=False,timeout=3).returncode
                        self.assertEqual(rc,want)


@unittest.skipUnless(HOST, "requires disposable hosted Darwin SDK; never a user Mac")
class NativePickerLease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.geteuid() or os.getuid() != os.geteuid():
            raise AssertionError("unprivileged fixture required")
        parent = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
        cls.tmp = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=parent,prefix="pa-picker-")))
        cls.exe = cls.tmp / "picker"
        subprocess.run(["/usr/bin/xcrun","--sdk","macosx","clang","-std=c11","-D_DARWIN_C_SOURCE",
                        "-Wall","-Wextra","-Werror",str(BASE/"macos_archive_picker_witness.c"),
                        "-o",str(cls.exe)],check=True,timeout=30)

    def setUp(self):
        self.anchor = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.tmp)))
        self.dest = self.anchor / "archives"
        self.dest.mkdir(mode=0o700)
        for d in (self.anchor, self.dest):
            subprocess.run(["/bin/chmod","-N",str(d)],check=True,timeout=5)
            d.chmod(0o700)
        self.fd = os.open(self.anchor,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.addCleanup(os.close,self.fd)
        self.leaf = "我的记录-42.json"

    def child(self,hint=None,leaf=None,ack=None,ack_leaf=None,fd=None):
        cap = self.fd if fd is None else fd
        hint = str(self.dest) if hint is None else str(hint)
        leaf = self.leaf if leaf is None else leaf
        return subprocess.Popen([str(self.exe),str(cap),hint,leaf,
                                 hint if ack is None else str(ack),leaf if ack_leaf is None else ack_leaf],
                                pass_fds=(cap,),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,bufsize=0)

    def run_case(self,signal,expect,**kw):
        with self.child(**kw) as p:
            try:
                out,err = p.communicate(input=signal,timeout=8)
                self.assertEqual((p.returncode,err),(expect,b""))
                return out
            finally:
                if p.poll() is None: p.kill(); p.wait(timeout=3)

    def line(self,p,want):
        self.assertTrue(select.select([p.stdout],[],[],8)[0],"stalled witness")
        self.assertEqual(p.stdout.readline(),want)

    def test_existing_directory_requires_new_exact_confirmation_once_and_creates_nothing(self):
        self.assertEqual(self.run_case(b"yy",0),b"REVIEW\nCONFIRMED\n")
        self.assertEqual(self.run_case(b"n",11),b"REVIEW\n")
        self.run_case(b"yr",13)
        for kw in ({"ack": self.anchor},{"ack_leaf":"other.json"}):
            self.assertEqual(self.run_case(b"y",12,**kw),b"REVIEW\n")
        self.assertEqual(list(self.dest.iterdir()),[])

    def test_rejects_outside_alias_nested_or_non_json_without_opening_them(self):
        other = self.anchor / "other"
        other.mkdir(mode=0o700)
        for hint in (other,self.anchor,self.dest / "more", str(self.dest) + "/",
                     str(self.dest) + "/../archives"):
            self.assertEqual(self.run_case(b"yy",10,hint=hint),b"")
        for leaf in ("a.txt",".private.json","one/two.json","x\u202e.json"):
            self.assertEqual(self.run_case(b"yy",10,leaf=leaf),b"")

    def test_missing_wrong_type_or_shared_directory_is_never_repaired(self):
        self.dest.rmdir()
        self.run_case(b"yy",10)
        self.assertFalse(self.dest.exists())
        self.dest.write_bytes(b"untouched")
        self.run_case(b"yy",10)
        self.assertEqual(self.dest.read_bytes(),b"untouched")
        self.dest.unlink()
        self.dest.symlink_to(self.anchor,target_is_directory=True)
        self.run_case(b"yy",10)
        self.dest.unlink()
        self.dest.mkdir(mode=0o755)
        self.dest.chmod(0o755)
        self.run_case(b"yy",10)
        self.assertEqual(self.dest.stat().st_mode & 0o777,0o755)

    def test_revalidates_the_held_directory_before_and_after_explicit_review(self):
        for after in (False,True):
            with self.subTest(after=after), self.child() as p:
                try:
                    self.line(p,b"REVIEW\n")
                    if after:
                        p.stdin.write(b"y")
                        self.line(p,b"CONFIRMED\n")
                    old = self.anchor / "previous"
                    self.dest.rename(old)
                    self.dest.mkdir(mode=0o700)
                    out,err=p.communicate(input=b"y",timeout=8)
                    self.assertEqual((p.returncode,out,err),(14 if after else 12,b"",b""))
                    self.dest.rmdir()
                    old.rename(self.dest)
                finally:
                    if p.poll() is None: p.kill(); p.wait(timeout=3)
