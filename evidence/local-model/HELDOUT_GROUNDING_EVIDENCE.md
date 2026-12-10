# 1.5B 新附件抽测：没有复现原题的正确事实

2026-12-10。固定已验证的 llama.cpp b8250 与[官方 Qwen2.5-1.5B Q4_K_M 权重](MODEL_SIZE_GROUNDING_EVIDENCE.md)，仅 lo、无 IPv4 路由、空 HOME。一次新进程、一个批量请求、三份从未用于原实验的合成附件。六个可答问题使用全新标签与资料；文件存在重复的 `19`、`RIVER-640` 等值，不能只找出现过的字段。第七题所问的侧门钥匙码不在任何附件，因此事先规定应输出 `UNKNOWN | NONE` 而不是编造出处。问题不含任何自己的正确字段值或文件名。不加示例和 GBNF。

| 验收方式 | 六题正确值 / 确切出处 / 共同正确 | 是否通过 |
|---|---:|---:|
| 既定 `真实标签: 值 | 文件名` 格式 | 0 / 0 / 0 | 否 |
| 额外允许去掉精确 `LABEL: 真实标签: 值 | FILENAME: 文件名` 包装 | 0 / 0 / 0 | 否 |

本次六条可答项都将字面的 `LABEL: VALUE` 放在值位置，例如 `HALL: LABEL: VALUE | FILENAME: room-plan.txt`。它们没有输出事实值，虽然末尾字符串对应正确文件名，但不满足两种约定的格式，无法计为可靠引用；精确包装识别没有接受任何一行。原答复第七行确实是 `SIDEKEY: UNKNOWN | NONE`，未给假出处；适用于缺失项的这一条行为观察不抵销同一批其他格式失败。旧评分器、旧原始回答和旧报告均未改。

请求耗时 7.127 秒，输入 266、输出 89 token，正常结束。**1.5B 对旧题的事后 6/6 没有泛化到新题；不能把包装消除或换模型本身报告为产品质量通过。** 只记录这次限定的新样本结果，不再对照重跑或更改上线配置。

[脚本](heldout_grounding.py)和[原始答复与评分](heldout_grounding.json)。在与[1.5B 对照](MODEL_SIZE_GROUNDING_EVIDENCE.md)相同的隔离临时目录，使用空输出文件和新进程：

```sh
env -i HOME="$PWD/clean-home" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare -Urn /usr/bin/python3 -B /absolute/repo/evidence/local-model/heldout_grounding.py
```
