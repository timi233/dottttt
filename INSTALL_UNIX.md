# macOS、Ubuntu、Arch：源码启动与恢复

这是开发候选的普通用户运行方式，不是 macOS 安装包、Linux 软件包或系统服务。Arch 指 **Arch Linux x86_64**，不是 ARM64。

macOS Apple silicon 另有[自带运行时的应用候选](INSTALL_MACOS_BUNDLE.md)，不是签名发行品。

Ubuntu 24.04 amd64 与 Arch Linux x86_64 也有[独立桌面安装候选](INSTALL_LINUX_PACKAGES.md)，不依赖全局 Python；尚未发行。

如希望在移走源码后仍能使用固定入口，可选择[用户目录离线安装、更新和回退](unix/INSTALL_SOURCE.md)。不安装系统软件，也不需要搬迁已有资料。

## 启动与停止

确认启动用的 Python 是 **3.11 或以上**。桌面需要 Tcl/Tk；`python3 -m tkinter` 应能在当前桌面打开测试窗。Ubuntu 24.04 对应 [`python3-tk`](https://packages.ubuntu.com/en/noble/python3-tk)，Arch x86_64 对应发行版 [`python` 与可选的 `tk`](https://archlinux.org/packages/core/x86_64/python/)。macOS 上请用要启动本应用的那个 Python 检查，不假定任意系统 Python 都带 Tk。不需要管理员权限。

**桌面只开一个终端。** 第一次准备一个归自己所有、其他用户不可写的数据目录。已使用过的助手，直接沿用原数据库的绝对路径和文件名，不要换成一个空库，也不需要搬动数据。下面以新工作区为例：

```sh
app="$HOME/local-apps/dottttt/已核对的版本"
data="$HOME/.local/share/dottttt"
(umask 077; mkdir -p "$data")
python3 -B "$app/unix_launcher.py" --db "$data/assistant.sqlite"
```

之后只需用相同的源码和数据库路径执行最后一行。桌面和多文件工作台共用这一次启动的本机服务。**关闭主窗口或在该终端按 Ctrl+C，都会停止本次启动的服务**；只关多文件工作台不会停止。默认离线，不读取其他工作区，不配置模型或开放局域网。端口默认为 `127.0.0.1:8765`；若被其他程序占用，助手不会连接或关闭该程序。请回到已启动的助手或明确指定其他 `--port`。若同一数据库正被其他服务使用，不要删锁文件；先正常退出原服务。

**无图形桌面时**，可用原来的分离方式启动独立服务：先设置好同样的 `app` 与 `db`（原数据库绝对路径），再运行：

```sh
umask 077
python3 -B "$app/server.py" --db "$db" --port 8765
```

在同一设备访问 `http://127.0.0.1:8765/assistant`。如手动连接这个独立服务，可在另一个终端运行 `python3 -B "$app/assistant_desktop.py" --port 8765`；关闭独立客户端**不会**退出服务，须在服务的终端按 Ctrl+C。不要同时为同一数据库运行这条命令和单终端桌面入口。

## 手机上能续聊吗？

默认启动只服务这台电脑。在原生桌面选择一条会话，打开「手机续聊设置检查」→「检查本机工作区」，即可核对该会话是否在本次打开的工作区中。没有会话时会先说明如何建立；换到另一条会话后，旧检查自动失效。检查不需要手机、模型或证书，不会配对、生成邀请码、共享会话或新增监听。即使核对成功，也不代表手机可连接。

## 可选：这一次桌面运行使用本机模型

默认仍离线。如果已自行启动可信的本机模型服务，可以为这一次桌面运行提供准确模型名和数字端口：

```sh
python3 -B "$app/unix_launcher.py" --db "$data/assistant.sqlite" \
  --chat-model "$model_name" --chat-model-port 11434
```

打开后仍须在原生窗口明确同意。只有随后从该窗口新发送的消息会交给 `127.0.0.1` 上的模型，不带历史、记忆或附件；浏览器、文件任务和旧消息重试不使用这个授权。不探测端口、不保存设置，关闭主窗口后授权作废。回环地址不能保证模型自身不会转发，请只使用你信任的服务。工作区须由当前用户独占，切换或替换数据库后不会沿用原授权。

## 升级与恢复

1. 停止旧版本服务，再将**整个数据目录**复制到新的私有备份目录。不要在服务写入时直接复制正在使用的 SQLite 文件，也不要只复制源码目录。
2. 新源码放在另一个版本目录，旧版先保留。只换启动命令的 `app`，`data` 和 `db` 保持不变。同一数据库不同时运行两个版本。升级后先确认旧会话及记录可读，再继续使用。
3. 如需恢复，先停服务，将备份复制到**另一个**私有目录，从该副本启动并核对原记录。保留当前数据，不把备份直接覆盖上去。若考虑回退代码，请将旧版指向旧版备份的副本，不假定旧版本能读取已升级的数据。

## 验收证据与缺口

- 新的单终端桌面入口通过了 Debian 13 x86_64 的隔离 X11 实测：原生 Tk 发消息与重开同一会话、Tk 关窗回调与命令行 Ctrl+C 分别释放本次端口、独立服务占用端口时不接管也不创建数据库、同库并发被拒绝。这个结论不是三种目标系统安装验收。

- [同一提交的托管 Unix 任务](https://github.com/timi233/dottttt/actions/runs/48927457006)在 macOS Apple silicon 原生 runner、Ubuntu 24.04 runner 和 **Arch x86_64 容器**分别通过旧分离入口的源码运行、Tk 与重启回归。Arch 容器不等于实体 Arch 桌面。Windows 有单独的 [安装验收流程](INSTALL_WINDOWS.md)；不以 Unix 的源码验证代替。
- 另用 `cfe9aa247b19aa3dd12fb8a22d99faa584d256ca` 到 `8b4fdcd215bf01c53694aae7fa68401c5ea3b5ee`（候选树 `208276c049c5335400dea712a07ef4a26ce687e7`）两个干净源码快照，在 **Debian 13 x86_64 的隔离 X11** 实测实际桌面 CLI 显示、退出该独立客户端后服务仍在、前台服务退出释放端口、同库并发启动被拒绝、移走旧源码后从新目录继续同一会话、独立备份副本恢复、SQLite 完整性正常。客户端退出由测试器终止其子进程，不是窗口管理器关窗验收。未做四种系统各自的目标机安装。
- 给验收人员复跑：使用两个可信的本地 `git archive --format=tar` 快照，在隔离 Xvfb 环境运行 `xvfb-run -a python3 -B evidence/desktop/unix_source_upgrade_smoke.py /path/earlier.tar /path/candidate.tar`。脚本需 Python 3.12+、Tk、`xwininfo`（Ubuntu [`x11-utils`](https://packages.ubuntu.com/noble/x11-utils)，Arch [`xorg-xwininfo`](https://archlinux.org/packages/extra/x86_64/xorg-xwininfo/)）。只启动临时的回环服务，不连接用户工作区，不安装任何东西。
