"""Source-only direct Mach-O dependency check for the two C archive fixtures.

Not an executable loader, signer, code identity, entitlement decision,
Aqua file reader or arbitrary pathname acquisition API. The owned hosted QA
caller supplies its exact, already compiled disposable helper. We read only
its bounded native header and load commands. Both C sources depend directly
on libSystem and the system dynamic linker; the Swift launcher and shipped
PyInstaller bundle have different dependency sets and are not accepted here.
"""
from hashlib import sha256
import os
from pathlib import Path
import platform
import stat
import struct


_HEADER = struct.Struct("<8I")
_COMMAND = struct.Struct("<2I")
_MAX_COMMAND_BYTES = 1 << 20
_MAX_COMMANDS = 512
_ARCH = {"arm64": 0x0100000c, "x86_64": 0x01000007}
_DYLIB = b"/usr/lib/libSystem.B.dylib"
_DYLINKER = b"/usr/lib/dyld"

# Reviewed Mach-O loader.h command numbers. The ordinary clang C executable
# uses these non-dependency metadata commands. Unknown commands stay refused
# until independently reviewed; no rule that blindly accepts future commands.
# LC_DYLD_INFO / LC_DYLD_INFO_ONLY contain offsets/sizes, not library paths.
_METADATA = frozenset((
    0x2, 0xb, 0x19, 0x1b, 0x1d, 0x1e, 0x22, 0x80000022,
    0x26, 0x29, 0x2a, 0x2b, 0x80000033, 0x80000034,
))
_LC_LOAD_DYLIB = 0xc
_LC_LOAD_DYLINKER = 0xe
_LC_MAIN = 0x80000028
_LC_BUILD_VERSION = 0x32
_LC_VERSION_MIN_MACOSX = 0x24


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def header_fields(raw, architecture):
    require(type(raw) is bytes and len(raw) == _HEADER.size, "short Mach-O header")
    magic, cpu, _subtype, filetype, count, size, flags, reserved = _HEADER.unpack(raw)
    require(architecture in _ARCH and magic == 0xfeedfacf and cpu == _ARCH[architecture]
            and filetype == 2 and reserved == 0, "expected thin native 64-bit Mach-O executable")
    require(0 < count <= _MAX_COMMANDS and 8*count <= size <= _MAX_COMMAND_BYTES and size%8 == 0,
            "Mach-O load-command region exceeds QA bound")
    # Require MH_DYLDLINK + MH_TWOLEVEL; no MH_FORCE_FLAT or prebound image.
    require(flags & 0x84 == 0x84 and not flags & (0x100 | 0x10),
            "unsupported Mach-O linkage flags")
    return count,size


def command_string(body, offset, expected):
    require(len(body) > offset and struct.unpack_from("<I",body,8)[0] == offset,
            "noncanonical Mach-O loader string offset")
    value,sep,tail = body[offset:].partition(b"\0")
    require(sep == b"\0" and value == expected and not any(tail),
            "non-system or noncanonical direct Mach-O loader path")


def verify_load_commands(header, commands, *, architecture):
    """Return the exact load-table fingerprint or refuse (no file I/O)."""
    count,size = header_fields(header,architecture)
    require(type(commands) is bytes and len(commands) == size, "truncated or extra Mach-O load commands")
    position = 0
    dylds = libraries = launch = target = 0
    for _ in range(count):
        require(position+_COMMAND.size <= size, "truncated Mach-O load command header")
        kind,length = _COMMAND.unpack_from(commands,position)
        require(length >= 8 and length%8 == 0 and position+length <= size,
                "invalid Mach-O command size")
        body = commands[position:position+length]
        position += length
        if kind == _LC_LOAD_DYLIB:
            command_string(body,24,_DYLIB)
            libraries += 1
        elif kind == _LC_LOAD_DYLINKER:
            command_string(body,12,_DYLINKER)
            dylds += 1
        elif kind == _LC_MAIN:
            require(length == 24, "malformed Mach-O entry command")
            launch += 1
        elif kind == _LC_BUILD_VERSION:
            require(length >= 24, "malformed Mach-O build version")
            native_platform,_,_,tool_count = struct.unpack_from("<4I",body,8)
            require(native_platform == 1 and length == 24+8*tool_count,
                    "not a canonical macOS native build target")
            target += 1
        elif kind == _LC_VERSION_MIN_MACOSX:
            require(length == 16, "malformed Mach-O minimum macOS version")
            target += 1
        else:
            # Reject LC_RPATH, DYLD_ENVIRONMENT, alternate dependency
            # classes (weak/lazy/reexport/upward), linker options, and all
            # unknown commands. No general Mach-O semantic verifier claim.
            require(kind in _METADATA,
                    f"unreviewed Mach-O load command 0x{kind:08x}")
    require(position == size and (dylds,libraries,launch,target) == (1,1,1,1),
            "expected exactly one system dyld, one libSystem and native main/target")
    return sha256(header+commands).hexdigest()


def stamp(info):
    return (info.st_dev,info.st_ino,info.st_size,info.st_mode,info.st_nlink,
            info.st_uid,info.st_mtime_ns,info.st_ctime_ns)


def audit_compiled_c_helper(binary):
    """Read load table of one actual trusted, private hosted test build.

    This is intentionally used only immediately after fixture compilation or
    its existing ad-hoc seal, not by the runtime reader/writer. It does not
    secure reopening an arbitrary selected file or make atomic guarantees
    against a malicious same-UID process replacing the helper before launch.
    """
    p = Path(binary)
    require(all(hasattr(os,k) for k in ("O_NOFOLLOW","O_CLOEXEC","O_NONBLOCK")),
            "native no-follow metadata acquisition unavailable")
    owner = p.parent.lstat()
    initial = p.lstat()
    require(stat.S_ISDIR(owner.st_mode) and owner.st_uid == os.geteuid()
            and stat.S_IMODE(owner.st_mode) == 0o700, "private compiled fixture directory required")
    require(stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1
            and initial.st_uid == os.geteuid() and initial.st_mode & stat.S_IXUSR
            and not initial.st_mode & 0o6022, "private compiled helper regular file required")
    fd = os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    try:
        require(stamp(os.fstat(fd)) == stamp(initial), "compiled helper identity changed")
        def take(n):
            chunks = bytearray()
            while len(chunks) < n:
                block = os.read(fd,n-len(chunks))
                require(block, "truncated compiled helper load table")
                chunks.extend(block)
            return bytes(chunks)
        architecture = platform.machine()
        header = take(_HEADER.size)
        _,size = header_fields(header,architecture)
        require(initial.st_size >= _HEADER.size+size, "compiled helper load table outside file")
        digest = verify_load_commands(header,take(size),architecture=architecture)
        require(stamp(os.fstat(fd)) == stamp(initial) and stamp(p.lstat()) == stamp(initial),
                "compiled helper identity changed")
        return digest
    finally:
        os.close(fd)
