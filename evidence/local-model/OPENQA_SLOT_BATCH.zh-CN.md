# 同名三附件：准备试题，离线复核已保存的回答

只用于授权的合成短 TXT。三个文件按上传顺序编号；同名不合并。工具不会调用模型、联网或写入业务库，也不知道回答来自模型、人工还是测试夹具。

1. 私下准备 `inputs.json`，格式为 `{"cases":[{"id":"…","question":"…","files":[{"name":"交接.txt","text":"…"}, …]}]}`。各题必须不同，每题恰好三个完整 LF 原件。引文按原始行号计数，空行也占一行。
2. 运行 `python -BS openqa_slot_batch.py prepare inputs.json > private-requests.json`。生成阶段不读取评分表。每项含 `id`、`request_sha256` 及 `request`；若之后取得实际推理授权，只向模型传对应的 `request`，不要传题号、摘要或评分表。输出含原件，请留在私有目录。
3. 在收集回答**之前**，独立核对并记录使用的代码提交，以及输入、评分表文件的 SHA-256。评分表格式为 `{"cases":[{"id":"…","request_sha256":"…","expected":{"status":"answer","claims":[{"value":"原文值","citations":[{"slot":2,"line":1}]}]}}]}`，须包含明确答案、缺失、冲突三类。`missing` 的 claims 为空，`conflict` 须列出全部冲突值及原文依据。不要从收到了回答的目录重新计算“预先”记录的摘要。
4. 将未编辑的答复另存为 `{"cases":[{"id":"…","request_sha256":"…","reply":"原始答复字符串"}]}`。摘要须取自当时记录的请求，不是从参考答案事后填充。未收到答复可省略当题，或把 reply 设为 null；均不按正确弃答计分。

```sh
python -BS openqa_slot_batch.py audit inputs.json rubric.json replies.json \
  --inputs-sha256 "$RECORDED_INPUTS_SHA256" --rubric-sha256 "$RECORDED_RUBRIC_SHA256"
```

结果只输出分组通过数、分母、异常总数和整批文件摘要。退出码 0 表示这批保存的答复全部严格匹配，不是模型身份、实际推理或产品发布证明；1 表示有未通过；2 表示材料或预记录不符，没有评分。保留原来的 v1 分数，不合并两种题集。
