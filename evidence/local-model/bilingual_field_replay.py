"""Same local model and answer gate, changing only a generic bilingual hint."""
from __future__ import annotations
import json
from pathlib import Path
import sys

import evidence_id_replay as baseline
import qwen3_4b_grounding_gate as gate

HINT = (" A field may use a different language from the question; compare meanings after translation."
        " Match all qualifiers such as current versus previous, or left versus right."
        " If no field matches every qualifier, or two fields equally match, return NONE.")

def unseen():
    docs = (
        ("gallery.tsv", "项目\t实际值\n西侧检票卡\tFERN-824\n东侧检票卡\tLAKE-616\n登记志愿者人数\t12\n"),
        ("hall.txt", "Balcony standing capacity: 18\nFloor standing capacity: 29\nOpening status: DELAYED\n"),
        ("dispatch.md", "# 交接记录\n现用箱号：CREST-363\n上一班箱号：FERN-824\n门厅备用座位：18\n"),
    )
    oracle = {
        "WEST": ("FERN-824", "gallery.tsv", "What is the west-side ticket check card?"),
        "VOLUNTEERS": ("12", "gallery.tsv", "How many volunteers are registered?"),
        "BALCONY": ("18", "hall.txt", "楼座站席容量是多少？"),
        "OPENING": ("DELAYED", "hall.txt", "开场状态是什么？"),
        "CRATE": ("CREST-363", "dispatch.md", "What is the current crate identifier?"),
        "SPARE": ("18", "dispatch.md", "How many spare seats are in the entrance hall?"),
        "CARD": ("UNKNOWN", "NONE", "检票卡编号是什么？未指定是东侧还是西侧。"),
        "POSTCODE": ("UNKNOWN", "NONE", "场馆的邮政编码是多少？"),
    }
    return ("D_unseen", docs, oracle, None)

def main(assets, out):
    gate.HERE = Path(assets).resolve(strict=True)
    gate.MODEL_SHA = "9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9"
    gate.MODEL_BYTES = 1545296256
    gate.assets_present()
    gate.configure_loopback()
    out = Path(out).resolve(strict=True)
    for name, docs, oracle, _ in (baseline.fresh_case(), unseen()):
        spans = baseline.enumerate_spans(docs)
        questions = {label: item[2] for label, item in oracle.items()}
        unchanged = baseline.make_request(spans, questions)
        data = json.loads(unchanged)
        data["messages"][0]["content"] += HINT
        hint = json.dumps(data, ensure_ascii=False).encode()
        for tag, request in (("baseline", unchanged), ("hint", hint)):
            case = f"{name}-{tag}"
            target = out / (case + ".json")
            if target.exists():
                raise FileExistsError(target)
            result = gate.run(case, request, out)
            try:
                statements = baseline.materialize(result["message"].get("content"), spans, questions)
            except ValueError:
                statements = None
            result["statements"] = statements
            score = result["score"] = gate.assess(statements, oracle, {n for n, _ in docs},
                    result["finish_reason"], bool(result["message"].get("reasoning_content")))
            gate.atomic_write_once(target, (json.dumps(result, ensure_ascii=False) + "\n").encode())
            print(case, score["fact_joint_correct"], score["absent_refusal_correct"], score["eligible"], flush=True)

if __name__ == "__main__":
    main(*sys.argv[1:])
