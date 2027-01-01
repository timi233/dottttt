# Windows 安装验收（不是成品发布）

开发分支提供构建 x64 用户级安装候选的脚本。运行候选的目标：普通用户不需要另装 Python、管理员权限或配置云端账号。当前流程不颁发代码签名，不创建 GitHub Release，不上传安装产物。已记录的 Windows 托管安装实证来自一次性 Windows Server 2025 环境（管理员运行，UAC 关闭），不是 Win11 x64 非管理员工作区首次创建、日常保存及冷重启的目标机验收。真实手机配对及正式安装发布仍未完成，不要用 CI 成绩代替。见[普通安装环境证据边界](evidence/desktop/ORDINARY_INSTALLER_NATIVE_PROFILE_ADMISSIBILITY.md)。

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

### 独立验收人员：只检查已经收到的研发副本

构建方先完成上面的原件和副本核对，在可信构建侧独立保存提交号、安装包 SHA-256 和**原始清单文件字节**的 SHA-256。清单摘要可在构建侧用 `(Get-FileHash -LiteralPath "windows-output\qa-$commit\installer.json" -Algorithm SHA256).Hash.ToLowerInvariant()` 取得。接收方从独立可信记录取得这三项，不要从收到的 EXE 或随附清单现场算出“预期值”。缺任一项就停止。仓库不会自动传输安装包；这一步不授权分发。

如果已获准取得研发副本，将其保存在本地固定、无人改动的独立目录。接收方不需要原构建目录，无须把 EXE 安装或运行。用**独立可信来源**的核对脚本执行（不是运行接收目录内的脚本）：

```powershell
python -IB windows/verify_received_installer.py "C:\QA\qa-$commit" --commit $commit --expected-installer-sha256 $installerPin --expected-manifest-sha256 $manifestPin
```

只有输出 `received_copy_matches_supplied_pins` 才说明两份文件与独立记录的字节相符；它不证明源码生成关系、签名、安装安全、正式发行或实机验收。Windows 接收端核对需要支持稳定文件身份的本地文件系统；采用真实只读句柄比较卷序列、128 位文件标识、大小、属性和时间，不能核对时直接退出。目录在整个过程中必须无人改动，核对结果也不保证核对结束后文件保持不变。不能用它代替构建端的原件与副本比较，也不能替代两个已安装候选的升级回退验证。

## 使用

1. 只在独立验收环境，运行本次已核对来源及摘要的 `Dottttt-Setup-x64.exe` 完成安装。默认安装位置是当前用户的 `%LOCALAPPDATA%\Programs\Dottttt`。没有可信候选包、系统拒绝运行或安装未确认成功时请停止，不要关闭系统保护。从开始菜单启动「Dottttt」。
2. 一个窗口提供桌面操作；菜单「本机服务 → 打开 Web」访问同一份本机数据。默认只监听 `127.0.0.1:8765`，离线不生成模型回答，不自动下载模型。
3. 关闭桌面主窗口会显示「本机服务」控制窗。控制窗可最小化；Web 和后台提醒仍运行。点击「退出本机服务」或关闭控制窗才会停止服务。没有开机自启或系统服务。
4. 如默认端口已占用，启动器不连接、覆盖或终止其他进程。先查看已有助手控制窗（若存在）；也可显式换端口：`& "$env:LOCALAPPDATA\Programs\Dottttt\Dottttt.exe" --port 8875`。同一用户请只启动一个实例。
5. 默认数据库及本地交付物在 `%LOCALAPPDATA%\Dottttt\data`；备份时先**退出本机服务**，再复制整个目录。旧的源码版数据库不会被自动定位或覆盖。CI 只使用临时的合成用户目录。

从「本机服务 → 备份与恢复说明…」可打开离线说明。这不是备份或恢复按钮，也不会检查你是否已有备份。备份前选「退出本机服务」，在任务管理器中确认当前用户的 Dottttt.exe 已全部退出；只关闭主窗口不够。无法确认时，先不要复制。退出后将整个 `%LOCALAPPDATA%\Dottttt\data` 复制到新的私有位置；保留原目录，不要覆盖已有备份。

若启动时看到「本机数据目录不完整」，可能是主数据库为空文件，或主数据库缺失但仍有相关文件。提示不能证明历史已丢失，也不能证明已有可用备份。启动器不会新建空库。请先保留现状并确认服务已退出，再按上面的步骤备份整个目录；不要删除锁文件或数据库日志。

