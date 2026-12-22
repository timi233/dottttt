"""Test adapter for the candidate Windows runtime, never imported by the product."""
from contextlib import nullcontext
import os
from types import SimpleNamespace
from unittest.mock import patch

import windows_ordinary_owned_runtime as runtime


class FreshOrdinaryShutdownReview:
    """Identify the selected listener and use only the explicit disposable scope."""

    def __init__(self, fixture_storage, port=0, *, before_reply=None):
        if not callable(fixture_storage):
            raise TypeError("an explicit disposable fixture storage factory is required")
        platform = (nullcontext() if os.name == "nt"
                    else patch.object(runtime, "os", SimpleNamespace(name="nt")))
        with platform:
            self._runtime = runtime.WindowsFreshOrdinaryRuntime(confirmed=True, port=port)
        self.thread = self._runtime._thread
        self.bound_listener = None
        self._fixture_storage = fixture_storage
        self._before_reply = before_reply

    @property
    def signal(self):
        return self._runtime.signal

    @property
    def server(self):
        return self.bound_listener if self.signal is not None else None

    def request_close(self):
        return self._runtime.request_close()

    def start(self):
        review = self

        class ObservedListener(runtime._FreshOrdinaryListener):
            def __init__(self, port, signal):
                super().__init__(port, signal)
                review.bound_listener = self
                if review._before_reply is not None:
                    original = self.RequestHandlerClass

                    class ObservedHandler(original):
                        def reply(handler, status, body, *args, **kwargs):
                            review._before_reply(handler, status)
                            return super().reply(status, body, *args, **kwargs)

                    self.RequestHandlerClass = ObservedHandler

        def explicit_fixture(*, confirmed, _owner_retired):
            if confirmed is not True:
                raise AssertionError("candidate did not explicitly request fresh storage")
            return self._fixture_storage(_owner_retired=_owner_retired)

        with patch.object(runtime, "_FreshOrdinaryListener", ObservedListener), \
                patch.object(runtime, "_open_new_ordinary_storage", new=explicit_fixture):
            return self._runtime.start()
