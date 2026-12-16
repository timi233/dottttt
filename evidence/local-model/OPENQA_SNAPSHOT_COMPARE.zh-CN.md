# 冻结题集：两份离线答复的引文与弃答对照

这是合成评估工具。重复使用 `openqa_runner` 的 `{"cases": [...]}` 原问题、文件、评分标准和每题 `request_sha256`。答复快照为 `{"comparison_sha256": "...", "cases": [{"id": "...", "request_sha256": "...", "reply": "..."}]}`，其中 `comparison_identity(inputs, rubric)` 固定题集、评分和引文协议。每条引文必须显式含 `file`、`line`、`quote`；不替缺失引文补原文。两个快照仅在同一协议下可比较；这些摘要不认证实际提供方或提示传输。

两个快照按固定分母对照：全部问题的严格通过数、所有预期引用的逐字命中数，以及所有缺失或冲突题的正确弃选数。冲突须明确不择一，并列对所有预期冲突及精确引文。缺失输出、未收集、错误摘要和无效 JSON 均不算正确弃答，仍占各自原分母。逐字引用命中只认可预期值与指定文件行的整句，同值错引不计。局部引文命中不代表整体正确或弃答合格。

```sh
python3 -B -m unittest discover -s evidence/local-model -p test_openqa_snapshot_compare.py -v
python3 -B evidence/local-model/openqa_snapshot_compare.py INPUTS RUBRIC LEFT RIGHT
```

退出码 0 只表示可对照并生成报告，不表示模型或产品通过。只运行合成资料，不加载模型、提供方、已有服务或网络。
