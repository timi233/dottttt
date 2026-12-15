# 四平台验收记录 · 2026-12-15

[提交 `655d763`](https://github.com/timi233/dottttt/commit/655d763a3e9d753d4f57dd46e69fd561bcc94430) 的五个托管作业通过。**这不是发布批准。** 下面记录的是该提交、临时主机与合成资料；后续版本、实体电脑和手机不继承结论。

## 日志中能查到什么

五份日志均检出上述完整提交。常规回归每个平台各发现 735 项，表中为**通过 / 跳过**，不把跳过或另跑的专项计入通过数。

| 托管环境 | 常规回归 | 另验的安装与恢复路径 |
|---|---:|---|
| Windows x64 | [668 / 67](https://github.com/timi233/dottttt/actions/runs/49445229152/job/152204536531) | [独立安装作业](https://github.com/timi233/dottttt/actions/runs/49445229152/job/152204536991)：用户级 EXE、原生窗、Edge 接力、退出及重装恢复 |
| macOS 15，Apple silicon | [694 / 41](https://github.com/timi233/dottttt/actions/runs/49445229059/job/152204537169) | Aqua Tk、用户目录源码安装；安装套件 22 项通过，跳过 1 项 Linux 专用的无显示测试 |
| Ubuntu 24.04 x86_64 | [716 / 19](https://github.com/timi233/dottttt/actions/runs/49445229059/job/152204536773) | Xvfb、Tk、用户目录源码安装；安装套件 23 项通过 |
| Arch Linux x86_64 容器 | [710 / 25](https://github.com/timi233/dottttt/actions/runs/49445229059/job/152204537267) | Ubuntu 宿主上的 Arch 用户空间，Xvfb、Tk、源码安装；安装套件 23 项通过，不是裸机 |

- **每个环境四次启动。** 在 [Windows](../../.github/workflows/benchmark-windows.yml) 查 `Installed Windows attachment receipt`，在 [Unix](../../.github/workflows/benchmark-unix.yml) 查 `installed-offline-unix-desktop-client-http`。四个环境各自记录三份来源、一条通知、已读重开后不复现、同次验收导出字节一致、卸载保留数据库且完整性正常。两套输入与导出分别核对，不要求 Windows 与 Unix 导出摘要相同。均为 `model: false`。[Unix 四次启动脚本](installed_local_acceptance.py)调用桌面客户端的本机 HTTP 接口，不是点按验收。
- **不能从作业名推断入口。** Windows 在实装之外，还在一次性 TLS 环境用源码测试手机界面，并以独立驱动加载包内冻结模块测试附件和授权。冻结模块测试不代表普通 EXE 启动了手机服务。[桌面出站联测](../mobile/test_outbound_transport_acceptance.py)使用回环双向 TLS，协调端、初始认证、操作许可及模型有测试替身，不是配对实机。

## 锁定待验对象

- **Windows**：本次 `0.2.0-dev` 的 `Dottttt-Setup-x64.exe` 为 11,990,871 字节，SHA-256 为 `c577b8ae960c767027e3c8d6597d4a05e816f7fcc86771220bd091f1575c42e7`。只在临时主机暂存，未上传。重建时按[构建与暂存](../../INSTALL_WINDOWS.md)独立记录新文件及其摘要，用同一文件完成前后核对，不能照抄本次摘要或视其为签名。
- **Unix**：三个作业的 `source-id` 都是 `6d97c48bddddcc74005e2970091e6f413cf6310c5bd503eb5ec98f4e9c361a16`。这是安装器和运行文件清单的摘要，不是仓库树、导出文件或签名。按[离线安装说明](../../unix/INSTALL_SOURCE.md)用可信同版构建记录比对，不能以待验副本自己生成的摘要为依据。

## 下一步由验收人员执行

下列范围**分别授权**，彼此不继承。仅用合成测试资料；没有对应条件就记为未验，不要求机主自行排错。

| 项目 | 开始前的最小条件 | 必须留下的证据 |
|---|---|---|
| 真模型与附件 | 独立批准一次隔离评测，指定已有可信模型、版本、运行环境和合成题集。无需用户设备或私网。下载模型须另外批准 | 冻结题目和评分标准；核对事实及支持原文、缺失时拒答、冲突时列出双方、跨重启一致性。普通聊天中另验偏好编辑及删除。分列错误肯定和漏答；[模拟回放](ATTACHMENT_OPEN_REPLAY.md)和[旧模型成绩](../local-model/QWEN_FIXED_QUALITY_RESULT.zh-CN.md)不能替代 |
| 目标主机 | 明确机器、一次性非提权测试环境、候选、安装与回退范围。先做[Windows 只读前检](README.md)或核对 Unix 私有目录和依赖；遇到环境冲突即停 | 每种目标主机分别记候选摘要、启动与退出、三附件续收、重复投递、通知、备份副本恢复与回退结果。不得覆盖原资料 |
| 真机续聊 | 先具备可用的独立设备身份与可信接入实现。另行批准指定手机与电脑、专用 HTTPS 测试环境、会话和时限。[出站方案](../mobile/OUTBOUND_PHONE_TRANSPORT_DECISION.md)的协调服务可读正文，须明确接受；不借此开放电脑入站或修改系统信任 | 按[自有聊天验收](../../FIRST_PARTY_CHAT.md)核对短码、单独会话授权、电脑真模型多轮回复、断线只查原操作、重复消息不重复执行、撤权和重启后旧授权失效。收尾确认关闭测试接入 |

保留脱敏的提交、环境、步骤、观测及未验项，不保存凭据、邀请码、个人路径或会话正文。其余[发布判据](../../RELEASE_GATE.md)仍有效，包括事件触发、审批及回执；不能凭本表单独放行。
