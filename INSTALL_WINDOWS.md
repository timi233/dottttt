# Windows 安装验收（不是成品发布）

开发分支提供可重复构建的 x64 用户级安装包。目标：普通用户不需要另装 Python、管理员权限或配置云端账号。当前流程不颁发代码签名，不创建 GitHub Release，不上传安装产物；Windows CI 通过也不等于在你的实体机上完成验收。

## 构建（开发机／CI）

在 Windows x64、Python 3.12（含 Tcl/Tk）、Inno Setup 6 环境，进入仓库根目录：

```powershell
python -m pip install pyinstaller==6.16.0
.\windows\build.ps1
```

构建包位于 `windows-output\Dottttt-Setup-x64.exe`，脚本打印本次构建的 SHA-256。CI 包装步骤在一次性 runner 中执行，不会在用户的电脑安装任何东西。构建使用 [PyInstaller 的 onedir 模式](https://pyinstaller.org/en/stable/usage.html) 和 [Inno Setup](https://jrsoftware.org/isinfo.php)。请只运行来源可信、校验结果正确的构建产物；不要关闭系统保护来运行未知程序。

## 核对同一份开发候选（验收人员）

只在干净的、可信的同一 Git 检出中构建和核对。以下命令放在本次构建完成后、验收之前和之后分别执行；不要将其他目录中残留的安装包视为本次构建。每轮使用全新的构建目录。

```powershell
$commit = git rev-parse --verify HEAD
if ($LASTEXITCODE -ne 0) { throw "找不到构建提交" }
$before = python -IB windows/installer_identity.py stage --commit $commit
if ($LASTEXITCODE -ne 0) { throw "安装包暂存失败" }
# 验收对象：windows-output\qa-<完整提交号>\Dottttt-Setup-x64.exe
# 全部安装验收通过后再核对，不重新生成 $before：
python -IB windows/installer_identity.py verify --commit $commit --expected-sha256 $before
if ($LASTEXITCODE -ne 0) { throw "安装包与本次验收不一致" }
```

暂存目录只允许原名安装包和 `installer.json`，已存在的目录不会被覆盖。记录绑定完整提交号、Inno 配置版本、字节数和本次 SHA-256。后验核对用测试前单独保存的摘要比对原件和副本，不信任单独附带的清单。哈希相同仅说明此次核对的字节一致，不证明二进制可重复构建、已签名或通过实机验收；此过程不会发布产物。

## 使用

1. 安装在当前用户的 `%LOCALAPPDATA%\Programs\Dottttt`。从开始菜单启动「Dottttt」。
2. 一个窗口提供桌面操作；菜单「本机服务 → 打开 Web」访问同一份本机数据。默认只监听 `127.0.0.1:8765`，离线不生成模型回答，不自动下载模型。
3. 关闭桌面主窗口会显示「本机服务」控制窗。控制窗可最小化；Web 和后台提醒仍运行。点击「退出本机服务」或关闭控制窗才会停止服务。没有开机自启或系统服务。
4. 如默认端口已占用，启动器不连接、覆盖或终止其他进程。先查看已有助手控制窗（若存在）；也可显式换端口：`& "$env:LOCALAPPDATA\Programs\Dottttt\Dottttt.exe" --port 8875`。同一用户请只启动一个实例。
5. 默认数据库及本地交付物在 `%LOCALAPPDATA%\Dottttt\data`；备份时先**退出本机服务**，再复制整个目录。旧的源码版数据库不会被自动定位或覆盖。CI 只使用临时的合成用户目录。

## 卸载与验收

退出本机服务，然后在 Windows 的「已安装的应用」中卸载。只移除程序和快捷方式，不删除上述个人数据。若决定彻底清除，先核对备份，自行删除该数据目录。重新安装后可继续使用保留的记录。

`Windows local assistant regression → installed_app` 构建安装包并在临时用户目录执行安装、真实原生窗口显示、Tk 操作到 Edge 页面交接、关闭 UI 后后台继续、退出释放端口、卸载保留数据、重装恢复和再次卸载。Tk 操作使用与安装包同一提交的真实控件；独立验证安装进程自身的窗口打开和关闭。不要将自动化证据称作真实模型或用户实体 Windows 机的验收。
