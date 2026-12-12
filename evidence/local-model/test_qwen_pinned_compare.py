"""No downloads, sockets or inference. Only synthetic checkpoint evidence."""
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import struct
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

from assistant_api import SYSTEM
import qwen_pinned_compare as compare


def synthetic_attachment(case, _req):
    _, fixtures = compare.frozen()
    packet = fixtures[case][0]
    content = "\n".join(f"{key}: {value} | {source}" for key, _, value, source, _ in packet["questions"])
    return {"request_sha256": compare.WORKBENCH_PINS[case], "finish_reason": "stop",
            "startup_thinking_disabled": True, "message": {"role": "assistant", "content": content}}


def build_memory(attempt, good=True):
    contract, _ = compare.frozen()
    evidence, home = attempt / "evidence", attempt / "home"
    evidence.mkdir()
    home.mkdir()
    plan = {
        "revision": contract["memory_revision"], "tree": contract["memory_tree"],
        "model_sha256": compare.MODEL_SHA, "runner_archive_sha256": compare.RUNTIME_SHA,
        "model_bytes": compare.MODEL_BYTES, "model_alias": "dot-offline-granite-memory-fixture",
        "isolation": {"distinct_namespace": True, "external_routes": 0, "interfaces": ["lo"]},
        "questions": contract["questions"], "states": contract["states"], "max_planned_model_calls": 8,
        "runtime_parameters": {"threads": 4, "GPU_layers": 0, "context": 4096,
                               "temperature": 0, "seed": 7, "thinking": False},
    }
    compare.save(evidence / "fixed-plan.json", plan)
    phases = []
    for n, phase in enumerate(compare.PHASES):
        row = {"phase": phase, "app_pid": n + 10, "model_pid": n + 20, "same_db": True,
               "app_port_closed": True, "model_port_closed": True, "unclaimed_model_calls": 0}
        phases.append(row)
        compare.save(evidence / (phase + "-checkpoint.json"), row)
        for process in ("app", "model"):
            compare.save(evidence / f"{phase}-{process}-exit.json", {"exit_code": 0, "forced_kill": False})
    rows = []
    for key in compare.FIXTURE_KEYS:
        state, lang = key.rsplit("-", 1)
        notes, gold = contract["states"][state]
        question = contract["questions"][lang]
        user = json.dumps({"user_saved_reference_notes": list(reversed(notes)), "user_message": question},
                          ensure_ascii=False) if notes else question
        request = json.dumps({"model": plan["model_alias"],
                              "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                              "stream": False, "max_tokens": 1536}, ensure_ascii=False)
        answer = "\n".join(f"{label}: {gold[label]}" for label in compare.LABELS) if good else "synthetic wrong"
        response = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": answer}}]})
        row = {"stage": state, "language": lang, "question": question, "expected": gold,
               "expected_memory": notes,
               "visible_memory": [{"text": text} for text in notes], "app_errors": [],
               "app_turn": {"state": "complete"}, "app_reply": answer, "reply": answer,
               "model_calls_for_turn": 1, "eligible": good,
               "wire_records": [{"request_json_exact": request, "response_json_exact": response, "status": 200,
                                 "request_sha256": compare.qwen.digest(request.encode()),
                                 "response_sha256": compare.qwen.digest(response.encode())}]}
        rows.append(row)
        compare.save(evidence / (key + ".json"), row)
    compare.save(evidence / "memory-gate-summary.json",
                 {"revision": plan["revision"], "tree": plan["tree"], "recorded_answers": 8,
                  "strict_passes": (8 if good else 0), "all_planned": True, "checkpoints": phases})
    compare.qwen.atomic_write_once(evidence / "memory-gate-results.jsonl",
                                   b"".join(compare.canonical(row) for row in rows))
    with closing(sqlite3.connect(home / "memory-fixture.sqlite")) as db, db:
        db.executescript("CREATE TABLE assistant_memory(text TEXT); "
                         "CREATE TABLE assistant_turn_operations(state TEXT);")
        db.execute("INSERT INTO assistant_memory VALUES (?)", contract["states"]["deleted_after_restart"][0])
        db.executemany("INSERT INTO assistant_turn_operations VALUES (?)", [("complete",)] * 8)


class FrozenComparisonTests(TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory(prefix="qwen-compare-fixture-"))).resolve()
        self.out = directory / "run"
        self.enterContext(patch("socket.socket", side_effect=AssertionError("synthetic test may not open sockets")))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("synthetic test may not launch models")))

    def run_fixture(self, restart=False, attachment=synthetic_attachment,
                    memory=lambda path, _lock: build_memory(path)):
        return compare.compare(self.out, "synthetic", restart, attachment, memory)

    def test_frozen_fixture_and_all_ten_synthetic_cases_then_read_only_replay(self):
        result = self.run_fixture()
        self.assertEqual(result["memory"]["strict_answers"], 8)
        self.assertEqual(result["memory"]["data_path"], 8)
        self.assertEqual(sum(r["facts_joint"] for r in result["workbench"].values()), 10)
        self.assertTrue(all(r["ambiguous_correct"] and r["absent_correct"] for r in result["workbench"].values()))
        self.assertFalse(result["candidate_met_fixture_threshold"])
        with patch.object(compare, "real_memory_runner", side_effect=AssertionError("real runner forbidden")):
            again = self.run_fixture(True, attachment=self.no_call, memory=self.no_call)
        self.assertEqual(again, result)

    def no_call(self, *_args):
        self.fail("completed evidence must not be executed again")

    def test_lost_workbench_case_resumes_only_missing_and_keeps_original_bytes(self):
        requested = []

        def stop_second(case, req):
            requested.append(case)
            if len(requested) == 2:
                raise InterruptedError("synthetic executor disconnect")
            return synthetic_attachment(case, req)

        with self.assertRaises(InterruptedError):
            self.run_fixture(attachment=stop_second, memory=self.no_call)
        self.assertEqual(requested, ["observatory", "market"])
        path = self.out / "workbench-A-observatory.json"
        original = path.read_bytes()
        followup = []
        result = self.run_fixture(True, attachment=lambda k, r: followup.append(k) or synthetic_attachment(k, r))
        self.assertEqual(followup, ["market"])
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(result["candidate_met_fixture_threshold"])

    def test_memory_turns_in_unsealed_lifetime_never_count_even_with_all_eight(self):
        def lose_completion(attempt, _lock):
            build_memory(attempt)
            raise InterruptedError("synthetic post-turn interruption")

        with self.assertRaises(InterruptedError):
            self.run_fixture(memory=lose_completion)
        earlier = self.out / "memory-001"
        data = earlier / "evidence" / "saved-zh.json"
        raw = data.read_bytes()
        self.assertFalse((earlier / "sealed.json").exists())
        later = []

        def fresh(attempt, _lock):
            self.assertEqual(list(attempt.iterdir()), [attempt / "started.json"])
            later.append(attempt.name)
            build_memory(attempt, good=False)

        outcome = self.run_fixture(True, attachment=self.no_call, memory=fresh)
        self.assertEqual(later, ["memory-002"])
        self.assertEqual(outcome["memory"]["strict_answers"], 0)
        self.assertEqual(data.read_bytes(), raw)
        self.assertFalse((earlier / "sealed.json").exists())

    def test_interrupted_empty_memory_reservation_is_not_reused(self):
        def lose_start(attempt, _lock):
            (attempt / "started.json").unlink()
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            self.run_fixture(memory=lose_start)
        result = self.run_fixture(True, attachment=self.no_call)
        self.assertEqual(result["memory"]["data_path"], 8)
        self.assertTrue((self.out / "memory-002" / "sealed.json").is_file())

    def test_corrupt_completed_memory_or_missing_attachment_blocks_before_any_new_execution(self):
        self.run_fixture()
        path = self.out / "memory-001" / "evidence" / "saved-zh.json"
        original = path.read_bytes()
        row = json.loads(original)
        row["wire_records"][0]["request_json_exact"] += " "
        path.write_bytes(compare.canonical(row))
        with self.assertRaisesRegex(ValueError, "memory aggregate differs"):
            self.run_fixture(True, attachment=self.no_call, memory=self.no_call)
        path.write_bytes(original)
        (self.out / "workbench-A-market.json").unlink()
        with self.assertRaisesRegex(ValueError, "lacks original evidence"):
            self.run_fixture(True, attachment=self.no_call, memory=self.no_call)

    def test_different_plan_cannot_relabel_synthetic_as_real(self):
        self.run_fixture()
        with self.assertRaisesRegex(ValueError, "resume plan differs"):
            compare.compare(self.out, "real", True, self.no_call, self.no_call)

