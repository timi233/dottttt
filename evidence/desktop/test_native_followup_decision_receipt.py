"""Real first-party Tk, restart and lost receipt for a local-only follow-up."""
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from assistant_desktop import AssistantAPI, BASE, thread_path
from desktop import ClientError
from evidence.desktop import test_ordinary_memory_native as native

MODULE = "evidence.desktop.test_native_followup_decision_receipt"
TITLE = "同名会话"
PROMPT = "记个跟进：合成本机核对；下一步整理样本"


def lifetime(folder, phase, live=False, before=False):
    case = native.OrdinaryMemoryNative()
    proof_path = folder / "synthetic.json"
    proof = {} if phase == "arrange" else json.loads(proof_path.read_text(encoding="utf-8"))
    request = AssistantAPI.request
    posts, after_loss_reads = [], []
    dropped = False
    step = 0
    mutate_read = None

    def wrapped(api, path, data=None):
        nonlocal dropped
        if data is not None:
            posts.append((path, data))
        if phase == "arrange" and data and data.get("decision") == "approve":
            if before:
                dropped = True
                raise ClientError("合成请求未发出")
            result = request(api, path, data)
            case.assertEqual(result["proposal"]["state"], "approved")
            proof["receipt"] = result["proposal"]["receipt"]
            dropped = True
            raise ClientError("合成已落库但未收到回执")
        result = request(api, path, data)
        if dropped and data is None and path == thread_path(proof["owner"]) + "/proposals":
            after_loss_reads.append(path)
            if mutate_read == "offline":
                raise ClientError("合成读取中断")
            if mutate_read == "wrong":
                return {"proposals": [{**row, "message_id": "0" * 32} for row in result["proposals"]]}
        return result

    def items(app, key):
        return request(app.api, thread_path(key) + "/proposals")["proposals"]

    def verify_records(app):
        original, = items(app, proof["owner"])
        decoy, = items(app, proof["decoy"])
        follow, = request(app.api, BASE)["followups"]
        case.assertEqual((original["id"],original["message_id"],original["state"],original["receipt"]),
                         (proof["proposal"],proof["message"],"approved",proof["receipt"]))
        case.assertEqual((follow["id"], follow["state"],follow["reminder_id"]),
                         (original["receipt"]["target_id"],"open",None))
        case.assertEqual((decoy["state"],decoy["receipt"]), ("pending", None))
        case.assertEqual(original["payload"], decoy["payload"])

    def arrange(app):
        nonlocal step, mutate_read
        from tkinter import simpledialog
        if step in (0,2):
            with patch.object(simpledialog,"askstring",return_value=TITLE):
                app.new_button.invoke()
        elif step in (1,3):
            proof["decoy" if step == 1 else "owner"] = app.chat_id
            app.proposal_timezone.set("+08:00")
            app.compose.insert("1.0", PROMPT)
            app.send_button.invoke()
        elif step == 4:
            src, = items(app,proof["owner"])
            case.assertNotEqual(proof["owner"],proof["decoy"])
            case.assertEqual(src["state"],"pending")
            proof.update(proposal=src["id"],message=src["message_id"])
            mutate_read = "offline"
            app.proposal_approve.invoke()
        elif step == 5:
            if before:
                case.assertTrue(all(items(app, proof[k])[0]["state"] == "pending" for k in ("owner", "decoy")))
                case.assertEqual(request(app.api, BASE)["followups"], [])
            else:
                verify_records(app)
            case.assertTrue(dropped)
            case.assertTrue(app.proposal_approve.instate(["disabled"]), "no second decision on a lost receipt")
            case.assertIn("待核对", app.proposal_text.get())
            case.assertTrue(app.proposal_check.winfo_manager())
            # An unrelated decision read cannot clear the guard.
            mutate_read = "wrong"
            app.proposal_check.invoke()
        elif step == 6:
            case.assertTrue(app.proposal_approve.instate(["disabled"]))
            case.assertIn("待核对", app.proposal_text.get())
            case.assertEqual(len(after_loss_reads), 1)
            # Close before successful reconciliation; next app must only read.
            case.assertEqual([d for _,d in posts if "decision" in d],
                             [{"id":proof["proposal"],"decision":"approve"}])
            if not live:
                proof_path.write_text(json.dumps(proof), encoding="utf-8")
                return True
            mutate_read = None
            app.proposal_check.invoke()
        elif step == 7:
            if before:
                case.assertNotIn("已记录跟进", app.proposal_text.get())
                case.assertNotIn("拒绝", app.proposal_text.get())
                case.assertTrue(app.proposal_approve.instate(["!disabled"]))
                case.assertEqual(request(app.api, BASE)["followups"], [])
                case.assertTrue(all(items(app, proof[k])[0]["state"] == "pending" for k in ("owner", "decoy")))
                case.assertEqual([d for _,d in posts if "decision" in d],
                                 [{"id":proof["proposal"],"decision":"approve"}])
                case.assertEqual(len(after_loss_reads), 2)
                return True
            case.assertIn("已记录跟进", app.proposal_text.get())
            case.assertIn("整理样本", app.proposal_text.get())
            case.assertEqual(len(after_loss_reads), 2)
            case.assertTrue(app.proposal_approve.instate(["disabled"]))
            case.assertEqual(len([d for _, d in posts if "decision" in d]), 1)
            verify_records(app)
            return True
        step += 1
        return False

    def reopened(app):
        nonlocal step
        if step == 0:
            app.activate(proof["owner"])
        elif step == 1:
            verify_records(app)
            case.assertIn("已记录跟进", app.proposal_text.get())
            case.assertIn("整理样本", app.proposal_text.get())
            case.assertTrue(app.proposal_approve.instate(["disabled"]))
            case.assertFalse(app.proposal_check.winfo_manager())
            app.activate(proof["decoy"])
        elif step == 2:
            case.assertTrue(app.proposal_approve.instate(["!disabled"]))
            case.assertNotIn("已记录跟进", app.proposal_text.get())
            case.assertEqual(posts, [])
            return True
        step+=1
        return False

    def driver(app):
        if not app.snapshot or app.active:
            return False
        case.assertFalse(app.snapshot["model_enabled"])
        return arrange(app) if phase == "arrange" else reopened(app)

    with patch.object(AssistantAPI,"request",wrapped):
        case.run_app(folder / "scoped.sqlite",driver)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("DISPLAY"),"private Linux Tk required")
