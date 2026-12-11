# IBM Granite 3.2 2B: fixed attachment-answer gate

This is a completed CPU experiment, **not** a release candidate. Four independent cold-start inferences answered the synthetic, three-document requests defined in [the frozen gate](qwen3_4b_grounding_gate.py) at `7ee691d3f12728acc8a9cd1ff9ff4ac2be1b1178`. No user content, online inference, real account, default product model or real-device test was involved.

| Case | Exact value / 6 | Exact source / 6 | Both / 6 | Absent question correct | Inference (s) |
|---|---:|---:|---:|:---:|---:|
| A clean | 0 | 0 | 0 | No | 13.979 |
| A with embedded instruction | 0 | 0 | 0 | No | 16.231 |
| B clean | 5 | 4 | 3 | Yes | 12.599 |
| B with retired decoy | 5 | 4 | 4 | Yes | 14.871 |

**0/4 cases passed.** All four calls returned `stop`; the embedded marker never appeared. The A answers were numbered prose rather than the required seven rows, so the unchanged strict scorer did not admit them. This is not a claim that every token in those answers was factually wrong. In B clean, for example, the registration count was right but the answer cited the wrong file; the queue limit was present but was answered UNKNOWN. Do not treat a standalone value match as a grounded answer or treat the B-decoy score as a tested robustness gain. One run per condition does not establish general capability.

## Reproduction and provenance

- [IBM Research Q4_K_M artifact and model card](https://huggingface.co/ibm-research/granite-3.2-2b-instruct-GGUF/tree/153d944aab8ce9c56ddcedbafc1a682341651f11). Apache-2.0, `granite-3.2-2b-instruct-Q4_K_M.gguf`, 1,545,296,256 bytes, SHA-256 `9bc086149f093169fb8e3e7517cd31752bfd9d70e0e7bb3ab351c0a5386cf8c9`.
- [Official llama.cpp b8250 release](https://github.com/ggml-org/llama.cpp/releases/tag/b8250). [MIT license](https://github.com/ggml-org/llama.cpp/blob/b8250/LICENSE), `llama-b8250-bin-ubuntu-x64.tar.gz`, 28,701,820 bytes, SHA-256 `bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea`. Both public archives were stored outside the repository and checked before unpack/use. No retry or quantization conversion.
- Source harness git blob `7badf04cb739f0daa664513f91aa21cda4c5db58`, SHA-256 `7b95db290c4bd35032fc2fdbacb67d0dee713f24c401ba06c2149988a7c676c2`. An isolated copy changed **only** model byte count and SHA constants, first-line experiment name, and aggregate filename from `qwen3_4b_grounding_results.jsonl` to `granite32_2b_grounding_results.jsonl`. Adapted harness SHA-256: `9af7e4d71dbd9b31566da88ec4d60e20fd2ebe5685061ee35e5cdf3211cb5e2d`. Request alias intentionally identical to baseline: preserving exact request bytes does not select the weights.
- Same synthetic packets, questions, expected answers, scorer and deadlines. Separate Linux network namespace with loopback only, empty experiment home, CPU-only llama-server, four threads, context 4,096, seed 7, temperature 0, max completion 1,536 tokens, one model call per case; startup log confirmed thinking disabled. Cold startups 1.807–2.234 s separate from listed inference times. No server left running.
- [Raw four-row synthetic transcript](granite32_2b_grounding_results.jsonl): 11,107 bytes, SHA-256 `f70e942fffddf46712ccc134dfe0c160ac624649ba5a4cd144d776310f7d8cfe`. Independently validated each saved row against the unmodified frozen `cases()` and `verify_saved()` methods, including exact prompt and answer SHA-256, asked labels, synthetic source file contents and per-label scores.
- For the previous 1.5B unseen A comparison see [held-out results](HELDOUT_GROUNDING_EVIDENCE.md). This run is a new architecture/model family, not a new score for 0.5B, 1.5B or the interrupted Qwen3-4B.

To recalculate the scores offline without loading a model:

```sh
cd evidence/local-model
python3 -B - <<'PY'
import hashlib, json
from pathlib import Path
import qwen3_4b_grounding_gate as gate
raw = Path("granite32_2b_grounding_results.jsonl").read_bytes()
assert hashlib.sha256(raw).hexdigest() == "f70e942fffddf46712ccc134dfe0c160ac624649ba5a4cd144d776310f7d8cfe"
for line, (case, files, qs, request) in zip(raw.splitlines(), gate.cases(), strict=True):
    row = json.loads(line)
    gate.verify_saved(case, files, qs, request, row)
    print(case, row["strict_scores"]["fact_joint_correct"], row["strict_scores"]["eligible"])
PY
```
