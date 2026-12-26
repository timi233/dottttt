# macOS、Ubuntu、Arch：用户目录离线安装

这是**源码发行候选**，适用于已经有 Python 3.11+ 的电脑。需要桌面界面时，先用同一个 Python 运行 `python3 -m tkinter` 确认能打开窗口。Arch 此处指 **x86_64**。以下命令不需要管理员权限，不装 Python/Tk、不联网、不加系统服务或登录启动项，也不改 PATH。不是签名的 macOS `.app`、Ubuntu `.deb` 或 Arch 软件包。

## 安装、运行

先把核对过的本地源码快照解压到一个目录，再从该源码目录运行：

```sh
python3 -B unix/install.py install
```

**按构建记录锁定版本（可选）：**验收人员先从可信的同一提交构建记录取得 `source-id`，再在已信任的源码目录执行。下面的 `expected` 必须是那份独立记录中的 64 位小写 SHA-256，不能用待验文件自己生成的值代替。安装器对读取进内存的同一批文件进行核对，摘要不符时，不写入程序或资料。无摘要的旧命令仍可使用。

```sh
python3 -IB unix/install.py source-id
python3 -IB unix/install.py install --expect-source-sha256 "$expected"
# 更新时改用：
python3 -IB unix/install.py update --expect-source-sha256 "$expected"
```

`source-id` 不安装程序，仅标识本次源码中的安装器和精确运行文件清单，不包含个人资料、无关文件或 Git 元数据。换行转换也会改变摘要。它不是签名，不能用来判断未受信任的脚本是否可以执行。`status` 显示的是运行文件版号，不是该源码摘要；升级不会替换原先的固定入口。

从任何目录都可用这个固定入口打开助理。**已使用过的助理请指定原 SQLite 的绝对路径**，不要换库。仅在新使用时才另建一个归自己所有的私有资料目录，然后指定准备创建的数据库名：

```sh
"$HOME/.dottttt-program/dottttt" run --db "/原资料目录/assistant.sqlite"
```

普通运行打开的是可读写工作区。启动前检查现有主库或 SQLite 辅助文件的所有者读写权限位；缺少其中一项时拒绝，不为这次拒绝创建锁文件或更改权限。若主数据库缺失但还有 SQLite 辅助文件（包括正常退出后可能留下的服务锁文件），不会在原处新建空库。请保留所有文件，核对原资料路径；不要删锁文件来强行启动。只读冷备份请保留原件，在 Linux 上使用下文的恢复命令，或在另一个私有目录准备已核对的可读写完整副本。

默认离线，服务只开在 `127.0.0.1:8765`。冲突时可明确另选 `--port 8766`；不接管占用端口的应用。关闭助理主窗口或按 Ctrl+C，退出这次启动的服务。不启动手机服务。

### 可选：仅本次桌面聊天使用已有的本机模型

若已运行自己信任的本机模型服务，只给出服务显示的模型名和数字端口。**不要填网址或密钥。** 先设定 `model_name`，把下例中的资料路径与模型端口换成你自己的。

```sh
"$HOME/.dottttt-program/dottttt" run --db "/原资料目录/assistant.sqlite" \
  --chat-model "$model_name" --chat-model-port 11434
```

启动参数不表示同意。核对原生窗口里的工作区、名称和端口后，选择“仅本次启用”，才会把之后从这个窗口发送的新聊天文字交给 `127.0.0.1` 上的服务。不带历史、记忆或附件，网页与多文件工作台仍离线。关闭确认窗、工作区不满足私有权限或重启后均不沿用授权。不会探测、安装模型或保存设置；模型服务自身是否转发数据，请自行确认。

**旧版升级：** `update` 不替换固定入口。若 `"$HOME/.dottttt-program/dottttt" run --help` 没有这两个选项，先按下文备份、更新，再从同一份已核对的新源码目录把上例中的 `"$HOME/.dottttt-program/dottttt" run` 换成 `python3 -IB unix/install.py run`，仍启动已安装的程序。不必删除旧入口或移动资料。

## Linux：从已安装的入口取回一段聊天

