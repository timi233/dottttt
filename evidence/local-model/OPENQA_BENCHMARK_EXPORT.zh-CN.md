# 附件问答基准：可在本地先验材料、再验答复

这是一份小型的公开合成对照：两组中英文交接记录、每组 3 份 TXT，共 6 个问题。能回答、无法从材料确认、同级原件冲突各 2 题。无真实附件或账户信息。样本和标准答案已公开，不是未来盲测数据。

```sh
cd evidence/local-model
python3 -BS openqa_benchmark_export.py public    > inputs.jsonl
python3 -BS openqa_benchmark_export.py prepared  > requests.jsonl
python3 -BS openqa_benchmark_export.py rubric    > rubric.jsonl
python3 -BS openqa_benchmark_export.py review    > gold-review.jsonl
python3 -BS openqa_benchmark_export.py coverage
python3 -BS openqa_benchmark_export.py coverage --per-source 160 --total 400
python3 -BS openqa_benchmark_export.py control
python3 -BS test_openqa_benchmark_export.py
```

- `public` 是原始文件与问题；`prepared` 是现有离线输入构包的真实输出，包括请求摘要和逐行材料，两者不含正确状态或答案表。不是桌面产品已经发送过的请求。
- `rubric` 是现有确定性评分器的行级判据；`review` 是核对档案，记录原件槽位、文件名、行号、SHA-256、原 UTF-8 半开字节区间及逐字引文，不透露给生成方。以稳定的 `id` 连结。需要复用现有评分器时，将 JSONL 的行原样置于 `{"cases":[...]}`，并用相同的预冻结请求摘要登记未经修订的答复；同一题必须给出完整证词。明确缺失需要完整原件，冲突须列全证词，不可代选。失败、无回复、格式无效或材料不完整不算正确缺失。
- `coverage` 分开列金标准必要引用和实际窗口可见引用（同一句若支撑两个不同声明，按两个要求计）。默认预算下 18/18 条必要引用均在输入，六题原件全量可用；紧预算只保留 4/18 条，0/6 题可构包，分母保持。紧预算下 `prepared` 拒绝整份导出，不丢题、不用小片段宣布缺失。
- `control` 用固定人工回包通过现有严格评分器。6/6 是校准正对照，不是 AI 答题率或对标 Dot 的结果。实际模型回包数为 0。真实产品的当前支持、开放回答质量和上线标准需要另外验证。

整个流程不安装外部依赖、不调用模型或服务。未来若另行授权在 Kaggle 等环境复跑，带去的只能是选定的合成数据、必要代码和明确的用量范围；此回没有提交数据、登录或消耗任何额度。任何真正盲测都应另外按原件组隔离，提前冻结输入、答卷契约、评审证据和参数。
