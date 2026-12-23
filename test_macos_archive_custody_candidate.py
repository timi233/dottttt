"""Source-only APFS custody witness, confined to fresh GitHub-hosted fixtures."""
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest

HOSTED = (sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true"
          and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("RUNNER_OS") == "macOS")


@unittest.skipUnless(HOSTED, "requires actual disposable hosted macOS and Apple SDK")
class HeldArchiveDirectory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = os.environ["RUNNER_TEMP"]
        if not os.path.isabs(tmp) or not os.geteuid() or os.getuid() != os.geteuid():
            raise AssertionError("non-root hosted fixture required")
        cls.temp = Path(cls.enterClassContext(tempfile.TemporaryDirectory(dir=tmp)))
        cls.exe = cls.temp / "custody-test"
        src = Path(__file__).parent / "evidence/desktop/macos_archive_custody_witness.c"
        subprocess.run(["/usr/bin/xcrun","--sdk","macosx","clang","-std=c11","-D_DARWIN_C_SOURCE",
                        "-Wall","-Wextra","-Werror",str(src),"-o",str(cls.exe)], check=True, timeout=30)

        probed = subprocess.run([str(cls.exe),"policy-probe"],check=False,timeout=8,
                                capture_output=True)
        if (probed.returncode,probed.stdout,probed.stderr) == (0,b"POLICY_OK\n",b""):
            cls.policy_available = True
        elif (probed.returncode,probed.stdout,probed.stderr) == (77,b"POLICY_UNAVAILABLE\n",b""):
            cls.policy_available = False
        else:
            raise AssertionError("unexpected native policy result; not a voluntary platform skip")

    def setUp(self):
        self.space = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.temp)))
        self.anchor = self.space / "anchor"
        self.mid = self.anchor / "选好的"
        self.dest = self.mid / "资料"
        self.dest.mkdir(parents=True)
        for d in (self.anchor,self.mid,self.dest):
            subprocess.run(["/bin/chmod","-N",str(d)],check=True,timeout=5)
            d.chmod(0o700)
        self.a = self.hold(self.anchor)
        self.b = self.hold(self.dest)
        self.rel = "选好的/资料"
        if not self.policy_available:
            # Never skip an unsafe acceptance, including a previously normal
            # input mistakenly admitted despite the independently missing policy.
            self.assertEqual(self.check(),3,"candidate admitted without required kernel policies")
            self.skipTest("NO-GO: unprivileged hosted OS refused required I/O policy")

    def hold(self,path,*,file=False):
        fd = os.open(path,os.O_RDONLY | os.O_NOFOLLOW | (0 if file else os.O_DIRECTORY))
        self.addCleanup(os.close,fd)
        return fd

    def check(self,relative=None,*,cap=None,extra=()):
        b = self.b if cap is None else cap
        files = (self.a,b) + ((int(extra[1]),) if extra else ())
        args = [str(self.exe),str(self.a),str(b),self.rel if relative is None else relative,
                *(extra or ("check",))]
        return subprocess.run(args,pass_fds=files,timeout=8,check=False).returncode

    def stale(self,change):
        with subprocess.Popen([str(self.exe),str(self.a),str(self.b),self.rel,"pending"],
                              pass_fds=(self.a,self.b),stdin=subprocess.PIPE,stdout=subprocess.PIPE) as child:
            try:
                self.assertTrue(select.select([child.stdout],[],[],8)[0])
                self.assertEqual(child.stdout.readline(),b"READY\n")
                change()
                child.communicate(input=b"y",timeout=8)
                self.assertEqual(child.returncode,4)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=2)

    def test_pinned_chinese_subtree_and_root_shorthand(self):
        self.assertEqual(self.check(),0)
        self.assertEqual(self.check(".",cap=self.hold(self.anchor)),0)
        self.assertEqual(self.check("."),3)

    def test_lexical_aliases_and_wrong_selected_object(self):
        for part in ("", "/", "../", "./" + self.rel,self.rel + "/",self.rel + "/../资料",
                     "/选好的/资料","选好的//资料","x" * 256,self.rel + "\n"):
            with self.subTest(part=part):
                self.assertEqual(self.check(part),3)
        self.assertEqual(self.check(cap=self.hold(self.mid)),3)
        (self.anchor / "alias").symlink_to(self.mid,target_is_directory=True)
        self.assertEqual(self.check("alias/资料"),3)

    def test_original_selected_fd_does_not_authorize_moved_ancestor(self):
        def change():
            self.mid.rename(self.anchor / "original")
            self.dest.mkdir(parents=True)
        self.stale(change)

    def test_original_root_move_refused_despite_live_subtree(self):
        self.stale(lambda: self.anchor.rename(self.space / "moved"))

    def test_intermediate_acl_added_after_selection_refused(self):
        self.stale(lambda: subprocess.run(["/bin/chmod","+a","everyone allow list",str(self.mid)],
                                           check=True,timeout=5))

    def test_regular_leaf_requires_link_count_mode_and_acl_even_when_fd_is_held(self):
        leaf = self.dest / "synthetic"
        leaf.touch(mode=0o600)
        fd = self.hold(leaf,file=True)
        def check(n): return self.check(extra=("file",str(fd),str(n)))
        self.assertEqual(check(1),0)
        self.assertEqual(check(0),4)
        os.link(leaf,self.dest / "alias")
        self.assertEqual(check(1),4)
        (self.dest / "alias").unlink()
        leaf.chmod(0o644)
        self.assertEqual(check(1),4)
        leaf.chmod(0o400)
        self.assertEqual(check(1),0)
        subprocess.run(["/bin/chmod","+a","everyone allow read",str(leaf)],check=True,timeout=5)
        self.assertEqual(check(1),4)
        subprocess.run(["/bin/chmod","-N",str(leaf)],check=True,timeout=5)
        leaf.unlink()
        self.assertEqual(check(1),4)
        self.assertEqual(check(0),0)