class NamespacePreflightTests(TestCase):
    def setUp(self):
        self.device_listing = "header one\nheader two\n lo: 0\n"
        self.ipv4_listing = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
        self.ipv6_listing = "synthetic unreachable route lo\n"
        self.flags = 0
        self.sock = MagicMock(spec=socket.socket)
        self.sock.__enter__.return_value = self.sock
        self.sock.getsockname.return_value = ("127.0.0.1", 32174)
        self.enterContext(patch.dict(os.environ, {"DOT_TEST_PARENT_NETNS": "net:[12]"}))
        self.readlink = self.enterContext(patch("qwen_pinned_compare.os.readlink", return_value="net:[24]"))
        self.enterContext(patch.object(Path, "read_text", autospec=True, side_effect=self.read_probe))
        self.open_socket = self.enterContext(patch("qwen_pinned_compare.socket.socket", return_value=self.sock))
        self.prep = self.enterContext(patch.object(compare.qwen, "configure_loopback", side_effect=self.raise_lo))
        self.enterContext(patch("qwen_pinned_compare.fcntl.ioctl", side_effect=self.read_flags))

    def read_probe(self, path):
        return {"/proc/net/dev": self.device_listing, "/proc/net/route": self.ipv4_listing,
                "/proc/net/ipv6_route": self.ipv6_listing}[str(path)]

    def raise_lo(self):
        self.flags = 1

    def read_flags(self, conn, command, payload):
        self.assertIs(conn, self.sock)
        self.assertEqual(command, 0x8913)
        self.assertEqual(payload[:16].rstrip(b"\x00"), b"lo")
        return struct.pack("16sH14s", b"lo", self.flags, b"")

    def test_distinct_namespace_is_required_even_for_explicit_preparation(self):
        self.readlink.return_value = "net:[12]"
        with self.assertRaisesRegex(ValueError, "distinct"):
            compare.verify_loopback(prepare=True)
        self.prep.assert_not_called()
        self.open_socket.assert_not_called()

    def test_other_peer_or_route_fails_before_any_os_mutation(self):
        original = self.device_listing
        self.device_listing += " eth0: 0\n"
        with self.assertRaisesRegex(ValueError, "only loopback"):
            compare.verify_loopback(prepare=True)
        self.device_listing = original
        self.ipv6_listing = "synthetic route eth0\n"
        with self.assertRaisesRegex(ValueError, "no external routes"):
            compare.verify_loopback(prepare=True)
        self.ipv6_listing = "synthetic unreachable route lo\n"
        self.ipv4_listing = "lo 00000000 00000000 0001\n"
        with self.assertRaisesRegex(ValueError, "no external routes"):
            compare.verify_loopback(prepare=True)
        self.prep.assert_not_called()
        self.open_socket.assert_not_called()

    def test_down_is_not_ready_but_explicit_safe_preparation_allows_exact_bind(self):
        self.ipv4_listing = ""  # Managed kernels may return no header while lo is down.
        with self.assertRaisesRegex(ValueError, "lo is down"):
            compare.verify_loopback()
        self.prep.assert_not_called()
        self.sock.bind.assert_not_called()
        compare.verify_loopback(prepare=True)
        self.prep.assert_called_once_with()
        self.sock.bind.assert_called_once_with(("127.0.0.1", 0))

    def test_no_privilege_or_public_fallback_on_prepare_or_bind_denial(self):
        self.prep.side_effect = PermissionError("fixture unavailable")
        with self.assertRaisesRegex(ValueError, "cannot enable lo"):
            compare.verify_loopback(prepare=True)
        self.open_socket.assert_not_called()
        self.flags = 1
        self.sock.bind.side_effect = PermissionError("fixture refused")
        with self.assertRaisesRegex(ValueError, "cannot bind exact local endpoint"):
            compare.verify_loopback()
        self.sock.bind.assert_called_once_with(("127.0.0.1", 0))
