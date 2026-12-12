import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from botd.runner import OmpRpcRunner, RunRequest, _assistant_text

FAKE = str(Path(__file__).with_name("fake_omp.py"))


def runner(mode="ok", text=None, argv_file=None):
    env = {**os.environ, "FAKE_OMP_MODE": mode}
    if text is not None:
        env["FAKE_OMP_TEXT"] = text
    if argv_file:
        env["FAKE_OMP_ARGV"] = argv_file
    r = OmpRpcRunner(omp=sys.executable, env=env)
    # run the fake through the interpreter: omp path -> python, first arg -> script
    real_command = r.command
    r.command = lambda req: [sys.executable, FAKE] + real_command(req)[1:]
    return r


class RpcRunnerTest(unittest.TestCase):
    def test_round_trip_and_flags(self):
        argv = tempfile.mktemp()
        result = runner(text="服务都在线\nVERDICT: ok", argv_file=argv).run(
            RunRequest(model="example/review-model", prompt="hi", timeout=20))
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.text, "服务都在线\nVERDICT: ok")
        args = json.loads(Path(argv).read_text())
        self.assertEqual(args[:4], ["--mode", "rpc", "--no-session", "--no-ui"])
        self.assertIn("--no-tools", args)
        self.assertEqual(args[args.index("--model") + 1], "example/review-model")

    def test_tools_flag(self):
        argv = tempfile.mktemp()
        runner(argv_file=argv).run(RunRequest(model="m/x", prompt="hi", tools=["read", "grep"], timeout=20))
        args = json.loads(Path(argv).read_text())
        self.assertEqual(args[args.index("--tools") + 1], "read,grep")
        self.assertNotIn("--no-tools", args)

    def test_turn_error(self):
        result = runner("error").run(RunRequest(model="m/x", prompt="hi", timeout=20))
        self.assertFalse(result.ok)
        self.assertIn("429 quota", result.error)

    def test_rejected_prompt(self):
        result = runner("reject").run(RunRequest(model="m/x", prompt="hi", timeout=20))
        self.assertFalse(result.ok)
        self.assertIn("model not found", result.error)

    def test_startup_error(self):
        result = runner("startup-error").run(RunRequest(model="m/x", prompt="hi", timeout=20))
        self.assertFalse(result.ok)
        self.assertIn("Could not restore model", result.error)

    def test_timeout(self):
        result = runner("hang").run(RunRequest(model="m/x", prompt="hi", timeout=1.5))
        self.assertFalse(result.ok)
        self.assertIn("超时", result.error)
        self.assertLess(result.duration, 10)

    def test_missing_binary(self):
        result = OmpRpcRunner(omp="definitely-not-omp-xyz").run(RunRequest(model="m/x", prompt="hi"))
        self.assertFalse(result.ok)
        self.assertIn("找不到 omp", result.error)

    def test_text_shapes(self):
        self.assertEqual(_assistant_text("a"), "a")
        self.assertEqual(_assistant_text({"text": "b"}), "b")
        self.assertEqual(_assistant_text(None), "")


if __name__ == "__main__":
    unittest.main()
