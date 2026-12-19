"""Synthetic ordinary first-start ordering. The real desktop server owns only loopback."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import current_thread
import unittest
from unittest.mock import patch

import server
import windows_launcher as launcher


def exclusive(sock):
    if sys.platform == "win32":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", 0))
    return sock.getsockname()[1]


class OrdinaryDirectoryFirstStart(unittest.TestCase):
    def setUp(self):
        profile = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(profile)}))
        self.vendor = profile / "Dottttt"
        self.data = self.vendor / "data"
        self.dialog = self.enterContext(patch("tkinter.messagebox.showerror"))
        self.gui = self.enterContext(patch.object(launcher, "run_gui", side_effect=self.inspect_gui))
        self.sources = []

    def inspect_gui(self, port, web, *, model_setup, phone_setup_context):
        self.assertFalse(web)
        self.assertTrue((self.data / "assistant.sqlite").is_file())
        self.assertTrue((self.data / "assistant.sqlite.service-lock").is_file())
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request("GET", "/api/assistant")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertFalse(json.loads(response.read())["model_enabled"])
        self.sources.append(model_setup[1].source)

    def test_blocked_first_launch_leaves_no_vendor_then_retry_creates_ordinary_database(self):
        with socket.socket() as occupied:
            port = exclusive(occupied)
            occupied.listen(1)
            self.assertEqual(launcher.main(["--port", str(port)]), 1)
            self.assertFalse(self.vendor.exists())
            self.gui.assert_not_called()
            self.assertEqual(self.dialog.call_args.args[0], "Dottttt · 本机端口不可用")
            occupied.setblocking(False)
            with self.assertRaises(BlockingIOError):
                occupied.accept()
        self.assertEqual(launcher.main(["--port", str(port)]), 0)
        self.assertEqual(self.sources, ["missing"])
        self.dialog.assert_called_once()

    def test_new_directory_contested_after_bind_does_not_open_sqlite_or_report_ready(self):
        with socket.socket() as probe:
            port = exclusive(probe)
        original_bind = server.ThreadingHTTPServer.server_bind
        marker = self.data / "other-owner.txt"
        def competing_creation(httpd):
            original_bind(httpd)
            self.assertEqual(current_thread().name, "owned-loopback-server")
            self.data.mkdir(parents=True)
            marker.write_bytes(b"preserve this independent directory")
        with patch.object(server.ThreadingHTTPServer, "server_bind", competing_creation), \
             patch.object(launcher.LocalModelPreferences, "load", side_effect=AssertionError("no pre-creation read")):
            self.assertEqual(launcher.main(["--port", str(port)]), 1)
        self.gui.assert_not_called()
        self.assertEqual(list(self.data.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"preserve this independent directory")
        # Failure after bind must relinquish exactly this launcher's port.
        with socket.socket() as probe:
            if sys.platform == "win32":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))

    def test_existing_profile_does_not_relabel_unavailable_settings_as_missing(self):
        self.data.mkdir(parents=True)
        (self.data / "model-preferences").write_bytes(b"not a settings directory")
        with socket.socket() as probe:
            port = exclusive(probe)
        self.assertEqual(launcher.main(["--port", str(port)]), 0)
        self.assertEqual(self.sources, ["unavailable"])
        self.assertEqual((self.data / "model-preferences").read_bytes(), b"not a settings directory")


if __name__ == "__main__":
    unittest.main()