class NativeFollowupDecision(unittest.TestCase):
    def test_live_only_exact_receipt_restores_without_another_post(self):
        with TemporaryDirectory(prefix="dot-followup-live-") as folder:
            subprocess.run([sys.executable, "-B", "-m", MODULE, "--lifetime", folder, "live"],
                           check=True, timeout=30, env={**os.environ, "HOME": folder})

    def test_pre_dispatch_loss_stays_pending_without_any_effect(self):
        with TemporaryDirectory(prefix="dot-followup-unsent-") as folder:
            subprocess.run([sys.executable, "-B", "-m", MODULE, "--lifetime", folder, "before"],
                           check=True, timeout=30, env={**os.environ, "HOME": folder})

    def test_lost_decision_other_source_and_service_restart(self):
        with TemporaryDirectory(prefix="dot-followup-receipt-") as folder:
            for phase in ("arrange","reopen"):
                subprocess.run([sys.executable,"-B","-m",MODULE,"--lifetime",folder,phase],
                               check=True, timeout=30, env={**os.environ,"HOME":folder})


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--lifetime":
        live = sys.argv[3] in ("live", "before")
        lifetime(Path(sys.argv[2]), "arrange" if live else sys.argv[3], live=live, before=sys.argv[3] == "before")
    else:
        unittest.main()
