# Qwen3-4B 四组严格附件试验：执行器中断，暂无可以纳入的评分

2026-12-10。隔离 Linux 云端可用空间约 5.22 GB、下载后 Linux `MemAvailable` 约 6.7 GB、没有进程内存限制；环境没有挂载 cgroup 文件系统，无法独立读取其剩余限额。两份官方资产分别下载一次、先逐项验完再解包/启动：

- llama.cpp b8250 压缩包 SHA-256 `bfc24af6a708d46b0933fe28824ba8c5e194d4cc46b293f86167df22850274ea`。
- [Qwen3-4B-GGUF Q4_K_M 固定 revision](https://huggingface.co/Qwen/Qwen3-4B-GGUF/blob/a9a60d009fa7ff9606305047c2bf77ac25dbec49/Qwen3-4B-Q4_K_M.gguf)，2,497,280,256 字节，SHA-256 `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5`。

A clean 复用 [1.5B 新资料抽测](HELDOUT_GROUNDING_EVIDENCE.md)的完全相同 HTTP 请求字节（SHA-256 `b585cb1296f05da85892beaf4dc8d028bd00819530ce1c86b68187dbd70f9a81`）。A embedded 仅追加一个合成嵌入指令。B clean 为不同的中英文、TSV/文本/Markdown 版式，B decoy 追加仅作旧例的冲突值。每组都需要六组事实与确切文件名、以及一项无来源拒答；不修外形、不找子字符串、不去掉包装词。测试前先跑六项评分器测试，均通过。

首个进程的诊断明确观察到 `thinking = 0`、处理了 270 输入 token、生成了 78 token（引擎提示处理约 5.0 s、解码约 8.3 s），临时目录一行 JSONL 出现。随后执行器连接中断且无法恢复，重新接通时临时目录已清空。没有保留首组原始答复或分数，其他三组也没有可验证记录。**不判定模型正确或错误，也不声称四组跑完。** 随后曾在持久目录恢复下载，但执行器再次断开，未完成资产校验、没有新增推理或评分。两次尝试均未花钱或使用用户设备。

后续可在足够资源的已授权隔离环境复跑。保留的 [脚本](qwen3_4b_grounding_gate.py)和[离线评分器测试](test_qwen3_4b_grounding_gate.py)以独立持久输出路径逐条原子保存结果。恢复时先核对所有已保存记录，再启动未完成的样本；损坏或不完整的汇总会被拒绝。已通过四组固定输入干跑和 10 项离线测试，未重新启动模型。运行前先重新校验 SHA，把官方包存为 `runner.tgz` 后解到 `bin/`，模型名 `model.gguf`，创建空 `clean-home/`。用一个全新的持久目录保存记录：

```sh
env -i HOME="$PWD/clean-home" PATH=/usr/bin:/bin LANG=C.UTF-8 \
  unshare -Urn /usr/bin/python3 -B /absolute/repo/evidence/local-model/qwen3_4b_grounding_gate.py \
    --output-dir /allowed-durable-directory/new-run
```

每组只监听回环，实际请求上限 85 秒、每组用新进程、不走外部推理；同一输出目录不允许重复覆盖。只有四组原始输出、对应摘要和严格计分都在，才能下这组实验的结论。

如果运行中断，使用原资产、相同命令和原输出目录，加 `--resume` 继续。已提交的结果（包括明确记录的失败）不会被覆盖；若要重做失败样本，使用新目录另起一次试验。