若看到「本机数据文件只读」，主数据库或现有的固定辅助文件带有只读标记。启动器会在创建服务锁之前停止，不会替你改文件属性。请保留原件，在服务已退出后准备可读写的完整工作副本，再核对恢复位置；不要直接改动只读备份或删除日志。未见此提示也不代表 Windows 访问控制已经通过检查。

如已在本机运行可信的兼容模型服务，可从「本机服务 → 本机模型设置」或桌面工具栏的「本机模型」填写模型名和数字端口，检查格式后选择「保存到下次启动」并确认。不填网址或密钥，不下载模型。只有点「测试连接」才主动读取模型列表。保存后须先退出「本机服务」、再手动打开助手；不会改变当前会话。Windows 会保留此设置；重启后可用于对话和本次启动后新建的纯文本工作台任务，不是 Unix 的「仅本次桌面聊天」授权。附件不会发送给模型。支持的原文字段仍按原文核对；开放式附件问题不生成模型结论，但仍可打开原文。不希望使用模型时，保存离线设置再重启。回环地址不能保证模型服务自身不转发数据。

## 卸载与验收

退出本机服务，然后在 Windows 的「已安装的应用」中卸载。只移除程序和快捷方式，不删除上述个人数据。若决定彻底清除，先核对备份，自行删除该数据目录。重新安装后可继续使用保留的记录。

`Windows local assistant regression → installed_app` 构建安装包并在临时用户目录执行安装、真实原生窗口显示、Tk 操作到 Edge 页面交接、关闭 UI 后后台继续、退出释放端口、卸载保留数据、重装恢复和再次卸载。三附件验收使用同一个资料目录，跨四次实际启动：先收两份，重装后重投第一份并补最后一份，完成后再重投最后一份；随后重开将同一条通知标为已读；再启动时核对不再出现。三次下载逐字节一致，卸载前后数据库字节一致，再用只读 SQLite 检查一条已读收据。成功日志的 `export_sha256` 对应本组合成导出，不是安装包签名。Tk 操作使用与安装包同一提交的真实控件；独立验证安装进程自身的窗口打开和关闭。不要将自动化证据称作真实模型或用户实体 Windows 机的验收。

`--local-model-only` 的独立托管测试检查默认离线、格式核对和确认、下次启动才生效、取消与恢复离线，以及旧离线附件队列保留原模式。该测试刻意要求模型端口零连接，不能代替另行验证真实模型请求。

### 两个不同构建的升级回退：离线观察夹具，不是实机验收

`windows/transition_observer.py` 供独立验收驱动使用，不是给最终用户运行的安装命令。在各自可信的构建环境，先按上文暂存 A、B 两个候选，独立记录各自完整提交号、安装包、`windows-output/bundle/Dottttt/Dottttt.exe` 以及该提交两个普通入口原件（`assistant_web.html`、`web.html`）的 SHA-256。不要用安装后的文件反填预期摘要。两个提交、两个安装包及两个执行文件均须不同；只换包装或修改标签不算。

驱动传入两份 `Build(root, commit, installer_sha, exe_sha, assistant_html_sha, workbench_html_sha)` 和一次性临时目录，创建 `TransitionObserver(scratch, a, b)`。安装目标为夹具新分配的 `app_dir`，合成 LOCALAPPDATA 为 `profile`。驱动另行完成实际安装、启动和退出。每次安装后从 `launch_target(phase)` 获取已核对字节的普通执行文件路径；该方法不启动程序，也不推进观察阶段。它会检查独立构建目录、安装目录下的执行文件和两个 `_internal` 页面，退出后 `observe(phase)` 再校验一次。两个页面可能在两版本间相同；若不同，不能把 B 页面留在回退到 A 的目录内。启动前与退出后的采样不证明运行中页面一直不变，也不验证整个 onedir 目录。合成数据步骤：在 A 用夹具的 `title`、`message`、`memory` 创建一个会话、一条用户消息与多行记忆；在 B 增加 `marker` 记忆；回退后不再补录。每次应用完全退出后，仅按顺序调用 `observe("A")`、`observe("B")`、`observe("A")`。失败后本次观察结束，不补造中间记录。

夹具读取目标执行文件的实际字节，以及同一合成数据库的关机快照；不接受自填 JSON 代替采样。它不运行或下载安装程序，不证明记录由哪个进程写入、安装程序真实执行、附件导出保持一致或签名有效。便携测试使用假安装包字节与真实合成 SQLite 记录；即使三个快照一致，也**不能**据此将 Windows 升级回退或 Win11 标准用户验收标记为通过。
