# Ubuntu 24.04 和 Arch Linux x86_64 桌面安装候选

本分支增加了 Ubuntu 24.04 amd64 的 `.deb` 和 Arch Linux x86_64 的 `.pkg.tar.zst` 构建入口。请在各自的目标发行版及架构上构建，不要把 Debian 隔离构建的包当作 Ubuntu 或 Arch 的发行品。候选未签名发布，不提供下载地址，也不要求改动包管理器的签名安全设置。

## 在一次性构建环境核对

使用可信源码，同一 Git 提交，在对应发行版上用已有的 PyInstaller 6.16.0 和 Tcl/Tk 构建。所有输出路径应指向临时、事先不存在的目录或文件。

```sh
python3 -IB unix/build_frozen.py /本次构建的空输出路径
python3 -IB linux/stage_desktop.py /本次构建的空输出路径/bundle/Dottttt /本次构建的暂存路径
# Ubuntu
python3 -IB linux/build_deb.py /本次构建的暂存路径 /本次构建的/dottttt-desktop_0.1.0_amd64.deb
# Arch Linux x86_64
python3 -IB linux/build_arch.py /本次构建的暂存路径 /本次构建的/dottttt-desktop-0.1.0-1-x86_64.pkg.tar.zst
```

构建器只生成文件，不安装、不启动应用。运行归档中自带 Python/Tk，不要求用户另装 Python。Linux 图形桌面仍须具备本发行版兼容的系统库和可用显示会话。用发行版原生工具核对包身份、架构、内容和此次文件摘要，再在一次性环境验证桌面启动。不要使用来源未核对的构建产物。

## 数据与卸载边界

- 程序安装路径为 `/opt/dottttt`，应用菜单打开图形窗口，不启动系统服务或开机启动。默认只在当前设备的回环端口服务，无手机、在线模型或账号接入。
- 数据留在个人空间，与程序文件分开。首次没有默认工作区时，会显示确切位置并要求明确确认；不扫描或自动迁移以前的工作区。
- 退出助理后备份整个个人数据目录。卸载移除的是包管理器列出的程序文件和入口，不要为了重装删除旧数据。
- 托管构建、包内容检查、隔离解包运行与目标机正式安装是不同证据。Arch 容器不是实体桌面。发布前仍按[整体验收](RELEASE_GATE.md)逐项核对。
