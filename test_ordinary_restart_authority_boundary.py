"""Two-process disposable refusal evidence, not a product reopen or grant."""
from contextlib import ExitStack, closing, contextmanager
from multiprocessing import get_context
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory, gettempdir
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI
from evidence.desktop import test_windows_ordinary_fresh_storage as portable
import mobile_windows_private_workspace as native
from ordinary_shutdown_ui import OrdinaryShutdownState as State
import windows_ordinary_fresh_storage as storage
import windows_ordinary_owned_runtime as runtime


_PREFIX = "ordinary-restart-refusal-"
_TITLE = "同名的合成会话"
_ID = re.compile("[a-f0-9]{32}")


def _windows_disposable():
    runner = os.environ.get("RUNNER_TEMP")
    return (os.name == "nt" and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and runner
            and os.environ.get("RUNNER_OS") == "Windows" and os.environ.get("RUNNER_ARCH") == "X64"
            and sys.getwindowsversion().product_type == 3 and sys.getwindowsversion().build == 26100
            and Path(gettempdir()).resolve(strict=True) == Path(runner).resolve(strict=True))


def _fixture_root(profile):
    parent = profile.parent
    if (profile.name != "profile" or not parent.name.startswith(_PREFIX)
            or parent.parent != Path(gettempdir()).resolve(strict=True)
            or profile.resolve(strict=True) != profile
            or any(not stat.S_ISDIR(path.lstat().st_mode)
                   or getattr(path.lstat(), "st_file_attributes", 0) & 0x400 for path in (parent, profile))):
        raise AssertionError("refused non-disposable workspace profile")
    if os.name == "nt" and not _windows_disposable():
        raise AssertionError("refused a non-hosted Windows checkout")


@contextmanager
def _fixture_platform(profile):
    _fixture_root(profile)
    with ExitStack() as stack:
        if os.name == "nt":
            # Real NTFS and NativeCreation, but this test-only KnownFolder
            # binding is not proof about the Windows runner's genuine profile.
            stack.enter_context(patch.object(native, "_known_local_data", return_value=str(profile)))
            stack.enter_context(patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}))
        else:
            api = portable._PortableOperations()

            @contextmanager
            def held(_api, path, *, checked_close, create_right):
                before = path.lstat()
                if not checked_close or create_right != 4 or before.st_mode & 0o077:
                    raise AssertionError("unexpected portable fixture scope")
                def review():
                    now = path.lstat()
                    if (now.st_dev, now.st_ino) != (before.st_dev, before.st_ino):
                        raise AssertionError("changed portable fixture directory")
                yield portable._SID, before.st_dev, review
                review()

            stack.enter_context(patch.object(runtime, "os", SimpleNamespace(name="nt")))
            stack.enter_context(patch.object(storage, "os", SimpleNamespace(name="nt", getpid=os.getpid)))
            stack.enter_context(patch.object(storage, "_NativeCreation", return_value=api))
            stack.enter_context(patch.object(storage, "_local_vendor", return_value=profile / "Dottttt"))
            stack.enter_context(patch.object(storage, "_local_shape"))
            stack.enter_context(patch.object(storage, "_held_creation_parent", held))
            stack.enter_context(patch.object(storage, "_held_vendor", held))
        yield


def _first(profile):
    with _fixture_platform(profile):
        if (profile / "Dottttt").exists():
            raise AssertionError("the first fixture must not adopt any previous path")
        agent = runtime.WindowsFreshOrdinaryRuntime(confirmed=True)
        try:
            port = agent.start()
            client = AssistantAPI(port)
            cfg = client.request("/api/config")
            if cfg.get("mode") != "offline" or cfg.get("model") is not None:
                raise AssertionError("not the isolated offline source runtime")
            original = client.request("/api/assistant/threads", {"title": _TITLE})
            decoy = client.request("/api/assistant/threads", {"title": _TITLE})
            if (not all(_ID.fullmatch(row["id"]) and row["title"] == _TITLE for row in (original, decoy))
                    or original["id"] == decoy["id"]
                    or client.request("/api/assistant").get("threads") != [decoy, original]):
                raise AssertionError("the same-name fixture did not preserve distinct receipts")
        finally:
            agent.request_close()
            if agent._thread.ident is not None:
                agent._thread.join(15)
        if agent._thread.is_alive() or agent.signal.state() is not State.CLOSED:
            raise AssertionError("the original service did not close cleanly")
        return {"pid": os.getpid(), "original": original, "decoy": decoy}


