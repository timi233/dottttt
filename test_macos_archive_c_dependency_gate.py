"""Byte-constructed header/load tables, never runnable binaries or signing proof."""
from pathlib import Path
import os
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence.desktop import macos_archive_c_dependency_gate as gate


def packed(kind, body=b""):
    size = 8+len(body)
    extra = (-size)%8
    return struct.pack("<II",kind,size+extra)+body+b"\0"*extra


def lib(path=b"/usr/lib/libSystem.B.dylib",kind=0xc):
    return packed(kind,struct.pack("<4I",24,0,0,0)+path+b"\0")


def loader(path=b"/usr/lib/dyld",kind=0xe):
    return packed(kind,struct.pack("<I",12)+path+b"\0")


def main():
    return packed(0x80000028,struct.pack("<QQ",0,0))


def version(platform=1):
    return packed(0x32,struct.pack("<4I",platform,0,0,0))


def table(*commands,**changes):
    raw = b"".join(commands)
    fields = [0xfeedfacf,0x0100000c,0,2,len(commands),len(raw),0x00200085,0]
    for index,value in changes.items():
        fields[int(index)] = value
    return struct.pack("<8I",*fields),raw


class CDependencyControls(unittest.TestCase):
    def good(self):
        return (packed(0x1b,b"\0"*16),loader(),main(),version(),lib())

    def check(self,*commands,**changes):
        return gate.verify_load_commands(*table(*commands,**changes),architecture="arm64")

    def test_exact_system_only_thin_native_executable_and_stable_digest(self):
        self.assertRegex(self.check(*self.good()),r"^[0-9a-f]{64}$")
        self.assertEqual(self.check(*self.good()),self.check(*self.good()))
        intel = table(*self.good(),**{"1":0x01000007})
        self.assertRegex(gate.verify_load_commands(*intel,architecture="x86_64"),r"^[0-9a-f]{64}$")

    def test_no_local_other_system_relative_or_alternate_dependency(self):
        for wrong in (b"@rpath/libSystem.B.dylib",b"@loader_path/libSystem.B.dylib",
                      b"/tmp/libSystem.B.dylib",b"/usr/local/lib/libSystem.B.dylib",
                      b"/usr/lib/libc++.1.dylib",b"/usr/lib/../lib/libSystem.B.dylib"):
            with self.subTest(path=wrong), self.assertRaisesRegex(ValueError,"loader path"):
                self.check(*self.good()[:-1],lib(wrong))
        for kind in (0x80000018,0x8000001f,0x80000023,0x20,0xd,0x10):
            with self.subTest(command=kind),self.assertRaisesRegex(ValueError,"unreviewed"):
                self.check(*self.good(),lib(kind=kind))
        for bad in (b"@rpath/dyld",b"/tmp/dyld",b"/usr/lib/dyld2"):
            with self.assertRaisesRegex(ValueError,"loader path"):
                self.check(loader(bad),main(),version(),lib())

    def test_rpath_environment_linker_option_and_unknown_commands_refused(self):
        for kind in (0x8000001c,0x27,0x2d,0x80001234,0x40):
            self.assertRaisesRegex(ValueError,"unreviewed",self.check,*self.good(),
                                   packed(kind,struct.pack("<I",12)+b"/tmp\0"))
        with self.assertRaisesRegex(ValueError,"exactly one"):
            self.check(*self.good(),lib())
        with self.assertRaisesRegex(ValueError,"exactly one"):
            self.check(*self.good(),loader())
        with self.assertRaisesRegex(ValueError,"exactly one"):
            self.check(*self.good()[:-1])

    def test_wrong_arch_platform_binary_type_and_force_flat_namespace_refused(self):
        for field,value in (("0",0xcafebabe),("1",0x01000007),("3",6),("7",1),("6",0x100|0x84),
                            ("6",0x84|0x10),("6",0)):
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.check(*self.good(),**{field:value})
        with self.assertRaisesRegex(ValueError,"macOS native"):
            self.check(loader(),main(),version(2),lib())

    def test_command_sizes_offsets_hidden_string_bytes_and_bounds(self):
        for kind,bad in (
            (0xc,packed(0xc,struct.pack("<4I",25,0,0,0)+b"x/usr/lib/libSystem.B.dylib\0")),
            (0xc,lib(b"/usr/lib/libSystem.B.dylib\0other")),
            (0xe,packed(0xe,struct.pack("<I",0)+b"/usr/lib/dyld\0")),
            (0xe,struct.pack("<II",0xe,0)),
        ):
            with self.subTest(command=kind),self.assertRaises(ValueError):
                self.check(*self.good(),bad)
        header,raw = table(*self.good())
        for value in (raw[:-1],raw+b"\0"):
            with self.assertRaisesRegex(ValueError,"truncated or extra"):
                gate.verify_load_commands(header,value,architecture="arm64")
        for size in (0,0x100008):
            with self.assertRaisesRegex(ValueError,"QA bound"):
                self.check(*self.good(),**{"5":size})
        with self.assertRaisesRegex(ValueError,"QA bound"):
            self.check(*self.good(),**{"4":513})


@unittest.skipUnless(os.name=="posix" and hasattr(os,"O_NOFOLLOW"),"POSIX metadata-only fixture")
class CompiledHelperMetadataTest(unittest.TestCase):
    def test_read_only_bounded_load_table_and_reject_link_or_identity_change(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)/"header-only"
            header,commands=table(loader(),main(),version(),lib())
            # Deliberately non-executable Mach-O body; mode enables metadata
            # QA checks only. Nothing attempts to run the file.
            trailer=b"not an executable segment"
            p.write_bytes(header+commands+trailer)
            p.chmod(0o700)
            real = os.read
            reads = []
            def read(fd,n):
                got=real(fd,n)
                reads.append(len(got))
                return got
            with patch.object(gate.platform,"machine",return_value="arm64"),patch.object(os,"read",read):
                self.assertRegex(gate.audit_compiled_c_helper(p),r"^[0-9a-f]{64}$")
            self.assertEqual(sum(reads),len(header)+len(commands))
            alias = p.with_name("alias")
            alias.symlink_to(p)
            with self.assertRaisesRegex(ValueError,"regular file"):
                gate.audit_compiled_c_helper(alias)
            alias.unlink()
            os.link(p,alias)
            with self.assertRaisesRegex(ValueError,"regular file"):
                gate.audit_compiled_c_helper(p)
            alias.unlink()
            changed=[]
            def read_and_change(fd,n):
                got=real(fd,n)
                if not changed:
                    p.write_bytes(header+commands+b"different executable body")
                    changed.append(True)
                return got
            with patch.object(gate.platform,"machine",return_value="arm64"),patch.object(os,"read",read_and_change):
                with self.assertRaisesRegex(ValueError,"identity changed"):
                    gate.audit_compiled_c_helper(p)


if __name__=="__main__":
    unittest.main()
