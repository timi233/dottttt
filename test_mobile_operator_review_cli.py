import json
import unittest

from mobile_operator_review_cli import _visible_literal


class OperatorReviewRendering(unittest.TestCase):
    def test_full_exact_unicode_with_no_terminal_controls_or_hidden_direction(self):
        original = ('真实中文 🐸 ["hello"] \\ alpha\n'
                    '\x1b[31m\x7f\r\t\u202e字\u2069\u200b\u2028\u00a0\ufe0f'
                    '\u034f\u0301\u0627\U000e0001\U0001f9ea')
        rendered = _visible_literal(original)
        self.assertEqual(json.loads(rendered), original)
        self.assertIn("真实中文", rendered)
        self.assertIn("🐸", rendered)
        for unsafe in "\x1b\x7f\r\t\n\u202e\u2069\u200b\u2028\u00a0\u034f\ufe0f\u0301\u0627\U000e0001":
            self.assertNotIn(unsafe, rendered)

    def test_explicit_whitespace_and_backslashes_round_trip(self):
        original = "  lead \\n literal\nlast  "
        self.assertEqual(json.loads(_visible_literal(original)), original)
        self.assertEqual(_visible_literal(original)[0], '"')
        self.assertEqual(_visible_literal(original)[-1], '"')


class _RecordingConsole:
    def __init__(self, choice=None, *, tty=True):
        self.choice, self.tty, self.lines, self.reads = choice, tty, [], 0

    def usable(self):
        return self.tty

    def write(self, line):
        self.lines.append(line)

    def read(self):
        self.reads += 1
        if isinstance(self.choice, BaseException):
            raise self.choice
        if callable(self.choice):
            return self.choice()
        return self.choice


class OperatorReviewDecision(unittest.TestCase):
    scope = dict(deployment="fixture-deploy", desktop="fixture-host", device="fixture-phone",
                 session="fixture-session", workspace="fixture-workspace",
                 thread_id="a"*32, generation="b"*32)
    operation = "3fe53d84-f51c-4b0c-91eb-382f3c2b8295"
    prompt = "确认合成消息。\n后半部分也必须显示。 \u202e"

    def setUp(self):
        from mobile_native_operation_authority import open_native_operation_authority
        self.now = 100.0
        self.owner = open_native_operation_authority(enabled=True, clock=lambda: self.now)
        self.review = self.owner.propose(scope=self.scope, operation_id=self.operation, prompt=self.prompt)
        self.assertIsNotNone(self.review)

    def _invoke(self, terminal, *, use_review=None):
        from mobile_operator_review_cli import review_operation
        return review_operation(self.owner, self.review if use_review is None else use_review, _terminal=terminal)

    def test_tty_explicit_approval_shows_full_exact_text_and_scope(self):
        terminal = _RecordingConsole("APPROVE")
        grant = self._invoke(terminal)
        self.assertIsNotNone(grant)
        self.assertTrue(grant.coordinator_authorizer(self.scope)(self.operation, self.prompt))
        self.assertFalse(grant.coordinator_authorizer(self.scope)(self.operation, self.prompt + "改"))
        self.assertEqual(terminal.reads, 1)
        for value in (self.operation, *self.scope.values()):
            self.assertTrue(any(value in ln for ln in terminal.lines))
        message = next(ln for ln in terminal.lines if ln.startswith('"确认'))
        self.assertEqual(json.loads(message), self.prompt)
        self.assertNotIn("\u202e", message)

    def test_noninteractive_default_consumes_without_rendering_or_reading(self):
        terminal = _RecordingConsole("APPROVE", tty=False)
        self.assertIsNone(self._invoke(terminal))
        self.assertEqual((terminal.lines, terminal.reads), ([], 0))
        self.assertIsNone(self._invoke(_RecordingConsole("APPROVE")))

    def test_blank_interrupt_eof_and_almost_approval_deny(self):
        for choice in ("", "approve", " APPROVE ", True, KeyboardInterrupt(), EOFError()):
            with self.subTest(choice=repr(choice)):
                self.setUp()
                self.assertIsNone(self._invoke(_RecordingConsole(choice)))
                self.assertIsNone(self._invoke(_RecordingConsole("APPROVE")))

    def test_owner_chooses_after_expiration_can_never_grant(self):
        def late():
            self.now = self.review.expires + 0.1
            return "APPROVE"
        self.assertIsNone(self._invoke(_RecordingConsole(late)))

    def test_substitute_review_cannot_consume_or_approve_original(self):
        from dataclasses import replace
        substituted = replace(self.review, prompt="不同的字节")
        shell = _RecordingConsole("APPROVE")
        self.assertIsNone(self._invoke(shell, use_review=substituted))
        self.assertEqual((shell.lines, shell.reads), ([], 0))
        self.assertIsNotNone(self._invoke(_RecordingConsole("APPROVE")))
