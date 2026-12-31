# Ubuntu 24.04 和 Arch Linux x86_64 桌面安装候选

**目前没有签名发行包，也没有可下载的安装包。** 下列步骤面向评估开发候选的人。不要把 Debian 上生成的包当作 Ubuntu 或 Arch 的发行品，也不要为了试装降低软件包签名要求。

| 平台 | 已核对到哪一步 |
| --- | --- |
| Arch Linux x86_64 | [托管隔离验收](https://github.com/timi233/dottttt/actions/runs/49554148586/job/152576072830)用原生 `pacman` 安装候选；两次可见桌面启动复用了同一会话。是容器内的 X11 证据，不是实体机、应用菜单点击或签名发行验收。 |
| Ubuntu 24.04 amd64 | [托管隔离验收](https://github.com/timi233/dottttt/actions/runs/49558498780/job/152591431117)用原生 `dpkg` 安装候选；两次可见桌面启动复用了同一会话。是容器内的 X11 证据，不是实体机、应用菜单点击或签名发行验收。 |

## 构建并核对自己的候选包

从同一可信源码提交的仓库根目录运行。用对应发行版的 x86-64 构建环境和已经准备好的 PyInstaller 6.16.0、Python 与 Tcl/Tk；还需 Ubuntu 的 `dpkg-deb` 或 Arch 的 `zstd`。先备齐工具和发行版依赖，下面的构建步骤不下载、不安装、不启动应用。PyInstaller 的 Python 必须带可打包的共享运行库。

```sh
work="$(mktemp -d /tmp/dottttt-linux.XXXXXXXX)" &&
  python3 -IB unix/build_frozen.py "$work/frozen" &&
  python3 -IB linux/stage_desktop.py "$work/frozen/bundle/Dottttt" "$work/stage"
```

只运行与构建环境匹配的一组。以下文件名与本分支构建器的版本一致。

**Arch Linux x86_64：**

```sh
pkg="$work/dottttt-desktop-0.1.0-1-x86_64.pkg.tar.zst"
python3 -IB linux/build_arch.py "$work/stage" "$pkg" &&
  pacman -Qip "$pkg" &&
  pacman -Qlp "$pkg" &&
  sha256sum "$pkg"
```

**Ubuntu 24.04 amd64：** 若构建未通过，停在这里，不继续试装。

```sh
deb="$work/dottttt-desktop_0.1.0_amd64.deb"
python3 -IB linux/build_deb.py "$work/stage" "$deb" &&
  dpkg-deb --field "$deb" Package Version Architecture Depends &&
  dpkg-deb --contents "$deb" &&
  sha256sum "$deb"
```

确认包名为 `dottttt-desktop`，架构分别是 `x86_64` 或 `amd64`，并看到 `/opt/dottttt/Dottttt`、`/usr/share/applications/dottttt.desktop` 和 `/usr/share/icons/hicolor/scalable/apps/dottttt.svg`。保留本次可信构建记录的 SHA-256，安装前再比较。摘要能发现文件变化，不能代替签名和来源核对。

## 在隔离图形桌面试装和启动

只对刚核对过的本机构建候选，在一次性图形环境执行。下面的安装命令会更改测试系统；若 `/opt/dottttt` 或同名菜单入口已被别的程序占用，不要覆盖，换干净环境验证。发行版兼容的图形库须已经就绪；软件包自带 Python/Tk，**运行端**不必另装 Python。中文界面需要本机已有支持中文的字体。

Arch 的 `pacman -T` 只检查本机是否已有运行依赖。若缺任何一项，或现有签名策略拒绝本地包，先停下；不更改签名策略，不强制跳过依赖。

```sh
pacman -T glibc zlib libx11 libxext libxrender libxft fontconfig &&
  sudo pacman -U "$pkg"
pacman -Qo /opt/dottttt/Dottttt
```

对自己构建并核对的 Ubuntu 专用包，先用下面的命令检查依赖计划，再决定是否在一次性环境试装。尚未构建时可走[源码启动](INSTALL_UNIX.md)。`--no-download` 不获取缺失的依赖；依赖不齐就停止。

```sh
apt-get --simulate --no-download install "$deb"
```

只有在单独核对模拟计划、确认无意外升级或移除，并决定继续试装后，才执行这一组：

```sh
sudo apt-get --no-download install "$deb" &&
  dpkg-query -S /opt/dottttt/Dottttt
```

用**普通用户**在应用菜单打开「小蛙 · 本地助理」（英文界面为 “Dottttt · Local Assistant”）。没有默认工作区时，窗口会显示 `$HOME/.local/share/dottttt/assistant.sqlite` 的实际位置；只有确认新建才创建，不搜索、搬迁或覆盖旧工作区。已有默认工作区直接沿用。如原资料在另一位置，先停止原进程，核对原数据库的完整路径及文件名再显式打开（文件名不一定叫 `assistant.sqlite`）：

```sh
db="/原工作区的实际绝对路径/原主数据库文件名"
test -f "$db" && test -s "$db" && /opt/dottttt/Dottttt --db "$db"
```

默认离线，只在本机回环地址提供服务，不自启、不连手机或在线模型。关闭主窗口会停止本次服务。遇到端口或工作区占用，先回到已有窗口或正常退出原实例；不要删锁文件。若当前环境打不开图形窗口，按[源码入口](INSTALL_UNIX.md)查看终端和本机浏览器的替代方式。

## 备份和卸载

包含新帮助的普通桌面可在「帮助 → 本机备份与恢复说明…」阅读本机文字说明。它不是自动备份或恢复入口，不会检查或打开文件。正常退出后，备份**整个数据目录**（包括 SQLite 附属文件），不要只复制正在使用的数据库，也不要用备份覆盖原位置。取回时先在另一个私有目录验证副本。

新版候选支持从**指定的单文件冷备份**取回一段聊天，而不用另装 Python 或从源码运行脚本。菜单普通启动不查找备份。关闭原工作区后，请确认备份与新工作区的父目录各自私有、彼此不同；目标目录必须不存在。不要复制运行中的数据库，也不要删除日志或锁。

```sh
/opt/dottttt/Dottttt recover-chat --help
/opt/dottttt/Dottttt recover-chat --backup "/home/me/备份/assistant.sqlite" --new-workspace "/home/me/工作区/recovered-weekend"
```

先确认查看会话目录，再按原 ID（相同标题也能区别）选择并确认写入。只取回所选会话的文字，不还原附件、任务、批准、配对或凭据；不会自动运行助手。成功后可用上面的 `--db` 显式打开新目录中的 `assistant.sqlite`。[详细要求与失败处理](unix/RECOVER_SELECTED_CHAT.md)。旧包如不识别子命令，不要用原工作区作目标。

同一开发版本可能有不同构建，显示的包版本号相同不等于资源已经更新。正常退出助手后，按上文核对候选来源、摘要和安装计划。安装后可用源码内的只读命令比较实际文件；Ubuntu 例子如下，Arch 将 `"$deb"` 换为 `"$pkg"`。用普通用户执行，不需要启动助手或读取工作区。

```sh
python3 -IB evidence/desktop/linux_package_acceptance.py --verify-installed "$deb"
```

只有输出 `installed_payload_matches_package` 才表示核对到的程序、内置资源、菜单和图标与所选包相符；它不证明安装签名、包管理器状态或个人数据恢复。缺失、内容混杂或遇到额外程序文件就停止，不要手动删文件、反复启动或覆盖工作区；先保留完整资料副本，核对包管理器结果及候选来源。

在测试机只卸载本软件包，不递归删除依赖，不移除个人数据。任选与系统匹配的一条：

- Arch：`sudo pacman -R dottttt-desktop`
- Ubuntu：`sudo apt-get remove dottttt-desktop`

确认程序和菜单项移除、原数据目录仍在。不要手动删除资料目录来解决启动错误。测试机安装、卸载或桌面回放与正式发布分别记录；发版前仍按[整体验收](RELEASE_GATE.md)核对。


### 发行盘点：从指定开发包导出文件清单，不放行发行

在隔离的 Linux 构建机，使用**该次独立构建记录**中的 SHA-256 校验开发包（不要把待检文件临时自算的值当作来源凭证）：

```sh
python -IB evidence/desktop/linux_package_acceptance.py /absolute/path/to/candidate.deb --inventory-sha256 "$EXPECTED_PACKAGE_SHA256"
```

同样支持 `.pkg.tar.zst`。工具在私有临时目录复制并核实包字节后才解析，向标准输出写一份 JSON；不安装、启动或上传。清单将包元数据声明的系统依赖与实际载荷文件的 SHA-256、符号链接分开；Arch 还报告包内声明的配方摘要。许可相关文件名命中只供逐项复核，空列表不排除正文或嵌入归档中的声明。构建脚本中的 PyInstaller 固定版本和共享库文件名均不能证明实际依赖版本；未核实字段保留 `unknown`。这不是完整 SBOM、权利授权、签名或发行记录。
