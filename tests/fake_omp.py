#!/usr/bin/env python3
"""Stand-in for `omp --mode rpc` implementing the documented frames we rely on.

FAKE_OMP_MODE: ok | error | hang | reject | startup-error
FAKE_OMP_TEXT: assistant text to return
FAKE_OMP_ARGV: file to write argv into (JSON)
"""
import json
import os
import sys
import time

mode = os.environ.get("FAKE_OMP_MODE", "ok")
text = os.environ.get("FAKE_OMP_TEXT", "一切正常\nVERDICT: ok")
if os.environ.get("FAKE_OMP_ARGV"):
    with open(os.environ["FAKE_OMP_ARGV"], "w") as fh:
        json.dump(sys.argv[1:], fh)


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


if mode == "startup-error":
    out({"type": "notice", "level": "error", "message": "Could not restore model x/y"})
    sys.exit(1)
out({"type": "notice", "level": "info", "message": "starting"})
out({"type": "ready", "protocolVersions": [1]})
for line in sys.stdin:
    cmd = json.loads(line)
    if cmd["type"] == "prompt":
        if mode == "reject":
            out({"id": cmd["id"], "type": "response", "command": "prompt", "success": False,
                 "error": "model not found"})
            continue
        out({"id": cmd["id"], "type": "response", "command": "prompt", "success": True})
        out({"type": "agent_start"})
        out({"type": "message_update", "delta": "..."})
        if mode == "hang":
            time.sleep(30)
        out({"type": "agent_end", "yielded": True})
        if mode == "error":
            out({"type": "prompt_result", "id": cmd["id"], "agentInvoked": True, "status": "error",
                 "error": {"message": "429 quota", "retryable": True}, "sessionSettled": True})
        else:
            out({"type": "prompt_result", "id": cmd["id"], "agentInvoked": True,
                 "status": "completed", "sessionSettled": True})
    elif cmd["type"] == "get_last_assistant_text":
        out({"id": cmd["id"], "type": "response", "command": "get_last_assistant_text",
             "success": True, "data": {"text": text}})
    elif cmd["type"] == "abort":
        out({"id": cmd["id"], "type": "response", "command": "abort", "success": True})
