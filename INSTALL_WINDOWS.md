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

如已在本机运行可信的兼容模型服务，可从已安装桌面的「本机模型」填写模型名和数字端口，检查格式后选择「保存到下次启动」并确认。不填网址或密钥，不下载模型。只有点「测试连接」才主动读取模型列表。保存后须先退出「本机服务」、再手动打开助手；不会改变当前会话。Windows 会保留此设置；重启后可用于对话和本次启动后新建的纯文本工作台任务，不是 Unix 的「仅本次桌面聊天」授权。附件不会发送给模型。支持的原文字段仍按原文核对；开放式附件问题不生成模型结论，但仍可打开原文。不希望使用模型时，保存离线设置再重启。回环地址不能保证模型服务自身不转发数据。

## 卸载与验收

退出本机服务，然后在 Windows 的「已安装的应用」中卸载。只移除程序和快捷方式，不删除上述个人数据。若决定彻底清除，先核对备份，自行删除该数据目录。重新安装后可继续使用保留的记录。

`Windows local assistant regression → installed_app` 构建安装包并在临时用户目录执行安装、真实原生窗口显示、Tk 操作到 Edge 页面交接、关闭 UI 后后台继续、退出释放端口、卸载保留数据、重装恢复和再次卸载。三附件验收使用同一个资料目录，跨四次实际启动：先收两份，重装后重投第一份并补最后一份，完成后再重投最后一份；随后重开将同一条通知标为已读；再启动时核对不再出现。三次下载逐字节一致，卸载前后数据库字节一致，再用只读 SQLite 检查一条已读收据。成功日志的 `export_sha256` 对应本组合成导出，不是安装包签名。Tk 操作使用与安装包同一提交的真实控件；独立验证安装进程自身的窗口打开和关闭。不要将自动化证据称作真实模型或用户实体 Windows 机的验收。

`--local-model-only` 的独立托管测试检查默认离线、格式核对和确认、下次启动才生效、取消与恢复离线，以及旧离线附件队列保留原模式。该测试刻意要求模型端口零连接，不能代替另行验证真实模型请求。