此命令需要 Python 3.11+、Tk 图形桌面和本机 Linux 文件系统。必须由你明确启动，普通打开助理不会检查备份。先退出助理，准备已经按一致性要求生成的单文件冷备份，再指定不存在的新目录，例如：

```sh
"$HOME/.dottttt-program/dottttt" recover-chat \
  --backup "/home/me/private-backups/snapshot/assistant.sqlite" \
  --new-workspace "/home/me/private-workspaces/recovered-weekend"
```

先确认只读查看备份目录，再按会话 ID 选择并确认写入。即使标题相同也不会合并。取消不写入；目标已存在则拒绝，不覆盖。成功不自动运行。需要续聊时用同一安装入口的 `run --db "/home/me/private-workspaces/recovered-weekend/assistant.sqlite"`。只取回所选聊天的文字，不带附件、审批、任务或设备授权。

使用旧的固定入口时，`update` 不会替换入口本身。若安装入口的 `--help` 没有 `recover-chat`，先按下文从可信的新源码完成更新，再以 `python3 -IB unix/install.py recover-chat` 代替示例的第一段命令；仍只运行已安装且核验过的版本。旧版或回退版缺模块会拒绝。详细备份和目标要求见 [单会话恢复](RECOVER_SELECTED_CHAT.md)。较新的 Linux 安装包也提供 [取回聊天命令](../INSTALL_LINUX_PACKAGES.md#备份和卸载)；macOS 不提供此命令。

## 升级、回退、卸载

- **升级：**正常退出原助理（源码方式运行的也要退出），将整个资料目录备份到另一个私有目录。进入核对过的新源码目录，运行 `python3 -B unix/install.py update`。再次用原数据库绝对路径启动。安装器只切换程序代码，不接触数据库、不自动迁移资料。新版本第一次打开数据库时可能执行应用升级；先检查旧记录，再继续工作。
- **核对和回退：**`"$HOME/.dottttt-program/dottttt" status` 显示两个代码版号。退出助理后运行 `"$HOME/.dottttt-program/dottttt" rollback`，只切到已核对的上一版代码，不改 SQLite。**用旧版备份的独立副本启动核对**，不要假定旧代码能打开升级过的数据库，不要把备份直接覆盖现用资料。若当前程序内容损坏但记录及上一版都完好，也可回退。重复回退会在已登记的两版间切换。
- **卸载：**退出后运行 `"$HOME/.dottttt-program/dottttt" remove`。只移除已验证的程序目录和固定入口，不删资料、附件、备份或原源码。若安装入口自己损坏，可从一份可信源码执行 `python3 -B unix/install.py status` 核对，不会自动覆盖损坏或不能归属的文件。

安装程序只管理物理 HOME 下私有的 `.dottttt-program`。HOME 的每一级上级目录都必须归本人或系统所有、不能被其他用户替换；只例外允许少数系统拥有且带 sticky 位的标准临时目录。已经存在的外来目录、链接、额外文件、损坏的清单或不完整安装不能被接管或清空。断电留下无法自动核对的目录时，请正常确认自己的助理已退出，人工把该目录保留到别处后重装程序；保留现用资料。已通过固定入口打开的助理会使升级、回退和卸载拒绝执行；不会扫描或终止别的进程。已安装代码版本最多保留 32 个；此上限不影响资料。

目录核对使用 POSIX 所有权与权限；不要使用另有 ACL 允许其他用户更换目录的 HOME。内容校验用于区分本次安装的代码与其他文件，不是发布者签名。只安装来自可信来源、已核对的源码；不要把资料存进程序目录。

开发验收：在可打开 Tk 窗口的环境运行 `python3 -B -m unittest -v unix.test_install`。测试会创建独立临时 HOME、两份本地代码快照及合成 SQLite，不会使用真实资料。另运行 `python3 -B evidence/desktop/installed_local_acceptance.py` 检查三附件、跨重启导出及卸载后的数据。托管检查不代替目标电脑或真实模型验收。

### 旧程序入口的清单容量

如果更新提示旧入口不支持新版清单容量，新版本没有写入、旧程序和用户 SQLite 数据均不变。请先正常关闭旧助手、核对资料备份，再使用原入口卸载**程序**并按文档安装新版本；用户资料在程序目录之外，不会自动迁移、删除或重置。
