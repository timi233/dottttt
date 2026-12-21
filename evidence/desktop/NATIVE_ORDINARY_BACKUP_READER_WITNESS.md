# Windows 选定备份读取：独立原生区分夹具与读取器

前一次原生读取作业 `50712153775 / 156484865108` 只有 `unexpected`，既不能
说明读取器已经启动，也不能把问题归给 `ReadFile`、ACL 或 SQLite。Win32/SQLite
常见输入异常本来会进入公开读取接口的拒绝分支，再体现为摘要未通过；原生日志
没有足够信息排除更早的夹具/文件观察阶段。此候选不假设根因、不修改产品，
也不附带聊天投影、恢复、安装或跨进程归属的验收。

本次使用同一真正一次性 KnownFolder/固定 NTFS 拘束及已审过的真实备份生产者。
不启动监听、工作线程或模型。真实生产者完成两条同名合成会话、四条消息的复制、
关闭全部存储句柄并复核原数据，且固定布局核对成功之后，才发送固定
`fixture_ready`。该记录总将 `selected_backup_reader` 保持为 `false`。随后才运行
明确选中副本的读取器和原有 ACL、真实共享冲突、未确认不读、内存 SQLite、计数和
字节不变观察。终态单独标记 `producer_fixture_prepared` 与 `selected_backup_reader`；
只报告受限失败阶段/类别，不输出正文、路径、标识、错误原文、ACL，且不上传产物。

新的一次性工作流仅在公开仓库、Windows 2025 标准 GitHub 托管运行器、首次非强推、
精确父提交 `e1dfa16f16bdee139eed76a8bd33e885a3d9634f`、指定标题、准确五文件
单提交、已固定源码 blob、干净工作树时可运行。只使用镜像已有 x64 Python
3.12/3.13。没有手动 dispatch、重试、旧工作流重跑、依赖下载、模型调用或结果文件。
这份候选的可移植测试使用真实 SQLite 和临时合成数据，不当作 Win32 验收。

## 845db50 观察器绑定故障

原生作业 156505485949 的合成夹具完成，随后返回 reader_native_scope / binding。
在合成 ctypes 组件上，真实 user_sid() 的令牌关闭路径让 CloseHandle 原样接收
wintypes.HANDLE。读取证据观察器此前把它也当作 CreateFileW 返回的整数文件句柄
做集合查找，因不可哈希而产生同样的阶段与类别。修复只让观察器将成功关闭的
整数选中文件句柄纳入统计，原始关闭调用、NTFS、ACL、文件 ID、产品读与拒绝均不变。
纯 Windows 路径回归核对驱动器根和祖先精确拼写；异用户路径、reparse 或替换文件
身份仍拒绝。未在原生重跑，不填写原生通过。

## 纠正观察器后的独立一次性候选

唯一允许的直接父提交为 845db50d30a25493c44aaa8d391a99b921667ae4，
指定标题和准确七文件清单；历史工作流和结果不变，不复跑旧作业。
同提交的提醒端点与浏览器原始 socket 回归只是独立测试夹具，固定源码只供
完整变更核对，原生读取专用作业不运行浏览器、监听、测试账户或第三方。
新结果仍只有 fixture_ready 和独立布尔终态/受限失败类别；
只有真实原生进程返回 selected_backup_reader=true 才能证明新读取器通过。

本地断网合成回归 126/126，含前述原始 socket 的 HTTP/SQLite 夹具。Chromium
wrapper /usr/bin/chromium 存在，实际二进制 /usr/lib/chromium/chromium 缺失；
Playwright UI 测试不能启动，未安装或下载，不能记作 Chromium 或 Edge UI 通过。
