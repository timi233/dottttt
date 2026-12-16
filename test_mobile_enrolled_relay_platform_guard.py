"""First-party relay initialization is not the installed Windows readiness flow."""
import builtins
import socket
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from mobile_coordinator_service import LoopbackCoordinator
from mobile_enrolled_conversation_scope import EnrolledConversationGrant, _EnrolledConversationOwner
from mobile_enrolled_relay_text import _EnrolledMailboxText, open_enrolled_mailbox_text_channel
from mobile_outbound_owner import DesktopOutboundPeer


class RelayPlatformGate(unittest.TestCase):
    def setUp(self):
        self.owner = object.__new__(_EnrolledConversationOwner)
        self.channel = object.__new__(_EnrolledMailboxText)
        self.channel._split = True
        self.channel._owner = self.owner
        self.args = dict(owner=self.owner, coordinator=object.__new__(LoopbackCoordinator),
                         peer=object.__new__(DesktopOutboundPeer), scope=object.__new__(EnrolledConversationGrant))

    def test_unsupported_desktop_refuses_before_owner_store_or_transferred_resources(self):
        # Exact product classes, not merely evidence dictionaries; unfinished
        # objects must not be dereferenced on a currently unsupported host.
        for platform in ("win32", "darwin"):
            with self.subTest(platform=platform), patch.object(sys, "platform", platform), \
                    patch.object(_EnrolledConversationOwner, "_local", side_effect=AssertionError("owner sampled")), \
                    patch.object(sqlite3, "connect", side_effect=AssertionError("opened SQLite")), \
                    patch.object(socket, "socket", side_effect=AssertionError("opened network")), \
                    patch.object(subprocess, "Popen", side_effect=AssertionError("launched child")):
                self.assertIsNone(open_enrolled_mailbox_text_channel(enabled=True, confirmed=True, **self.args))

    def test_declined_or_unsupported_binding_does_not_load_native_control(self):
        load = builtins.__import__

        def import_only_supported(name, *args, **kwargs):
            if name in ("mobile_native_child_supervisor", "mobile_local_operation_ipc"):
                raise AssertionError("loaded native operation controls")
            return load(name, *args, **kwargs)

        for platform, confirmed in (("win32", True), ("darwin", True), ("linux", False), ("linux", 1)):
            with self.subTest(platform=platform, confirmed=confirmed), patch.object(sys, "platform", platform), \
                    patch.object(builtins, "__import__", side_effect=import_only_supported), \
                    patch.object(_EnrolledConversationOwner, "_local", side_effect=AssertionError("owner sampled")):
                self.assertFalse(self.channel.bind_inherited_operations(object(), object(), confirmed=confirmed))

    def test_linux_still_requires_both_distinct_flags_and_the_existing_owner(self):
        # Check the original closed Linux path too, without constructing a
        # working owner or initializing platform sockets or enrollment.
        with patch.object(sys, "platform", "linux"), \
                patch.object(_EnrolledConversationOwner, "_local", autospec=True, return_value=False) as check:
            self.assertIsNone(open_enrolled_mailbox_text_channel(**self.args))
            self.assertIsNone(open_enrolled_mailbox_text_channel(enabled=1, confirmed=True, **self.args))
            self.assertIsNone(open_enrolled_mailbox_text_channel(enabled=True, confirmed=1, **self.args))
            check.assert_not_called()
            self.assertIsNone(open_enrolled_mailbox_text_channel(enabled=True, confirmed=True, **self.args))
            check.assert_called_once_with(self.owner)


if __name__ == "__main__":
    unittest.main()
