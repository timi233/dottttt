"""Read-only QA process/default-profile observation; never an authorization.

Only run in an independently approved disposable desktop; no arguments, no
account enumeration, settings, installation, data-path access or network.
Unlike the token-only screen, this checks actual current-user KnownFolders and
the inheritance used by the ordinary launcher. It emits only fixed status.
"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import stat
import sys

from evidence.desktop import windows_standard_target_gate as gate
from evidence.desktop import windows_target_preflight as paths
from mobile_windows_private_acl import _Native, _local_shape

MATCH = "candidate_process_profile_context_only"
MISMATCH = "ineligible_profile"
PROFILE_ID = "5e6c858f-0e22-4760-9afe-ea3317b67173"
ROAMING_ID = "3eb685db-65f9-4cf6-a03a-e3ef65729f3d"
FOLDERS = (PROFILE_ID, paths.LOCAL_APP_DATA_ID, ROAMING_ID, paths.PROGRAMS_ID)
ENVIRONMENT = ("USERPROFILE", "LOCALAPPDATA", "APPDATA")


def _profile_paths(token_home, native, environment):
    # Comparing Path objects would fold aliases and case. The actual normal
    # launcher treats the raw local KnownFolder spelling as significant.
    gate._need(type(native) is tuple and len(native) == 4 and
               type(environment) is tuple and len(environment) == 3)
    gate._need(all(type(text) is str and text for text in (token_home, *native, *environment)))
    home, local, roaming, programs = native
    if token_home != home or environment != (home, local, roaming):
        return None
    for raw in native:
        _local_shape(raw)  # bounded drive path; no device/UNC, stream, dot/alias components
    if (local, roaming, programs) != (
            home + r"\AppData\Local",
            home + r"\AppData\Roaming",
            home + r"\AppData\Roaming\Microsoft\Windows\Start Menu\Programs"):
        # This screening deliberately accepts only a freshly prepared QA
        # default profile, not arbitrary redirected ordinary user folders.
        return None
    return native


def _token_stamp(read):
    # Native x64 TOKEN_STATISTICS: TokenId, AuthenticationId and ModifiedId
    # are LUIDs. Compare only within this observation (not credentials).
    raw, _ = read(10)
    gate._need(len(raw) == 56 and int.from_bytes(raw[24:28], "little") == 1)
    values = raw[:8], raw[8:16], raw[48:56]
    gate._need(all(any(value) for value in values))
    return values


def _snapshot(api):
    host = api.platform()
    product, version, width = host
    machines = api.machines() if (product == 1 and version[:2] == (10, 0)
                                  and version[2] in gate.BUILDS and width == 8) else None
    if machines != (0, 0x8664):
        return gate.TARGET, None
    session = api.session()
    if not 0 < session < 0xffffffff or not api.no_thread_token():
        return gate.TOKEN, None
    with api.profile_token_reader() as (read, token_home):
        # Reuse the reviewed gate's strict process/token/group semantics.
        # No profile query is allowed until all of these are true.
        stamp = _token_stamp(read)
        if not gate._token_match(read, session):
            return gate.TOKEN, None
        data, base = read(1)  # TokenUser; pointer bounded within its returned buffer.
        gate._need(len(data) >= 16)
        sid = gate._sid(data, base, int.from_bytes(data[:8], "little"), 16)
        # Identity binds the two snapshots; it is neither printed nor saved.
        gate._need(sid[2:8] == b"\0\0\0\0\0\5" and sid[1] == 5 and
                   int.from_bytes(sid[8:12], "little") == 21)
        # The explicit root query borrows the same queried primary token, not
        # a linked token, environment-supplied account or arbitrary user.
        from_token = token_home()
        native = tuple(api.known_folder(identifier) for identifier in FOLDERS)
        environment = tuple(api.inherited(name) for name in ENVIRONMENT)
        profile = _profile_paths(from_token, native, environment)
        if profile is None:
            return MISMATCH, None
        stamps = api.directory_stamps(profile)
        gate._need(type(stamps) is tuple and len(stamps) == 4 and
                   all(type(x) is tuple and len(x) == 2 and
                       all(type(n) is int and n > 0 for n in x) for x in stamps))
        if len(set(stamps)) != len(stamps) or len({x[0] for x in stamps}) != 1:
            return MISMATCH, None
        if _token_stamp(read) != stamp:
            return gate.UNKNOWN, None
    # A denied close or changed impersonation cannot publish the snapshot.
    if not api.no_thread_token():
        return gate.TOKEN, None
    return MATCH, (host, machines, session, sid, stamp, profile, stamps)


def _screen(api):
    verdict, first = _snapshot(api)
    if verdict != MATCH:
        return verdict
    result, second = _snapshot(api)
    # No permission or subsequent path is produced, even on a match.
    return MATCH if result == MATCH and first == second else gate.UNKNOWN


class _Windows(gate._Windows):
    @staticmethod
    def _token_home(token):
        # GetUserProfileDirectoryW accepts the TOKEN_QUERY handle and does not
        # load/provision a profile; bounded output, no retries or growth.
        fn = paths._api("userenv", "GetUserProfileDirectoryW", W.BOOL, W.HANDLE,
                        W.LPWSTR, C.POINTER(W.DWORD))
        buf = C.create_unicode_buffer(512)
        size = W.DWORD(len(buf))
        gate._need(fn(token, buf, C.byref(size)) and 2 <= size.value <= len(buf)
                   and buf[size.value - 1] == "\0" and len(buf.value) == size.value - 1)
        return buf.value

    @contextmanager
    def profile_token_reader(self):
        # Existing native query lifecycle; no extra rights, duplicated token
        # or linked-token handle. Keep it until read-only sample completes.
        with self._own_query_token() as (token, read):
            yield read, lambda: self._token_home(token)

    @staticmethod
    def known_folder(identifier):
        return paths.known_folder_text(identifier)  # current user, no create

    @staticmethod
    def inherited(name):
        return os.environ.get(name)

    @staticmethod
    def directory_stamps(profile):
        # Only directory metadata at the four verified paths/ancestors.
        # No app data, artifact, registration, ACL repair or workspace open.
        native = _Native()
        drive, _ = _local_shape(profile[0])
        gate._need(native.fixed_ntfs(drive))
        identities = []
        for raw in profile:
            info = paths.safe_paths(Path(raw))
            gate._need(stat.S_ISDIR(info.st_mode))
            identities.append((info.st_dev, info.st_ino))
        return tuple(identities)


def observe():
    if os.name != "nt":
        return gate.TARGET
    try:
        return _screen(_Windows())
    except (ValueError, OSError, TypeError, IndexError, AttributeError):
        return gate.UNKNOWN


def main(argv):
    result = gate.UNKNOWN if argv else observe()
    print(result)
    return 0 if result == MATCH else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
