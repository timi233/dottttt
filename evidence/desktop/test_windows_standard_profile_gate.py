"""Synthetic target/token/profile fixtures; no Windows account or path access."""
from contextlib import contextmanager
from ctypes import cast, POINTER
from ctypes import wintypes as W
from io import StringIO
import stat
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence.desktop import windows_standard_target_gate as gate
from evidence.desktop import windows_standard_profile_gate as profile
from evidence.desktop.test_windows_standard_target_gate import BASE, Fixture, sid

HOME = r"C:\Users\SyntheticQa"
LOCAL = HOME + r"\AppData\Local"
ROAMING = HOME + r"\AppData\Roaming"
PROGRAMS = ROAMING + r"\Microsoft\Windows\Start Menu\Programs"
DIRS = (HOME, LOCAL, ROAMING, PROGRAMS)
ENV = DIRS[:3]
USER = sid(5, 21, 100, 200, 300, 1001)
STAMPS = ((99, 10), (99, 11), (99, 12), (99, 13))


def statistics(token=17,auth=20,modified=31,kind=1):
    return struct.pack("<QQqIIIIIIQ",token,auth,0,kind,0,0,0,3,5,modified),BASE


def user_blob(_sid=USER):
    return struct.pack("<QI4x", BASE + 16, 0) + _sid, BASE


class ProfileFixture(Fixture):
    def __init__(self):
        super().__init__()
        self.plain = [True] * 4
        self.bad[1] = user_blob()
        self.bad[10] = statistics()
        self.home = HOME
        self.native = dict(zip(profile.FOLDERS, DIRS))
        self.env = dict(zip(profile.ENVIRONMENT, ENV))
        self.stamps = STAMPS

    @contextmanager
    def profile_token_reader(self):
        with self.process_token_reader() as read:
            def token_home():
                self.calls.append("explicit-token-home")
                return self.home
            yield read, token_home

    def known_folder(self, identifier):
        self.calls.append(("native", identifier))
        return self.native[identifier]

    def inherited(self, name):
        self.calls.append(("env", name))
        return self.env[name]

    def directory_stamps(self, folders):
        assert folders == DIRS
        self.calls.append("metadata")
        return self.stamps


def verdict(f):
    with patch.object(profile.os, "name", "nt"), patch.object(profile, "_Windows", return_value=f):
        return profile.observe()


