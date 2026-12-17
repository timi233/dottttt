# `7d6b60d` 托管安装证据（历史记录）

本记录只绑定 2026 年 12 月 17 日的提交 `7d6b60d38d1242ff59b881e9882a4ddee3e9a541` 和树 `507e3458f3e1d051988d333ff95cc8ca0a177ebc`，**不适用于后续提交**。从该提交的 `push` 查出四组工作流，逐个核对了八个作业在原始 `git log -1 --format=%H` 后实际输出的提交号，而非只引用触发时的 SHA。记录只包含最后确已通过的对应作业和步骤。

| 范围 | 原始证据 | 核对结果 |
| --- | --- | --- |
| Windows x64 | [源码复跑](https://github.com/timi233/dottttt/actions/runs/50039238265/job/154269885844)、[隔离安装](https://github.com/timi233/dottttt/actions/runs/50039238265/job/154269889147) | 同提交源码复跑报告 1,325 项（含 327 项跳过，998 项通过），本机 HTTP 和原生 Tk 冒烟通过。实际 Inno 用户级安装覆盖窗口、Edge 续办、退出、重装恢复、卸载保留测试资料及结束后的同一暂存包摘要核对。普通安装的手机检查停在 `workspace_not_proved`，没有配对、TLS 选档、手机监听或新建数据库；同作业的测试专用 TLS 驱动不是普通 EXE 入口。 |
| macOS Apple silicon | [隔离 arm64 .app / Aqua](https://github.com/timi233/dottttt/actions/runs/50039238249/job/154269871305) | 安装用可执行文件架构和摘要通过核对；在隔离 Applications 下用 Launch Services 启动指定工作区，显示真实 Aqua 窗口。合成会话跨三次离线进程继续使用，重复运行拒绝、原占用端口保留。临时自签校验不等同发行签名、公证或目标 Mac。 |
| Ubuntu 24.04 amd64 | [原生 .deb／第二隔离容器](https://github.com/timi233/dottttt/actions/runs/50039238357/job/154256780869) | 格式预检之后确实由 dpkg 安装、卸载及重新安装同一包。可见 X11 窗口，同会话保留三条合成消息，卸载保留工作区，重装恢复；Gio 从桌面入口无参数启动并保持默认离线。 |
| Arch Linux x86_64 | [原生 .pkg.tar.zst／第二隔离容器](https://github.com/timi233/dottttt/actions/runs/50039238357/job/154256781094) | 格式预检之后确实由 pacman 安装、完整性检查、卸载及重装同一包。可见 X11 窗口，同会话保留三条合成消息，卸载保留工作区，重装恢复；Gio 从桌面入口无参数启动并保持默认离线。 |
| Unix 源码回归 | [macOS、Ubuntu、Arch 运行](https://github.com/timi233/dottttt/actions/runs/50039238208) | 三项源码级本机 HTTP/Tk 验证分别通过。与上述安装验证分开，不代替实体机。 |

[独立 Windows NTFS 检查及 Tk 源码夹具](https://github.com/timi233/dottttt/actions/runs/50039238455)不属于安装记录，不用于证明普通安装入口或手机权限。

用现有校验器离线核对 [JSON](HOSTED_7D6B60D.json)：

```sh
python -B evidence/desktop/hosted_install_evidence.py evidence/desktop/HOSTED_7D6B60D.json \
  --expected-commit 7d6b60d38d1242ff59b881e9882a4ddee3e9a541 \
  --expected-tree 507e3458f3e1d051988d333ff95cc8ca0a177ebc
```

该记录通过时，校验器输出 `hosted_checks_passed: true`、`release_ready: false`。它只核对证据包的一致性，不联网、不安装、不校验签名。没有保留或分发安装物；目标设备安装、真实手机用同一会话和本机模型、通用附件问答、正式签名发行仍不在证明范围。
