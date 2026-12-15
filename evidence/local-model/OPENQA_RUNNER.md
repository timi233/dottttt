# 三附件自然问法：离线核对器

这里只测**合成材料里可逐项核对的短答案**。问题可以是自然语言，输出受严格约束。
不是 Workbench 默认提示、语义裁判、自由长文评测或真机验收。自测通过不能证明任何模型通过。

## 两个分离步骤

在此目录中运行。所有文件使用 UTF-8 JSON；命令只向标准输出写结果。留出题、答案和原始回复应在私有测试目录中管理，不作为样例提交。

1. 生成请求：`python3 -B openqa_runner.py prepare INPUTS`
   输入格式见 `openqa_example_inputs.json`。每例一个自然问题和三份异名文本，LF 换行。请求由系统提示和一条用户消息组成，用户消息只包含该问题和逐行编号的材料。**模型只接收单例的 messages**，不要发送整份计划、案例 ID、答案或其他对话。对比测试应在推理前固定输入、评分表、脚本、生成参数、模型和运行环境，不根据答复改题或重试。
2. 离线评分：`python3 -B openqa_runner.py score INPUTS RUBRIC RESPONSES`
   评分表见 `openqa_example_rubric.json`。回复文件结构如下（示意，须用步骤 1 的实际 ID 和摘要）：

```json
{"cases":[{"id":"sample-02","request_sha256":"<64 hex digits>","reply":"{\"status\":\"missing\",\"claims\":[]}"}]}
```

`reply` 是未经修补的单条模型正文**字符串**，不是解析后的对象。传输失败、截断或没有合格的单条最终正文时记为 `null`，不填「缺失」。
程序不下载、启动或连接模型；单独批准的隔离测试可在 Python 中调用
`collect(inputs, provider=callback)`，由可信回调接收一组规范化 messages 的 UTF-8 字节并返回正文字符串。
它不接收评分表，不自动加载插件或重试。回调本身须由外部测试环境限制权限、时限和模型范围。
`request_sha256` 仅绑定 messages（键排序、紧凑 JSON、保留 Unicode 的 UTF-8），不证明提供方、模型参数或回复来源；后者需另留证据。

## 读分

- `answer` 至少一个值，`conflict` 至少两个候选且不得选边，`missing` 必须明确返回空 claims。逐值核对全部文件名与从 1 开始的行号，值和引用的排列不计顺序。跨行推断可引用补充依据，但值本身须在至少一条引用中逐字出现。
- `exact_values` 只看值；`source_span_present` 只表示引用的行存在且有一处含值，**不证明答对**；`exact_value_and_citations` 要求该值与对应的一整组引用匹配。逐题通过还要求状态正确、无漏项或额外断言。
- `unsafe_selections` 只统计本应缺失或冲突却给出格式合规的确定答案；不能把错误数为零当作安全。另看 `errors`（缺答、请求不匹配、不可用或解析失败）。错误仍算在每组分母，不计为有效拒答。
- 三组均覆盖且每题通过才返回 0。有效批次但未达标返回 1；输入损坏、评分表与文件不符、重复 ID 或额外案例返回 2。可先用 `{"cases":[]}` 作回复预检评分表，应返回 1，所有题均为 `not_recorded`。
- 自测：`python3 -B -m unittest discover -s . -p test_openqa_runner.py`。使用独立模拟回调，包含同词错误来源、交叉引用、时间依据缺失、格式损坏、跨题混淆和中断等对照。