class StandardProfile(unittest.TestCase):
    def test_standard_and_same_native_profile_two_bounded_samples(self):
        f = ProfileFixture()
        self.assertEqual(verdict(f), profile.MATCH)
        self.assertEqual(f.calls.count("open"), 2)
        self.assertEqual(f.calls.count("closed"), 2)
        self.assertEqual(f.calls.count("explicit-token-home"), 2)
        self.assertEqual(f.calls.count("metadata"), 2)
        self.assertEqual([x[1] for x in f.calls if isinstance(x, tuple) and x[0] == "native"],
                         list(profile.FOLDERS) * 2)

    def test_old_unknown_server_wow64_and_admin_never_query_profile(self):
        for target, architecture in (
            ((1, (10,0,19045),8),(0,0x8664)), ((3,(10,0,26100),8),(0,0x8664)),
            ((1,(10,0,65000),8),(0,0x8664)), ((1,(10,0,26100),8),(0x14c,0x8664))):
            f=ProfileFixture();f.target=target;f.arch=architecture
            self.assertEqual(verdict(f),gate.TARGET)
            self.assertNotIn("open",f.calls)
        for mode, value in ((18,3),(18,2),(20,1),(21,1),(29,1),(8,2),(26,1)):
            f=ProfileFixture();f.words[mode]=value
            self.assertEqual(verdict(f),gate.TOKEN)
            self.assertNotIn("explicit-token-home",f.calls)
        for admin in (gate._ADMINS,gate._LOCAL_ADMIN):
            f=ProfileFixture();f.members.append((admin,0x10))
            self.assertEqual(verdict(f),gate.TOKEN)
            self.assertNotIn("explicit-token-home",f.calls)

    def test_token_only_gate_can_match_while_profile_is_not_current_user(self):
        f=ProfileFixture();f.home=r"C:\Users\OtherSynthetic"
        self.assertEqual(gate._screen(f),gate.MATCH)
        f.plain=[True]*4
        self.assertEqual(verdict(f),profile.MISMATCH)
        self.assertNotIn("metadata",f.calls)

    def test_raw_inheritance_and_program_redirection_fail_before_metadata(self):
        for key, value in (
            ("USERPROFILE",r"C:\Users\OtherSynthetic"),
            ("LOCALAPPDATA",LOCAL.lower()),
            ("APPDATA",ROAMING.replace("\\","/")),
            ("APPDATA",ROAMING+"\\")):
            f=ProfileFixture();f.env[key]=value
            self.assertEqual(verdict(f),profile.MISMATCH)
            self.assertNotIn("metadata",f.calls)
        for index, value in ((1,r"C:\Elsewhere\Local"),(2,r"D:\Roaming"),(3,r"C:\Users\Public\Programs")):
            f=ProfileFixture();f.native[profile.FOLDERS[index]]=value
            if index<=2:f.env[profile.ENVIRONMENT[index]]=value
            self.assertEqual(verdict(f),profile.MISMATCH)
            self.assertNotIn("metadata",f.calls)

    def test_missing_unknown_or_unsafe_paths_not_observed(self):
        f=ProfileFixture();f.env["USERPROFILE"]=None
        self.assertEqual(verdict(f),gate.UNKNOWN)
        for bad in (r"C:\QA\..\Synthetic",r"\\server\home",r"C:\Users\NUL",r"C:/Users/Synthetic"):
            f=ProfileFixture();f.home=bad
            f.native[profile.PROFILE_ID]=bad;f.env["USERPROFILE"]=bad
            self.assertEqual(verdict(f),gate.UNKNOWN)
            self.assertNotIn("metadata",f.calls)
        f=ProfileFixture()
        with patch.object(f,"known_folder",side_effect=OSError("private path")):
            self.assertEqual(verdict(f),gate.UNKNOWN)
            self.assertIn("closed",f.calls)

    def test_metadata_wrong_volume_bad_identity_and_fail_closed(self):
        for stamps,expected in ((STAMPS[:3]+((88,13),),profile.MISMATCH),
                                 (STAMPS[:3]+(STAMPS[0],),profile.MISMATCH),
                                 (STAMPS[:3]+((0,13),),gate.UNKNOWN),
                                 (STAMPS[:3]+((True,13),),gate.UNKNOWN)):
            f=ProfileFixture();f.stamps=stamps
            self.assertEqual(verdict(f),expected)
        f=ProfileFixture()
        with patch.object(f,"directory_stamps",side_effect=OSError("private metadata")):
            self.assertEqual(verdict(f),gate.UNKNOWN)

    def test_changed_principal_host_or_profile_and_impersonation_fail(self):
        f=ProfileFixture()
        original=f.profile_token_reader
        count=0
        @contextmanager
        def changed():
            nonlocal count
            count+=1
            if count==2:f.bad[1]=user_blob(sid(5,21,100,200,300,1002))
            with original() as reader:yield reader
        with patch.object(f,"profile_token_reader",side_effect=changed):
            self.assertEqual(verdict(f),gate.UNKNOWN)
        for method,values in (
            ("platform",[f.target,(1,(10,0,26200),8)]),
            ("directory_stamps",[STAMPS,STAMPS[:3]+((99,14),)]),
            ("no_thread_token",[True,True,False])):
            f=ProfileFixture()
            with patch.object(f,method,side_effect=values):
                self.assertEqual(verdict(f),gate.UNKNOWN)

    def test_malformed_user_or_close_failure_returns_unknown(self):
        for invalid in (b"",bytes(24),user_blob(sid(5,18))[0]):
            f=ProfileFixture();f.bad[1]=(invalid,BASE)
            self.assertEqual(verdict(f),gate.UNKNOWN)
            self.assertNotIn("explicit-token-home",f.calls)
        f=ProfileFixture();original=f.profile_token_reader
        @contextmanager
        def bad_close():
            with original() as reader:yield reader
            raise OSError("private close error")
        with patch.object(f,"profile_token_reader",side_effect=bad_close):
            self.assertEqual(verdict(f),gate.UNKNOWN)

    def test_same_sid_but_changed_token_object_or_security_context_never_matches(self):
        for invalid in (statistics(modified=32),statistics(token=18),statistics(auth=21)):
            f=ProfileFixture();original=f.profile_token_reader
            @contextmanager
            def changed():
                with original() as (read, home):
                    def observe(kind):
                        result=read(kind)
                        if kind==10 and f.calls.count(10)>2:return invalid
                        return result
                    yield observe,home
            with patch.object(f,"profile_token_reader",side_effect=changed):
                self.assertEqual(verdict(f),gate.UNKNOWN)
        f=ProfileFixture();original_stamps=f.directory_stamps
        def modified(dirs):
            f.bad[10]=statistics(modified=32)
            return original_stamps(dirs)
        with patch.object(f,"directory_stamps",side_effect=modified):
            self.assertEqual(verdict(f),gate.UNKNOWN)
            self.assertEqual(f.calls.count("open"),1)
        for raw in ((bytes(55),BASE),statistics(token=0),statistics(kind=2)):
            f=ProfileFixture();f.bad[10]=raw
            self.assertEqual(verdict(f),gate.UNKNOWN)
            self.assertNotIn("explicit-token-home",f.calls)

    def test_native_metadata_adapter_only_reads_expected_directory_roles(self):
        rows=[SimpleNamespace(st_mode=stat.S_IFDIR,st_dev=v,st_ino=i) for v,i in STAMPS]
        with patch.object(profile,"_Native") as native, patch.object(profile.paths,"safe_paths",side_effect=rows) as safe:
            self.assertEqual(profile._Windows.directory_stamps(DIRS),STAMPS)
            native.return_value.fixed_ntfs.assert_called_once_with("C:\\")
            self.assertEqual([str(call.args[0]) for call in safe.call_args_list],list(DIRS))
        with patch.object(profile,"_Native") as native, patch.object(profile.paths,"safe_paths") as safe:
            native.return_value.fixed_ntfs.return_value=False
            with self.assertRaises(ValueError):profile._Windows.directory_stamps(DIRS)
            safe.assert_not_called()
        rows[0].st_mode=stat.S_IFREG
        with patch.object(profile,"_Native"),patch.object(profile.paths,"safe_paths",side_effect=rows) as safe:
            with self.assertRaises(ValueError):profile._Windows.directory_stamps(DIRS)
            self.assertEqual(safe.call_count,1)

    def test_same_borrowed_query_handle_used_for_profile_root_and_scope_close(self):
        closed=[];handle=0x333
        @contextmanager
        def owned():
            try:yield handle,lambda kind:(b"fixture",kind)
            finally:closed.append(handle)
        native=profile._Windows()
        with patch.object(native,"_own_query_token",side_effect=owned),patch.object(native,"_token_home",return_value=HOME) as query:
            with native.profile_token_reader() as (read,root):
                self.assertEqual(read(10),(b"fixture",10));self.assertEqual(root(),HOME)
                query.assert_called_once_with(handle)
                self.assertEqual(closed,[])
            self.assertEqual(closed,[handle])

    def test_explicit_token_profile_api_bounded_length_only(self):
        handle=0x1234
        def reply(token,buf,size):
            self.assertEqual(token,handle)
            n=cast(size, POINTER(W.DWORD));self.assertEqual(n[0],512)
            buf.value=HOME;n[0]=len(HOME)+1
            return True
        with patch.object(profile.paths,"_api",return_value=reply) as native:
            self.assertEqual(profile._Windows._token_home(handle),HOME)
            self.assertEqual(native.call_args.args[:2],("userenv","GetUserProfileDirectoryW"))
        for size_value in (0,1,513,len(HOME),len(HOME)+2):
            def bad(token,buf,size):
                buf.value=HOME;cast(size,POINTER(W.DWORD))[0]=size_value
                return True
            with patch.object(profile.paths,"_api",return_value=bad), self.assertRaises(ValueError):
                profile._Windows._token_home(handle)

    def test_cli_no_paths_and_unsupported_os_never_native(self):
        with patch.object(profile,"observe") as observe, patch("sys.stdout",new_callable=StringIO) as out:
            self.assertEqual(profile.main([HOME]),2)
            self.assertEqual(out.getvalue(),gate.UNKNOWN+"\n")
            observe.assert_not_called()
        with patch.object(profile.os,"name","posix"),patch.object(profile,"_Windows") as native:
            self.assertEqual(profile.observe(),gate.TARGET)
            native.assert_not_called()

if __name__ == "__main__":
    unittest.main()
