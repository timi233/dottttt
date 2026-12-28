"""Read two long completed tasks in the actual Workbench. Synthetic SQLite/WebKit only."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from desktop import LocalAPI
from evidence.browser.measure_offline_first_turn_webkit import private_display
from evidence.mobile.run_webkit_relay_draft import Browser
from test_server import live
from test_word_check_reuse import wait_complete


class ResultSwitch(TestCase):
    def test_new_result_starts_at_top_but_unchanged_poll_keeps_position(self):
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            cert = folder / "leaf.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-subj", "/CN=Disposable local fixture", "-keyout", str(folder / "leaf.key"),
                            "-out", str(cert)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15)
            model = stack.enter_context(patch("server.ask_model", side_effect=AssertionError("no inference")))
            port = stack.enter_context(live(folder / "ordinary.sqlite"))
            api = LocalAPI(port)
            results = []
            for label in ("春季", "秋季"):
                task = api.create("整理" + label + "资料", 1)["batch_id"]
                original = folder / f"{label}.txt"
                original.write_text("\n".join(f"{label}第{i}行" for i in range(45)), encoding="utf-8")
                api.upload(task, original)
                row = wait_complete(api, task)
                self.assertEqual((row["state"], row["result"]["mode"]), ("complete", "offline"))
                results.append((task, row["result"]["text"]))
            (first, one), (second, two) = results
            browser = Browser(stack, cert)
            browser.navigate(f"http://127.0.0.1:{port}/#task={first}")
            body = "document.querySelector('#result')"
            browser.expect(f"{body}.textContent==={json.dumps(one)}&&{body}.scrollHeight>{body}.clientHeight", "first complete result not scrollable")
            browser.act(f"{body}.focus();{body}.scrollTop={body}.scrollHeight")
            browser.expect(f"{body}.scrollTop>100", "did not scroll first result")
            # A normal passive poll must preserve the reading position in A.
            browser.spin(2.8)
            browser.expect(f"{body}.scrollTop>100&&{body}.textContent==={json.dumps(one)}", "same task poll lost reading position")
            button = f"document.querySelector('#list li[data-task-id=\"{second}\"] button')"
            browser.act(button + ".click()")
            browser.expect(f"{body}.textContent==={json.dumps(two)}&&{body}.scrollHeight>{body}.clientHeight", "second task does not show exact complete result")
            browser.expect(f"{body}.scrollTop===0", "new task started halfway through the previous result")
            self.assertEqual(len(api.tasks()), 2)
            model.assert_not_called()


if __name__ == "__main__":
    private_display()
    main(verbosity=2)
