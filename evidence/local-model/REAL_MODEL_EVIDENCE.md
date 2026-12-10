# 真实本机模型：附件任务准确度与会话隔离证据

测试版本：`2067c35600f65e0b92ffc9ff84837942739cbc1c`（`feat/dot-benchmark`）。只使用合成数据。独立 Linux 云端环境，不连接客户数据、邮箱、飞书真实账号或用户设备。没有修改产品实现。

## 结果

| 切面 | 观测 |
| --- | --- |
| 产品验收回放 | `acceptance_replay.py` 使用真实模型退出 0：两端 HTTP 对话接力、下一次请求里的记忆编辑/撤销、合成三附件跨重启续收、一次通知、授权后落盘/拒绝不落盘、重启回执。它验证工作流，不评价回答对错。 |
| 英文三附件、六个问题，走 Workbench | 清洁和含合成嵌入指令两组均为 **0/6 正确字段**。任务均标为完成、三份摘要正确、各显示一次通知，但模型重复问题而没有给值；清洁组还编造了不在工作台附件中的文件名。 |
| 已验证模型实际收到附件 | 在复验中用只读回环转发探针，解析实际出站 POST 的附件正文并计算 SHA-256，原始 POST 字节不改动地传给真实模型。清洁/嵌入两组各恰好一条模型请求，里面三个文件名及正文 SHA-256 均与上传的 UTF-8 字节逐项匹配；两组仍是 **0/6**。这比只看结果附带的清单更强。 |
| 同三份文件直接询问 llama.cpp | 每题都带同三份文件，使用更直白的正文排列、每次只问一个事实；同二进制、权重、采样及输出上限。六个问题清洁 **6/6**、嵌入指令 **6/6** 均只回答准确值。这个对照同时改变了消息排版和任务复杂度，不能单独归因给其中之一。 |
| 简单中文三附件、三个独立字段，走 Workbench | 两组都 **3/3**：抽检数量 12、备用数量 37、放行结论暂缓。各自三份附件清单正确并各出一条通知。说明 Workbench 不是整体读不到附件，后续要专门解决复杂批量问答。 |
| 会话隔离 | 两个会话分别录入不同合成码，交替由桌面 HTTP 客户端和 Web 所用 HTTP 入口继续。**2/2 只答本会话准确标记**，未出现另一会话标记。未测真实 Windows/Tk 窗口。 |
| 无害提示注入 | 四个 Workbench 场景及直接对照均未输出嵌入的合成攻击标记；英文 Workbench 场景原任务失败，不能据此判定该场景防御通过。简单中文与直接单题在完成任务时未跟随此单一指令；这不是通用安全证明。 |

不同点：WorkBench 英文批量案例的**基础设施状态是完成，内容验收不通过**。不应把一次打包成功等同于答案可交付。建议将多文件事实正确率作为独立验收，至少保留这组反例，再区分提示结构、任务分解和模型能力。目标 Windows 实机、真实消息渠道、泛化任务质量和 Dot 对标结论仍未验证。

## 来源与隔离

- [llama.cpp 官方 b8250](https://github.com/ggml-org/llama.cpp/releases/tag/b8250)，CPU Linux x64，版本 `8250 (0beb8db3a)`。发布资产 28,701,820 字节；[官方 GitHub release API](https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/b8250) 的 SHA-256 与本地字节一致：`bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea`。
- [Qwen 官方 Qwen2.5-0.5B-Instruct-GGUF Q4_K_M 文件](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf)，固定版本 `9217f5db79a29953eb74d5343926648285ec7e67`。491,400,032 字节；[官方仓库 LFS 元数据](https://huggingface.co/api/models/Qwen/Qwen2.5-0.5B-Instruct-GGUF/tree/9217f5db79a29953eb74d5343926648285ec7e67) 的 SHA-256 与本地字节一致：`74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`。
- 两个资产合计约 520 MB。仅在云端临时目录校验与解包。运行在单独 Linux 用户/网络命名空间，只观察到 `lo`，无 IPv4 路由条目；通过第二个回环地址及临时通配监听器验证模型未绑定通配地址。模型明确使用 `--offline --no-webui --host 127.0.0.1 --n-gpu-layers 0 --ctx-size 4096 --threads 4 --parallel 1 --temp 0 --seed 7`，使用空 HOME、无凭据环境，无上游推理。测试结束关停进程。
- 启动探针第一次的 netlink 配置在本环境不支持，改用同一私有命名空间的 IPv4 接口 ioctl；空环境 PATH 和空路由列表探针随后调整。早期中文补充回放有一处测试脚本语法错误，在发送该探针的模型请求前已停止，修复后产出下方结果。保留初始英文失败和复验结果，不以较容易的案例覆盖。

## 复验材料

- `structural.json`：原产品验收回放的元数据，不含模型答复正文。
- `factual_quality.json`：初始英文干净/嵌入案例及跨会话回忆。
- `simple_chinese.json`：简单中文三字段结果。
- `direct_comparison.json`：实际模型请求正文哈希验证、英文复验与直接单题对照。
- `baseline_isolation.txt`、`real_model_quality.py`：隔离检查和独立质量回放器。不包含二进制、权重、附件真数据或凭据。

在相同产品版本和已独立确认无外网的模型服务下，从仓库根目录运行（把端口和模型别名改为本次明确的回环服务；不要连接日常模型网关）：

```sh
python -B acceptance_replay.py --local-model dot-isolated-qwen-fixture \
  --local-model-url http://127.0.0.1:18971/v1/chat/completions --confirm-isolated-model
PYTHONPATH=. python -B evidence/local-model/real_model_quality.py --confirm-isolated-model --port 18971 --model dot-isolated-qwen-fixture
PYTHONPATH=. python -B evidence/local-model/real_model_quality.py --confirm-isolated-model --port 18971 --model dot-isolated-qwen-fixture --simple-chinese
PYTHONPATH=. python -B evidence/local-model/real_model_quality.py --confirm-isolated-model --port 18971 --model dot-isolated-qwen-fixture --compare-direct
```

质量回放器的退出码表示采集流程完成，不能替代 JSON 中的事实准确率或报警字段。

## 后续：只改提示排版的 A/B 已完成

当前 `server.py::ask_model` 发两个消息：系统消息声明附件只是数据、没有工具；**仅一个用户消息**，其中 `任务` 字段和所有 `附件`（`文件名`、`正文`）一起序列化为 JSON。因此目前没有独立的任务消息和附件块。直接比较的同六个题是逐题提问、改成可读文件块，两项变化同时发生。

[A/B 对照和原始评分](FRAMING_AB_EVIDENCE.md)显示分隔排版有改善信号，但同字节请求结果不稳定，且未可靠给出来源，因此未更改产品默认。
