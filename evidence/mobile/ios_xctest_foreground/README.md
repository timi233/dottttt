# 一次性的 iOS Simulator XCTest 前台自检（源代码候选）

这个探针只回答「已预装的模拟器能否让 XCTest 进入一条用例，并操作自己刚构建的前台应用」。
不启 Safari、WebView、浏览器或 HTTP，测试代码不建立连接也不注册证书。不收集截图、设备标识、
Apple 账号、应用资料或日志原文，不调模型、不改配对权限，也不连接任何真实设备。
本候选附带一个独立的一次性工作流，但评审标题不会触发；没有命令行入口，也不安排执行。

[此前的 XCUITest 归档](https://github.com/timi233/dottttt/actions/runs/50121185847/job/154543471409)
只证明测试包可构建、iOS 26.4.1 的 iPhone 17 模拟器可启动；未见所选 Safari 用例进入。
[此前系统 URL 归档](https://github.com/timi233/dottttt/actions/runs/50157208273/job/154670202354)
仅有首个 HTTP 请求，不替代 XCTest 可见界面。这两轮都不重跑。新的样例不复制旧浏览器源代码：
只从旧构建复用校验过的两份项目结构与 scheme 元数据，选定新本机 fixture 的单一用例。
[Apple 的 XCTest 文档](https://developer.apple.com/documentation/xctest)和
[Simulator 范围说明](https://developer.apple.com/documentation/xcode/running-your-app-on-simulated-or-physical-devices)
亦区分前台测试、模拟设备和实体设备。

## 正确的观测顺序

1. 只选择标准新 GitHub 托管 macOS 26 ARM64 来宾、已安装 Xcode 26.4.1（17E202）、Simulator SDK
   26.4 和唯一原生 iOS 26.4.1/iPhone 17 runtime。不能改用别的 runtime、下载组件、连接已存在
   模拟器或访问 Apple 账号。[官方托管镜像清单](https://github.com/actions/runner-images/blob/main/images/macos/macos-26-arm64-Readme.md)
   不代替运行时实查。
2. 用 `simctl` 建立一个新的、起前清单从未出现的 UUID，并只持有该次创建返回值。先验证同一个
   明确模拟器目标的 `build-for-testing`，再 boot 和 bootstatus，最后只执行新用例的
   `test-without-building`。没有回退、重试或包更新；不把编译成功或 bootstatus 算作用例通过。
3. 真实 XCTest 文本必须确认同一个选定用例开始、其 Swift 入口执行、自己的 sample app 在前台，
   并实际读到可点击位置上的准确合成文本。仍须得到 XCTest 成功退出和同用例通过记录。
   异常顺序、重复、其他测试或跨 suite 拼接不能算成功。
4. 独立验证具体的创建 UUID 成功 shutdown、delete，并在设备清单读回其不存在、已有设备还存在；
   失败仅返回固定阶段和状态。没有 UUID 就不猜测清理目标。宿主网络能力不用于本测试，
   不配置主机网络或系统钥匙串。

## 将来若另审启用

只能由 [独立的一次性工作流](../../../.github/workflows/ios-xctest-foreground-once.yml) 的
`ios_xctest_foreground_once` 任务调用 `evidence.mobile.ios_xctest_foreground_probe.run(commit, parent)`。
它仅允许 `0fc73af9a9567bb29d853db1cca1ea4360e83f28` 的唯一直接后继、
该仓库 `feat/dot-benchmark` 的一次正常前推、首个 attempt、无额外文件且准确标题
`Probe one disposable iOS XCTest foreground fixture`。如审批同意，由维护人将中性评审提交
改成该标题后只推这一提交；分支前进就停止，不回拨。归档任务保留原样，不重跑。
仅一个只读钉版本 checkout，不装 Python 或 Xcode，七份文件摘要另核，不上传日志、截图或工件。

[对应官方镜像标签](https://github.com/actions/runner-images/blob/macos-26-arm64/20261207.0551/images/macos/macos-26-arm64-Readme.md)
是已装工具的出处；同一已观察镜像在上述归档提供 Xcode 26.4.1 与 iOS 26.4.1。
`macos-26` 标签会滚动更新，所以不以旧镜像版本硬限制；新来宾仍须是标准公开仓库 ARM64 macOS 26，
并记录实际 `ImageVersion`。通过 Apple 的 [xcrun 查找机制](https://developer.apple.com/library/archive/technotes/tn2339/_index.html)
只读确认实际 Xcode、Swift/Swiftc 返回的确切路径和可执行文件留在固定 Xcode 中，再核 Xcode
17E202、Simulator SDK 26.4、预装 iOS 26.4.1，缺一步均停；不会换版本或下载。GitHub checkout
是唯一准备网络操作，测试不访问网络、Safari、TLS 或账号。守卫、编译、runner、前台标记或清理任一
失败，只记录固定阶段，不自动重试。

本轮仅可从 Linux 封网执行 `python -B -m unittest evidence.mobile.test_ios_xctest_foreground_probe`，
验证真实本地项目 staging、固定命令/超时、选定用例和删除证据的合成边界。Linux 未编译 Swift
sample，也未运行 XCTAutomation。即使将来 `verified_runner_fixture` 为 true，也**只**说明
这个 Simulator 的该最小前台测试通过；没有 Safari、局域网、TLS、配对、原会话或手机交付证据。
