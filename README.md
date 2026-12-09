# 本地个人助理 · v0.1.0

一个不依赖 OpenClaw 的本地任务工作台。桌面与 Web 共用同一个任务收件箱：先交代要做什么，文件可以分开传；收齐后只入队一次。关闭窗口或重启本地服务后，可以回来查看任务和结果。

## 快速开始

使用 Python 3.11 或更高版本。无需安装第三方 Python 包。必须保持服务运行才能提交或处理新任务；关闭界面不等于关闭服务。

**Windows 桌面快捷启动：** 解压到可写目录，双击 `start-windows.cmd`。需要 Python Launcher 和 Tcl/Tk；不自动安装依赖。它会启动（或复用）本地服务并打开桌面窗口。若要停止服务，关闭独立的服务终端。

```powershell
python server.py --db assistant.sqlite --port 8765
```

- **Web**：在同一台电脑打开 `http://127.0.0.1:8765/`。
- **桌面**：保持上述终端打开，在第二个终端执行 `python desktop.py`。若缺少图形组件，可先运行 `python -m tkinter` 检查本机的 [Tkinter](https://docs.python.org/3/library/tkinter.html)。
- **试一遍**：新建任务，填写“比较三份材料”，文件数填 **3**，分别上传 `examples/` 中三个合成 UTF‑8 文件。前两份显示收集中；第三份到齐后自动处理。若不填数量，上传完点「开始处理」。切换到另一界面应能打开同一个任务。
- **命令行演示**：`python demo.py`，使用临时数据库和三份合成 JSON，不调用模型或外部服务。

## 数据和模型边界

- 默认离线模式会读取原文件并展示可核对的内容及来源，不把该模式当作模型分析。
- 文件和任务记录存于自行选择的本地数据库（示例为 `assistant.sqlite`）。请勿提交数据库、真实文件、聊天记录、内网地址或凭证。
- 服务只监听本机回环地址。当前面向单机单人试用，不能把端口对外开放，也不应当作多租户或生产服务。
- 持久入队可验证每批只有一条记录，不声称异常重启下外部模型一定只调用一次。遇到进程中途退出，按应用显示的状态处理。

## 验收

```bash
python -m unittest discover -v
python demo.py
```

请参阅 [验收场景及范围](ACCEPTANCE.md)。v0.1.0 的交付边界是任务、附件、状态和结果这一条主链，不包含飞书/钉钉真实账号、后台提醒、跨设备登录同步、长期记忆、电脑控制或安装包。

### 可选：使用已启动的本机模型

默认不调用模型。若你已经运行了兼容 `/v1/chat/completions` 的本机服务（参见 [Ollama 的兼容接口](https://docs.ollama.com/api/openai-compatibility)），可以用真实的本机模型名启动，例如：

```powershell
python server.py --db assistant.sqlite --port 8765 --model "your-installed-model" --model-url http://127.0.0.1:11434/v1/chat/completions
```

配置本机模型后，可以选择“纯文本任务”而不用上传文件；也可以让模型分析一批文本附件。不会下载模型，也不会调用云 API。附件支持 UTF‑8 的 TXT、Markdown、CSV、TSV、JSON、LOG；每份最多 256 KiB，每批最多 32 份。模型模式下，任务和附件内容合计以 24,000 字符为上限，超出时明确失败，不悄悄截断。PDF、Word、截图和音频解析暂未支持。