def _second(profile):
    with _fixture_platform(profile):
        # The new PID has no live registry entry. Even a fresh opaque object
        # cannot trigger KnownFolder lookup or a SQL read on this path.
        with (patch.object(storage, "_local_vendor", side_effect=AssertionError("scope resolved")) as lookup,
              patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected connection")) as sql):
            for opaque in (None, storage._ClosedOrdinaryObservation()):
                try:
                    storage._observe_closed_ordinary_workspace(opaque, confirmed=True)
                except ValueError:
                    pass
                else:
                    raise AssertionError("cold process accepted an unregistered observation")
            if lookup.called or sql.called:
                raise AssertionError("unregistered observation touched storage")

        original_provider = runtime._open_new_ordinary_storage
        provider_refusals = []
        listener = []
        original_listener = runtime._FreshOrdinaryListener.__init__

        @contextmanager
        def observe_refusal(*, confirmed, _owner_retired):
            try:
                with original_provider(confirmed=confirmed, _owner_retired=_owner_retired) as stores:
                    yield stores
            except FileExistsError as exc:
                if exc.args != ("ordinary data path already exists",):
                    raise AssertionError("unexpected occupied-path refusal") from None
                provider_refusals.append(True)
                raise

        def observe_listener(server, *args, **kwargs):
            original_listener(server, *args, **kwargs)
            listener.append(server.socket)

        agent = runtime.WindowsFreshOrdinaryRuntime(confirmed=True)
        with (patch.object(runtime, "_open_new_ordinary_storage", observe_refusal),
              patch.object(runtime._FreshOrdinaryListener, "__init__", observe_listener),
              patch.object(sqlite3, "connect", side_effect=AssertionError("unexpected connection")) as sql):
            try:
                try:
                    agent.start()
                except RuntimeError as exc:
                    if str(exc) != "the fresh ordinary service did not become ready":
                        raise AssertionError("unexpected startup result") from None
                else:
                    raise AssertionError("fresh entry reported an existing workspace ready")
            finally:
                agent.request_close()
                if agent._thread.ident is not None:
                    agent._thread.join(15)
            if (agent._thread.is_alive() or agent.signal is not None or sql.called
                    or provider_refusals != [True] or len(listener) != 1 or listener[0].fileno() != -1):
                raise AssertionError("the same fixed path was not refused before SQLite startup")
        return {"pid": os.getpid(), "outcome": "no_restart_authority_existing_path_refused_before_sqlite"}


def _child(profile, phase, reply):
    with reply:
        reply.send(_first(profile) if phase == "create" else _second(profile))


class OrdinaryRestartAuthorityBoundary(unittest.TestCase):
    def test_running_a_worker_does_not_mint_the_narrow_closed_observation(self):
        prior_worker = SimpleNamespace(worker=SimpleNamespace(ident=17))
        fail_if_read = object()
        with self.assertRaisesRegex(ValueError, "background drain is not certified"):
            storage._capture_closed_stores(fail_if_read, fail_if_read, fail_if_read, fail_if_read,
                                           fail_if_read, (prior_worker, None, None))

    def run_child(self, profile, phase):
        context = get_context("spawn")
        reader, writer = context.Pipe(duplex=False)
        child = context.Process(target=_child, args=(profile, phase, writer))
        with reader, writer:
            child.start()
            writer.close()
            try:
                self.assertTrue(reader.poll(35), "disposable source child did not resolve")
                outcome = reader.recv()
            finally:
                child.join(8)
                if child.is_alive():
                    child.kill()  # Failed temporary test only; never a clean receipt.
                    child.join(5)
                code = child.exitcode
                child.close()
        self.assertEqual(code, 0)
        return outcome

    @staticmethod
    def snapshot(data):
        return {path.name: (path.stat().st_dev, path.stat().st_ino, path.stat().st_mtime_ns, path.read_bytes())
                for path in data.iterdir()}

    def test_new_process_refuses_existing_fixed_pair_and_retains_exact_same_name_receipts(self):
        if os.name == "nt" and not _windows_disposable():
            self.skipTest("native fixture requires disposable hosted Windows runner temp")
        with TemporaryDirectory(prefix=_PREFIX) as temp:
            profile = Path(temp).resolve(strict=True) / "profile"
            if os.name == "nt":
                api = native._NativeCreation()
                api.create_directory(str(profile), api.user_sid())
            else:
                profile.mkdir(mode=0o700)
            first = self.run_child(profile, "create")
            data = profile / "Dottttt" / "data"
            before = self.snapshot(data)
            self.assertEqual(set(before), {native._APP, native._LEASE})
            second = self.run_child(profile, "reopen")
            self.assertNotEqual(first["pid"], second["pid"])
            self.assertEqual(second["outcome"], "no_restart_authority_existing_path_refused_before_sqlite")
            self.assertTrue(self.snapshot(data) == before, "the refused process changed the exact synthetic pair")
            # Test controller only, using receipt IDs held in its own memory.
            # This read-only fixture comparison is not a service reopen.
            with closing(sqlite3.connect((data / native._APP).as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                for row in (first["original"], first["decoy"]):
                    self.assertEqual(db.execute("SELECT id,title,created_at FROM assistant_threads WHERE id=?",
                                                (row["id"],)).fetchall(),
                                     [(row["id"], row["title"], row["created_at"])])
                self.assertEqual(db.execute("SELECT count(*) FROM assistant_threads").fetchone(), (2,))
            self.assertTrue(self.snapshot(data) == before, "read-only receipt comparison changed the pair")
