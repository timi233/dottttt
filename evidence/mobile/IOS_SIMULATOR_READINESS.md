# iOS 模拟器：先区分启动、界面、TLS 和原会话

核对分支基线 `3c2c22f33776b36cbae9b32124384ba5f5c9b2c1`。以下两次归档证据属于**不同**的一次性任务，不拼接成一次通关。本轮未创建模拟器、下载运行时、重跑旧任务或访问任何实体设备。

| 分层 | 已验证或已观察 | 不得推断 |
| --- | --- | --- |
| 模拟器启动 | [XCUITest 归档](https://github.com/timi233/dottttt/actions/runs/50121185847/job/154543471409)（`f4990ba`）：托管 ARM64 macOS、Xcode 26.4.1 的已安装 iOS 26.4.1/iPhone 17。测试包构建 40.242 秒；`bootstatus -b` 147.712 秒并返回成功。 | 成功启动未证明 XCTest runner 或 Safari 可用。 |
| 可见 Safari / 地址栏 | 同一 XCUITest 的 HTTP 前检用尽 120 秒子进程等待后被结束，完整阶段 130.738 秒（另含启动及回收）。没有可识别的 XCTest controller 或 Swift 可见界面标记，主机 HTTP 记录为空，产品资源数为 0。 | 未证明 Safari 可见、填写了地址栏、打开了产品页面；没有足够证据说 Safari 不兼容。 |
| 本机 HTTP / TLS | [系统 URL 归档](https://github.com/timi233/dottttt/actions/runs/50157208273/job/154670202354)（`883d2b8`）才是 120.413 秒：`simctl openurl` 返回 0，主机只观察到首个 HTML 请求（`initial_only`），没有 CSS 请求；`shutdown=false`、`deleted=true`，结果未通过。该任务只做 HTTP；前一次 XCUITest 的 TLS 阶段未进入。 | 指令返回与主机请求均不等于 Safari 可见，也不等于模拟器已收到或渲染 HTML；没有 iOS Safari 的本机 TLS 或产品拒绝页证据。 |
| 原会话续聊 | 上述两个 Simulator 测试均未发消息，没有模拟器下的配对、同一原会话收发或恢复。仓库的隔离 Chromium 回放和托管 Windows 同一会话重启是各自独立的证据。 | 不替代 iOS Safari 上的同一会话证明，更不替代真实设备、真实模型和权限撤回验收。 |

## 不增加模拟器执行的一处诊断改进

原 HTTP 观察把收到 CSS 请求当作结束信号，早于服务端的异步写入回执。现在同时保留
`receipt`（严格顺序的两次请求）和 `host_write_completed.html/css`（各自的服务端
`write`、`drain` 正常返回）。收到请求但任一写入未得到回执时，结果为
`response_write_unconfirmed`；宿主还必须正常完成原有的 dispatch、shutdown 和 delete。
这是服务端缓冲/流控证据，不是浏览器收包、CSS 生效或页面可见。[Python Streams 文档](https://docs.python.org/3.11/library/asyncio-stream.html#asyncio.StreamWriter.drain)
本机隔离回归只对合成环回请求测试，包含 CSS 写入在收到请求后被阻塞的反例，不绑定额外网络接口。
原工作流未变，归档源仍可在它们当时的提交核对，不应重跑。

## 最近一次前台自检与后续 Safari 的通过条件

[独立前台 XCTest 归档（`5d8a91b`）](https://github.com/timi233/dottttt/actions/runs/50699783019/job/156445743652)
在模拟器上确实构建、启动并进入了选定的原生测试；达到 120 秒时限时仍没有前台、可见控件或该用例
通过的标记。关机、删除、清单读回均成功。没有证据区分应用未启动与启动后未被观察到，也没有
进入 Safari、配对或原会话。它和上方的两次归档不是同一次运行。

Safari 探针将「日志中观察到的界面步骤」和「选定用例本身通过」分开：即使 xcodebuild 退出码为 0，
也必须在同一次执行里看到同一用例的开始和通过记录。截断、跳过、失败、别的用例通过和重复执行
都不能通关；原有界面顺序及主机请求校验仍然必需。离线合成日志只复核这条判据，不补齐任何设备证据。

## 当前可行动范围

当前云端是 Linux x86_64，无 Xcode/Simctl，不能在这里启动 iOS Simulator。GitHub 的
[标准 ARM64 macOS runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
可用，官方[镜像清单](https://github.com/actions/runner-images/blob/main/images/macos/macos-26-arm64-Readme.md)
列出同版本 Xcode 与已安装 iOS 26.4.1；镜像清单不是某个未来运行的实时核验，也没有证明
该镜像此刻能让 XCUITest runner 接管界面。独立 [Apple Simulator 框架说明](https://developer.apple.com/documentation/xcode/running-your-app-on-simulated-or-physical-devices)
也不把模拟器等同于真机。若没有已核验的预装环境和空白来宾，停在证据缺口，不下载或改用真实设备。

独立宿主的首次执行已如上停止在前台未确认。只有在另审并授权新的独立、无模型、可丢弃运行后，才用最小宿主
证明确实能进入选定用例，观察它自己的前台界面，既不开 Safari 也不访问网络；若仍停在
XCTest 启动就报告阻塞。其后在各自明确的范围内采集**真实可见的** Safari 地址栏和本机 HTTP，
在同一可丢弃 Simulator 单独验证本机 TLS 与产品拒绝页；这一条仍不授予配对。只有另获授权的
合成续聊链才可以核对同一个已有会话、收发和断线恢复，且不替代真机或模型质量。不安排任何新运行。
