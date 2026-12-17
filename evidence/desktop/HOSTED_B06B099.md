# `b06b099` 四平台托管安装记录

本记录只对应提交 `b06b099d160efd3c95cc6cb0815bb7946d3b2c7c`、树 `edb0784422c3644b038c2c4810a5ae3e8c651812`，不适用于其后的版本。根据该提交的 `push` 查询取到四组工作流；逐个对照八个作业的 checkout 原始日志，`git log -1 --format=%H` 的下一行均为上述提交号。所列关键步骤均已执行并通过。

| 平台 | 验证结果 |
| --- | --- |
| Windows x64 | [源码作业](https://github.com/timi233/dottttt/actions/runs/50078039432/job/154390894304)运行 1,339 项，其中 327 项跳过、1,012 项通过。前一提交失败的测试窗口清理和后续的回环查询隔离检查，在本次运行中通过。[用户级安装作业](https://github.com/timi233/dottttt/actions/runs/50078039432/job/154390893844)验证原生窗口、Edge 续办、退出、重装恢复与卸载保留合成数据；结束时再次核对同一暂存 EXE：12,549,964 字节，SHA-256 `f51757d5b309014964b88700af1d4e5d9f06eb8a926e2c45a3e12e4c08562f09`。普通安装的手机检查仍返回 `workspace_not_proved`：没有启动配对、选证书、手机监听或新建数据库。 |
| macOS Apple silicon | [隔离安装的 arm64 .app](https://github.com/timi233/dottttt/actions/runs/50078039491/job/154390893962)通过 Launch Services 打开指定工作区，真实 Aqua 窗口可见；三次离线进程启动保留同一会话的三条合成消息，第二实例被拒，原端口占用未受影响。 |
| Ubuntu 24.04 amd64 | [.deb 安装复验](https://github.com/timi233/dottttt/actions/runs/50078039363/job/154390895325)在第二个隔离容器中实际安装、卸载、重装；保留工作区并恢复会话。Gio 无参数入口显示 X11 窗口，默认不启动模型。 |
| Arch Linux x86_64 | [.pkg.tar.zst 安装复验](https://github.com/timi233/dottttt/actions/runs/50078039363/job/154390895786)在第二个隔离容器中实装、卸载并重装同一包，验证保留工作区、恢复会话和 Gio 无参数入口。 |
| Unix 源码 | [macOS、Ubuntu 和 Arch](https://github.com/timi233/dottttt/actions/runs/50078039462)的本地 HTTP 与原生 Tk 检查另行通过，不替代安装物或实体设备。 |

Linux 日志中 `system_install: false` 属于包格式及提取预检；上述安装结论取自后续真实包管理器步骤和运行收据。Windows 作业中的隔离手机 TLS 测试与手机宽度的 Edge 窗口，均不等于真手机配对。本记录不证明目标机安装、真实手机与本地模型同会话续聊、开放式附件问答、发行签名或可分发性；也不提供安装包。

用同一提交的校验器离线检查 [JSON](HOSTED_B06B099.json)：

```sh
python -B evidence/desktop/hosted_install_evidence.py evidence/desktop/HOSTED_B06B099.json \
  --expected-commit b06b099d160efd3c95cc6cb0815bb7946d3b2c7c \
  --expected-tree edb0784422c3644b038c2c4810a5ae3e8c651812
```

这是证据包一致性校验，不联网、不安装、不验签，不能输出 `release_ready: true`。
