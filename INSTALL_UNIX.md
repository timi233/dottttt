# macOS、Ubuntu、Arch：源码启动与恢复

这是开发候选的普通用户运行方式，不是 macOS 安装包、Linux 软件包或系统服务。Arch 指 **Arch Linux x86_64**，不是 ARM64。

## 启动与停止

确认用于启动的同一个 Python 为 **3.11 或以上**。桌面需要 Tcl/Tk；`python3 -m tkinter` 应能在当前桌面打开测试窗。Ubuntu 24.04 对应 [`python3-tk`](https://packages.ubuntu.com/en/noble/python3-tk)，Arch x86_64 对应发行版 [`python` 与可选的 `tk`](https://archlinux.org/packages/core/x86_64/python/)。macOS 上核对的是你实际选择的 Python 和 Tk；不要假定任意系统 Python 都可用。不需要给应用管理员权限。有命令行而没有图形环境时，可以只运行服务，用同一设备上的浏览器打开 Web。

选择已核对提交的一份完整源码，代码和数据用不同的目录。把以下 `app` 改成实际且不随工作目录变化的源码路径；已有助理数据时，把 `data` 和 `db` 设置为原工作区的绝对路径和原数据库文件名；如果文件原来叫 `dottttt.sqlite3`，不要另建 `assistant.sqlite`。

```sh
app="$HOME/local-apps/dottttt/已核对的版本"
data="$HOME/.local/share/dottttt"
db="$data/assistant.sqlite"
umask 077
mkdir -p "$data"
python3 -B "$app/server.py" --db "$db" --port 8765
```

第一个终端保持前台运行。第二个终端用同一个源码路径运行 `python3 -B "$app/assistant_desktop.py" --port 8765`，或者打开本机 Web：`http://127.0.0.1:8765/assistant`。默认离线，不配置模型、不开放局域网。若端口冲突，先核对是不是自己之前启动的进程；如果不是，换一个明确的端口，并让两条命令端口一致。

关掉桌面窗不会退出服务。要完全停止，回到启动服务的那个终端按 **Ctrl+C**，等它退出。不要删除锁文件或结束不明进程。再打开桌面前，先确认本机服务已启动。

## 升级与恢复

1. 停止旧版本服务，再将**整个数据目录**复制到新的私有备份目录。不要在服务写入时直接复制正在使用的 SQLite 文件，也不要只复制源码目录。
2. 新源码放在另一个版本目录，旧版先保留。只换启动命令的 `app`，`data` 和 `db` 保持不变。同一数据库不同时运行两个版本。升级后先确认旧会话及记录可读，再继续使用。
3. 如需恢复，先停服务，将备份复制到**另一个**私有目录，从该副本启动并核对原记录。保留当前数据，不把备份直接覆盖上去。若考虑回退代码，请将旧版指向旧版备份的副本，不假定旧版本能读取已升级的数据。

## 验收证据与缺口

- [同一提交的托管 Unix 任务](https://github.com/timi233/dottttt/actions/runs/48927457006)在 macOS Apple silicon 原生 runner、Ubuntu 24.04 runner 和 **Arch x86_64 容器**分别通过源码运行、Tk 与重启回归。Arch 容器不等于实体 Arch 桌面。Windows 有单独的 [安装验收流程](INSTALL_WINDOWS.md)；不以 Unix 的源码验证代替。
- 另用 `cfe9aa247b19aa3dd12fb8a22d99faa584d256ca` 到 `8b4fdcd215bf01c53694aae7fa68401c5ea3b5ee`（候选树 `208276c049c5335400dea712a07ef4a26ce687e7`）两个干净源码快照，在 **Debian 13 x86_64 的隔离 X11** 实测实际桌面 CLI 显示、退出该独立客户端后服务仍在、前台服务退出释放端口、同库并发启动被拒绝、移走旧源码后从新目录继续同一会话、独立备份副本恢复、SQLite 完整性正常。客户端退出由测试器终止其子进程，不是窗口管理器关窗验收。未做四种系统各自的目标机安装。
- 给验收人员复跑：使用两个可信的本地 `git archive --format=tar` 快照，在隔离 Xvfb 环境运行 `xvfb-run -a python3 -B evidence/desktop/unix_source_upgrade_smoke.py /path/earlier.tar /path/candidate.tar`。脚本需 Python 3.12+、Tk、`xwininfo`（Ubuntu [`x11-utils`](https://packages.ubuntu.com/noble/x11-utils)，Arch [`xorg-xwininfo`](https://archlinux.org/packages/extra/x86_64/xorg-xwininfo/)）。只启动临时的回环服务，不连接用户工作区，不安装任何东西。
