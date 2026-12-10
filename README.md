# 本地个人助理 · Dot 对标开发分支

独立单机程序，不依赖 OpenClaw。桌面端和 Web 共用同一数据库。这个分支用于补足成品验收，不是成品公告。

- 新增：连续对话、可新增、编辑和删除的显式记忆、可撤回且在服务后台运行的定时提醒、带下一步及可选提醒的持久跟进事项、草稿审批与已批准 Markdown 下载，以及显式批准后写入应用数据目录的 Markdown。
- 保留：多次收件、去重、重启续收、结果与来源。老入口仍可用。
- 尚未达到：真实消息账号的完整联调、可审计的外部动作、按变化主动跟进、真实目标机器与真实模型的完整验收。判断标准见 [DOT_BENCHMARK.md](DOT_BENCHMARK.md)。

Windows 安装包的构建与卸载方式见 [Windows 安装验证](INSTALL_WINDOWS.md)；目前是对标分支，不发布为成品。

## 开发运行

需要 Python 3.11 或以上；桌面端依赖 Python 自带的 Tkinter。在 Windows 可双击 `start-windows.cmd`。也可手动启动：

```powershell
python server.py --db assistant.sqlite --port 8765
python assistant_desktop.py --port 8765
```

第二条在另一个终端执行。浏览器访问 `http://127.0.0.1:8765/assistant`，旧的附件工作台为 `http://127.0.0.1:8765/`。关闭界面不影响运行中的服务；服务退出后不发送提醒，重启会补登记已经到期的提醒。桌面和 Web 的「跟进」共用记录，事项标为完成后不会再提醒，已触发的相关通知会归档，不影响其他提醒。

默认离线模式不会生成模型回答。可用 `--model "your-installed-model"` 与 `--model-url http://127.0.0.1:11434/v1/chat/completions` 接入已运行的本机兼容模型。程序不下载模型，不发往云端，不向模型开放终端、外部写入或自动记忆能力。当前支持明确保存的记忆和人工审批，未提供外部连接器。

```bash
python -m unittest discover -v
python benchmark_smoke.py
python demo.py
```

Web 服务只监听本机回环。此为单人本机开发版本，不对局域网或公网开放。公开仓库仅存合成样例，不得提交本机数据库、账号凭证、聊天或真实文件。

在对话里说「十分钟后提醒我核对进度」，也可直接预览本机提醒；核对具体内容与时间再确认。Web 和桌面共用待确认、审批与回执。[用法与时区说明](ASSISTANT_PROPOSALS.md)。

- 工作台完成任务后，可点「下载结果与来源（Markdown）」取走保存的结果、原始附件名、字节数和 SHA-256。下载不会重跑模型或修改任务。
- 对话回复中断后，可在原会话点「继续这条回复」，不用重打。见 [恢复说明](TURN_RESUME.md)。
