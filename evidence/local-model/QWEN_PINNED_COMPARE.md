# Qwen3-4B：固定两组附件与八次记忆的复验驱动

**只完成复验准备，尚无 Qwen 模型分数。** 当前对照源码树 `38bc2a8e65ccd5cb433af1965538c3e35c02193d`。原 [Qwen3-4B 试验](QWEN3_4B_INTERRUPTED_EVIDENCE.md)的输出在执行器断开后未保住；[Granite 双语试验](THREE_FILE_BILINGUAL_HOLDOUT.md)和[真实记忆试验](MEMORY_REAL_MODEL_EVIDENCE.md)不是这个模型的证据。没有自动获取依赖、下载权重、使用账户、运行推理或选择产品默认。

## 冻结范围

- 附件：只运行双语留出 `observatory`、`market` 的 **A** 请求。逐字复用生产 `server.ask_model` 构造的请求体，核验两个 SHA-256 后才执行。门槛：事实值与文件名联合 10/10，缺失和歧义各 2/2，两组格式都符合，错误肯定回答 0；不事后补分。仅复验模型与既定请求，不代表真机上传或一般长文能力。
- 记忆：复用原双语八问、合成配置、三次独立桌面与模型启动及同一 SQLite 过程。锁定[记忆合同](qwen_memory_contract.json)的八条实际请求 SHA-256，核对原资料保存、编辑并重启、删除并重启。已完成后核对三个冷启动生命周期、进程退出、八条原始响应、最终 DB 与严格三行回答。门槛为数据链路和严格答题各 8/8；新模型保留旧实验模型别名只是为了保持请求字节，不表示运行的是旧模型。
- 模型只有 Qwen 官方 [Q4_K_M 文件](https://huggingface.co/Qwen/Qwen3-4B-GGUF/blob/a9a60d009fa7ff9606305047c2bf77ac25dbec49/Qwen3-4B-Q4_K_M.gguf)（Apache-2.0，2,497,280,256 B；[官方 LFS 指针和摘要](https://huggingface.co/Qwen/Qwen3-4B-GGUF/raw/a9a60d009fa7ff9606305047c2bf77ac25dbec49/Qwen3-4B-Q4_K_M.gguf)）。运行器只允许已校验的 [llama.cpp b8250](https://github.com/ggml-org/llama.cpp/releases/tag/b8250)（MIT，28,701,820 B）。模型文件名 `model.gguf`，运行器归档 `runner.tgz`，原始归档的程序与库必须与 `bin/llama-b8250/` 中相符；仅凭文件名不通过。
- 伴随[合成记忆脚本](qwen_audited_memory_gate.py)来自原八问回放，保持原字节；SHA-256 固定在合同。跟随源码须为 `3930537935f1c72af012d1169cfd0ddb97500a79` 的干净归档（无 .git、运行数据或缓存，269 文件）；驱动核对整个导出的摘要，不从线上获取。同一次跑分不能替换同名脚本、权重或源码。

## 先验证，不加载模型

```sh
# 只从已有此公开版本的可信本地仓库导出，目录必须为空。
git -C /verified/repo archive --format=tar 3930537935f1c72af012d1169cfd0ddb97500a79 \
  | tar -xf - -C /verified/memory-source
PYTHONPATH=. python -B evidence/local-model/qwen_pinned_compare.py --memory-source /verified/memory-source
PYTHONPATH=. python -B -m unittest discover -s evidence/local-model -p test_qwen_pinned_compare.py
```

检查命令不读权重、不连接模型。单测用合成响应、合成 socket 和测试 SQLite，不启用真实网络或启动模型程序；即使合成全部正确，也不能生成真实候选通过。

## 仅在明确获准、资产已取得时执行

使用独立 Linux 执行环境；下面各路径为同一隔离环境中已核准的绝对路径。归档与权重应在进入无外路命名空间前获取、按清单核查；本脚本不负责下载。运行时仅 lo，确认区别于父网络命名空间，无 IPv4/IPv6 外路，CPU 4 线程，ctx 4096，温度 0，seed 7，禁思考，假数据。同一运行需要空白的私有 HOME 和独立的持久输出路径。新命名空间的 lo 通常还未启用；第一条子命令先确认不是父网络、只有 lo 且无外路，再只为该命名空间启用 lo 并验证字面回环端口可绑定。第二条在**同一**命名空间复查，不会自动改网络。受限环境无法创建命名空间、启用 lo 或绑定端口时，此轮验收阻塞；不要去掉隔离、改绑地址或用系统或用户设备的运行模型。

```sh
parent=$(readlink /proc/self/ns/net)
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 PYTHONPATH="$PWD" \
  HOME=/verified/empty-home DOT_TEST_PARENT_NETNS="$parent" \
  unshare -Urn /bin/sh -ec '
    /usr/bin/python3 -B evidence/local-model/qwen_pinned_compare.py --prepare-loopback
    exec /usr/bin/python3 -B evidence/local-model/qwen_pinned_compare.py "$@"
  ' qwen-compare --run --confirm-isolated-qwen-comparison \
    --assets /verified/qwen-assets --out /verified/durable-qwen-evidence \
    --memory-source /verified/memory-source
```

两组附件各自原子保存，`--resume` 先重验，再只补缺失组。八次记忆按原脚本逐条原子保存，但必须是同一个完整、封存的数据库尝试。执行器若在封存前中断，即使已有八条，也不把它们拼到下一次：保留原始诊断，以全新 DB 启动新一代，并要求最后重验。封存后的记录不重跑；损坏或丢失的附件、原件证明或合计不被静默修复。合计带真实/合成模式，合成无法转换为真实复验。所有原始日志和含运行标识的数据应留在受控工作区，不直接发布。即使严格通过，也只说明这两组附件和八次记忆的固定对照通过，不等于生产默认或交付批准。
