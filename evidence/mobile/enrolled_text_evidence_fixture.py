"""Frozen synthetic desktop data and read-only witnesses for enrolled SEND.

Does not mount a route, issue credentials, write a new mobile turn or run a
model. Historical rows are intentionally seeded via public native store
interfaces; those seeded old rows are never counted as routed messages.
"""
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3

from assistant_store import AssistantStore
from server import Workbench


SELECTED_TITLE = "SYNTH_SELECTED_NATIVE_TITLE_d6a3"
OTHER_TITLE = "SYNTH_OTHER_NATIVE_TITLE_596d"
PRIOR_USER = "SYNTH_PRIOR_TRACKED_USER_5d4a"
PRIOR_ASSISTANT = "SYNTH_PRIOR_TRACKED_ASSISTANT_ee62"
OTHER_USER = "SYNTH_OTHER_THREAD_USER_ec0b"
GLOBAL_MEMORY = "SYNTH_UNRELATED_GLOBAL_MEMORY_ffff"
DESKTOP_TASK = "核对附件中的「样例编号」 · SYNTH_OTHER_DESKTOP_TASK_6ce4"
CURRENT_TEXT = "手机本轮 · café / 济南 · SYNTH_CURRENT_d26d"
PRIOR_DESKTOP_OPERATION = "2d4a4801-e8e1-48c9-b723-dd543a60655e"
CURRENT_MOBILE_OPERATION = "cdad65b5-dbdf-4e59-adcf-16674a5805ee"

_TABLES = ("assistant_threads", "assistant_messages", "assistant_turn_operations",
           "assistant_mobile_turn_origins", "assistant_memory", "workbench_tasks")
_EXCLUDED = (SELECTED_TITLE, OTHER_TITLE, PRIOR_USER, PRIOR_ASSISTANT, OTHER_USER, GLOBAL_MEMORY,
             DESKTOP_TASK, "SYNTH_OTHER_DESKTOP_TASK_6ce4")


@dataclass(frozen=True)
class Witness:
    source: Path
    selected: str
    other: str
    old_task: str
    original: dict


def snapshot(source):
    """Observe independent committed rows only; no transaction in product locks."""
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=1)) as read:
        read.row_factory = sqlite3.Row
        return {table: tuple(dict(row) for row in read.execute(f"SELECT * FROM {table} ORDER BY 1"))
                for table in _TABLES}


@contextmanager
def seeded_desktop(source):
    if type(source) is not type(Path()) or not source.is_absolute() or source.exists():
        raise ValueError("unused absolute isolated app database required")
    os.close(os.open(source, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with ExitStack() as stack:
        assistant = stack.enter_context(closing(AssistantStore(source)))
        work = stack.enter_context(closing(Workbench(source)))  # No configured model.
        selected = assistant.new_thread(SELECTED_TITLE)["id"]
        other = assistant.new_thread(OTHER_TITLE)["id"]
        accepted = assistant.begin_turn(selected, PRIOR_DESKTOP_OPERATION, PRIOR_USER)
        assert accepted["created"] is True
        reserved = assistant.claim_turn(selected, PRIOR_DESKTOP_OPERATION)
        assert reserved["attempt_id"] is not None
        # Deliberately a historical fixture, never scope evidence for a mobile turn.
        assistant.complete_turn(selected, PRIOR_DESKTOP_OPERATION, reserved["attempt_id"], PRIOR_ASSISTANT)
        assistant.append(other, "user", OTHER_USER)
        assistant.save_memory(GLOBAL_MEMORY)
        task = work.new({"expected": 1, "instruction": DESKTOP_TASK})["batch_id"]
        before = snapshot(source)
        assert len(before["assistant_messages"]) == 3 and len(before["assistant_turn_operations"]) == 1
        assert not before["assistant_mobile_turn_origins"] and len(before["workbench_tasks"]) == 1
        yield assistant, work, Witness(source, selected, other, task, before)


def unchanged(witness):
    return snapshot(witness.source) == witness.original


def verify_exact_admission(witness):
    """Positive only after real mounted SEND: one committed user/operation in original thread."""
    after = snapshot(witness.source)
    history = after["assistant_messages"]
    messages = [row for row in history if row["role"] == "user" and row["text"] == CURRENT_TEXT]
    turns = [row for row in after["assistant_turn_operations"] if row["id"] == CURRENT_MOBILE_OPERATION]
    assert len(messages) == len(turns) == 1, "missing or duplicate durable mobile work"
    msg, turn = messages[0], turns[0]
    assert msg["thread_id"] == turn["thread_id"] == witness.selected, "not the exact original conversation"
    assert turn["user_message_id"] == msg["id"], "operation did not bind its only exact user row"
    assert after["assistant_threads"] == witness.original["assistant_threads"]
    assert after["assistant_memory"] == witness.original["assistant_memory"]
    assert tuple(row for row in history if row["thread_id"] == witness.other) == tuple(
        row for row in witness.original["assistant_messages"] if row["thread_id"] == witness.other)
    assert all(row in history for row in witness.original["assistant_messages"]), "old messages changed"
    assert all(row in after["workbench_tasks"] for row in witness.original["workbench_tasks"]), "old task changed"
    return turn


def verify_current_only_execution_input(payload):
    """For observed real worker/provider bytes, not a forged response or Python object."""
    assert type(payload) is dict and type(payload.get("messages")) is list
    messages = payload["messages"]
    assert messages and messages[-1] == {"role": "user", "content": CURRENT_TEXT}
    assert all(type(row) is dict and row.get("role") == "system" for row in messages[:-1])
    assert len(messages) <= 2 and all(set(row) == {"role", "content"} for row in messages)
    assert all(mark not in str(payload) for mark in _EXCLUDED), "private historical data reached execution input"
