# 普通 Windows 安装：真实一次性 Profile 的准入方案

核对基线：`21930970ec6c90c7ecfb6346066e0a6fe6beff0e`。本方案没有运行安装包、创建 Windows 用户、改变现有工作流或启用候选存储。旧的安装与 NTFS 源码验证保留；它们不替代此方案。

## 两层不混用

| 层级 | 可验证 | 不可替代 |
| --- | --- | --- |
| 专用 GitHub 托管 Windows 任务的原生 Profile | 每个任务使用新的 VM，可让安装程序和普通 EXE 使用该 VM 自己加载的非真人测试 Profile。无须额外创建用户或传口令；需在任务实际读回 KnownFolder 和应用默认路径。 | 当前安装任务是 `windows-2025`，即 Windows Server 2025；GitHub 文档还明确普通 Windows 托管 VM 默认以管理员运行且 UAC 关闭。不能当作非提权 Windows 客户端验收。 |
| 已获准的 Windows 11 x64 一次性云端测试桌面 | 由**已配置**的本地标准 QA 用户测试普通安装、首启、退出重启；每轮从新来宾 Profile 或未使用的快照启动，不使用任一真人账户。 | 不代表用户电脑、真机配对、通用模型或发布通过。没有现成场地就标记未做；不临时新增付费资源、账号、口令、策略或远程访问。 |

来源：[GitHub 托管 VM 与管理员权限](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges)、[GitHub 官方 runner-images 的系统类型](https://github.com/actions/runner-images/blob/main/README.md)、[Microsoft Windows 客户端与服务器产品类型](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/content/wdm/ns-wdm-_osversioninfoexw)。[只读客户端前检](windows_target_preflight.py) 还会在非工作站类型中先返回 `unsupported_windows_client`，在 Session 0 或提升令牌下也停止。因此标准 GitHub Server runner 无法通过该现有客户端门槛，即使某次同 SID 受限令牌启动成功。仓库[既有受限令牌探针](../../WINDOWS_WATCH_EVIDENCE_NEXT.md) 不是第二个真实 Profile，也没有通过其受限启动对照；本方案不重跑该探针来替代。

[现有测试](../../windows/windows_smoke.py) 显式给 Inno 传 `/DIR` 并覆盖 EXE 的 `LOCALAPPDATA`，而[普通候选的检查](../../mobile_windows_private_workspace.py) 要求原生 `SHGetKnownFolderPath(FOLDERID_LocalAppData, ..., NULL)` 与继承的字符串完全一致。NULL 指当前 Windows 用户；不能让临时文件夹、环境覆盖、硬编码路径、注册表重定向或测试实现代替已加载的 Profile。[Microsoft API 文档](https://learn.microsoft.com/windows/win32/api/shlobj_core/nf-shlobj_core-shgetknownfolderpath)
[Inno 配置](../../windows/Dottttt.iss) 为 `PrivilegesRequired=lowest` 和用户级默认位置；它决定安装模式，而**并不把已经持有管理员权限的进程降权**。[Inno 安装模式说明](https://jrsoftware.org/inno-setup/documentation/topic_admininstallmode.htm)

## 第一步：专用托管任务，先做原生 Profile 对照

1. 另开一轮独立的全新 Windows 托管任务，不在已经执行过当前安装烟测的任务接着安装。仅承载同一提交、同一已核验构建的测试工件；保留来源与摘要独立比对。若已有工作流不提供授权的私有工件传递，则在此专用机器使用原有受控构建方式生成同提交工件，记录新产物自己的摘要，不把两个独立构建当成字节相同。只给代码读取权限，不把仓库凭据、密钥、支付资料、用户浏览器 Profile 或账户传入安装进程；不新增公开附件或发布。本方案不调度这轮。
2. 在未来任务只读记录实际操作系统类型、交互 Session 是否非零、当前令牌是否提升、测试目录是否位于固定 NTFS 盘、原生 KnownFolder 是否逐字符等于进程继承的 `LOCALAPPDATA`，只输出状态或布尔值，不输出 SID、用户、绝对路径和原始错误。验证 Start Menu 用同一个已加载 Profile，安装器、其子进程和后续 EXE 的令牌用户、会话及原生 Profile 一致；若无法确认则停止。只剔除不必要的令牌/凭据环境变量；不得替换原来的 `USERPROFILE`、`LOCALAPPDATA`、AppData 和桌面会话。当前真实 profile 路径匹配可先在**已核验的专用任务**中运行以下只读短探针；它不代替其余准入条件：

   ```python
   import os
   from mobile_windows_private_workspace import _known_local_data
   from mobile_windows_private_acl import _Native, _local_shape

   try:
       known = _known_local_data()
       drive, _parts = _local_shape(known)
       matched = known == os.environ.get("LOCALAPPDATA")
       fixed = matched and _Native().fixed_ntfs(drive)
   except (OSError, AttributeError, ValueError):
       matched = fixed = False
   print("known_folder_match=" + str(matched).lower())
   print("fixed_ntfs=" + str(fixed).lower())
   raise SystemExit(0 if matched and fixed else 2)
   ```

3. 在实际路径中只观察不存在性：`%LOCALAPPDATA%\Programs\Dottttt`、`%LOCALAPPDATA%\Dottttt`、实际 Start Menu 应用组、卸载记录，以及默认回环端口的冲突快照。现有 [只读前检](windows_target_preflight.py) 中有关 KnownFolder、注册和端口的单项检查可复用；不要把 Server 上运行时提前退出的客户端前检改成成功。如果发现任一历史对象或 OS/路径不确定，只报告阻塞，不删除、不改 ACL、不换端口、不预建数据目录。
4. 在授权的独立任务中运行自己的真实 Inno 安装包，保留默认路径、开始菜单和当前账号，不用 `/DIR`、`/ALLUSERS` 或管理员启动覆盖。通过正常 Start Menu 项启动普通 EXE，无启动模型、手机或自定义配置。启动前再次确认安装程序未提前创建数据目录。验证普通窗口出现、只监听应用自己的回环端口，至少一个合成会话在干净退出和重启后仍为同一内部标识；卸载实例只核对本次程序及用户级注册清除，合成数据按产品约定保留，不做目录清扫。当前暂存创建模块并未接到普通安装入口，因此本任务即使通关也只得到 `native_profile_installer_baseline`；不得把缺少私有工作区证明改写为成功。非提权、客户端和首次写入前持有须另列。
5. 来宾任务仅在已授权网络安排下运行，业务流程不使用外网、真实模型、手机号、配对、证书或客户数据；隔离的命名 Profile 不等于没有网络。普通 GitHub 托管 runner 需要连接其编排服务。不在作业里切防火墙、改 NIC、改机器策略或为测试关闭安全防护。

### 可运行的一次性托管入口（须明确 opt-in）

Git 远端 HEAD 指向 `main`（本次核对为 `46a01e62…`），默认分支没有任何
`.github/workflows` 文件。GitHub 只允许默认分支已有的 workflow 接收
`workflow_dispatch`，改 feature ref 不能绕过。因此本轮新增独立的
[一次性工作流](../../.github/workflows/native-profile-baseline-once-581e2b0.yml)，
不修改、不重跑原来的 `ordinary-data-native-once.yml`。
[GitHub 手动触发前置条件](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)

只有维护人审过后一次性显式选择运行，才把初始候选提交标题改为
`Run native-profile installer baseline once`。必须保留唯一父提交
`581e2b0367d775a59c0bf69dca5687b08ffe8c20`，且将**该一个提交**推到
`timi233/dottttt` 的 `feat/dot-benchmark`。不要和其他产品修改合并推送。
YAML 在申请托管机前核对仓库、分支、事件、旧提交、新 SHA、提交标题前缀与首次尝试；
脚本再验证真实 push event、精确标题、一次提交、同一检出 HEAD、唯一父提交、干净工作区和
四个精确变更文件。普通评审提交标题不会启动；双提交、force、重跑、以后推进的提交与
手动 dispatch 都不会过门。该限制假设分支正常向前推进；不得把分支倒回专门重放。

前检在安装器构建前运行，只检查原生 KnownFolder、固定 NTFS、默认目标与端口是否清空，
以及专属 Windows Server 2025 x64 的当前管理员交互上下文。Hosted runner 是否给该任务
可用的非零桌面 Session 尚未验证；若是 Session 0、找不到窗口、权限或 Profile 不明，
报告阻塞，不以改 token、改环境、换用户、启动服务或采用历史烟测代替。没有现成 Inno
编译器就停；构建沿用原 CI 的 PyInstaller 固定版本。工件由同提交构建并独立记录 SHA-256；
脚本在实际安装前再验一次文件和临时机器状态，无上传、无外部业务端点、无模型调用。

[验证脚本](../../windows/native_profile_installer_baseline.py) 保留安装文件原生只读共享
句柄直至默认 Inno 退出，剔除下游进程的凭据和应用覆盖变量。它不会变换本机登录用户；
它在内存中核对自身、安装器外层进程和两个实际 EXE 的 SID、会话和提升状态，不打印这些值。
只读取默认 Start Menu 链接，直接启动其精确、无参数目标以便拥有 PID；不声称实际菜单点击、
所有 Inno 子进程或卸载已验证。验证只创建一条无模型的合成会话，关闭本次窗口并核对原端口释放，
然后普通重启以确认同一会话。不自行删除 Profile，由独立 VM 回收。成功只记
`native_profile_installer_baseline`，标准用户、私有托管、手机和发布四项仍为 false。
本改动不自行推送或触发；托管结果尚未取得。

## 第二步：真正非提权 Windows 客户端的替代路径

首选已经可用的一次性 Windows 11 x64 云端测试桌面或预置快照：标准 QA 用户已进入交互会话，现有授权自动化可以控制；不用添加用户、获取密码、切换真实账号或改全局配置。可用性不明就停，不能让真人电脑充当实验下一站。用既有 [只读客户端前检](README.md) 对候选摘要、默认路径、会话、未提升令牌和系统类型要求全绿，再按上一节同一实际安装入口执行。发布前还需独立证明写入前持有与后台有序停止，不能从安装后 ACL 反推。

若**已启用**的 Windows Sandbox 可由授权机器使用，Microsoft 支持每次启动一个新的可丢弃来宾，并可在 `.wsb` 关闭网络、剪贴板、只读挂载本次工件；仅作第二隔离验证场地，不能先假定默认来宾用户通过标准用户令牌检查。不为本任务启用宿主 Windows 功能，也不把它假设成标准 GitHub Windows runner 的现成功能。[Microsoft Sandbox 概述](https://learn.microsoft.com/en-us/windows/security/threat-protection/windows-sandbox/windows-sandbox-overview)；[Microsoft 隔离配置](https://learn.microsoft.com/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file)。

只允许运行记录枚举 `blocked_profile_mismatch`、`blocked_existing_target`、`blocked_target_client_or_token`、`native_profile_installer_baseline` 或经过另审验收的目标环境结果，附提交、安装摘要和脱敏阶段。没有验证前默认 `not_run`，不凭 runner 总览或窗口标题宣布完成。

## 首次托管结果与脱敏诊断

[一次性运行](https://github.com/timi233/dottttt/actions/runs/50670602012)
（`b0427e97d26113376c78e60862abe3e7f4197544`）通过真实原生 Profile／交互会话预检，
并完成同提交安装器构建及摘要 staging。随后只报告 `blocked_native_baseline`。
日志没有安装完成、快捷方式、窗口、回环服务、退出或恢复会话的证据；约 25 秒的间隔
不能判定停在哪一步，也不能将该次运行计作安装通过。

诊断脚本输出固定的 `native_baseline_phase`：进入安装器启动、进程身份、等待或装后前检，
然后依次进入默认路径／用户级注册／快捷方式，首次与重启分别记窗口、唯一回环服务、
线程核对、退出以及端口清空。**进入阶段不代表该阶段通过。** 失败记录保留该阶段和
固定错误类别；必要时进一步单列本次拥有进程的强制收尾，不把它算成自然退出，
收尾失败时同时保留较早错误的类别。没有路径、SID、子进程输出、请求/响应正文或原始异常。
现有接受条件、端口、各等待时限、外部依赖和成功定义均不变。

既有一次性工作流保留原文件和原候选锁，不能用于诊断提交。若另获批准再试，须评审一份
全新的单次任务，锁审核时最新的准确父提交、单一 opt-in 提交、首个 attempt、仅新增工作流
及审过的源文件哈希，同一真实可丢弃 Profile 和同 SHA 安装器；不要复用旧运行、放宽护栏、
触碰现实用户设备或从诊断改动推断产品私有工作区已就绪。

### 一次性定位复核（候选，不复用历史入口）

独立入口 [`native-profile-stages-once-4dd614a.yml`](../../.github/workflows/native-profile-stages-once-4dd614a.yml) 只负责定位首次
原生 Profile 验收的阻塞阶段，成功判据未变。唯一父提交为 `4dd614a931ec9c8690bbef8245ebbe6e6d450e47`；
维护人核对候选后，只有以 `Run native-profile installer stage diagnosis once` 作精确标题、
把这一个提交正常向前推至 `feat/dot-benchmark` 时，才允许首个 attempt 执行
`native_profile_installer_stage_diagnosis`。普通评审标题仅保留候选；若分支已前进就停，不倒回，
不改旧任务，不自动重试。精确白名单仅含新工作流、入口绑定、绑定回归和本说明，
工作流另钉住这三个非工作流文件的 Git blob。继续使用一台独立的 `windows-2025`
云端 VM 及其原生 Profile、现有固定构建步骤和同提交安装器；不签名、不上传、不发布。
唯一对照是本机回环上的一条合成会话，不新增接口、不使用凭据、真实模型或任何用户设备。
阶段、错误分类与收尾仍按前节脱敏输出；无论结果如何，都不代替标准用户、私有托管、手机或发布验收。

原首次运行的工作流与其所钉的精确脚本、测试及文档仍可在
[`b0427e97d26113376c78e60862abe3e7f4197544`](https://github.com/timi233/dottttt/tree/b0427e97d26113376c78e60862abe3e7f4197544)
只读核对。现在的入口绑定和脚本不再匹配旧作业的源文件钉扎；不重跑历史作业。

### 快捷方式阶段定位与只读替代检查

[定位复核运行](https://github.com/timi233/dottttt/actions/runs/50676939100/job/156373569019)
（`892af20a83d2dfcff14da0318bb095c097d9602f`）进入 `shortcut` 后报 `timeout`。
此前安装器已正常退出，默认程序文件和当前 Profile 的用户级注册已核对；尚未进入
`initial_launch`。现场只定位到原先 PowerShell / WScript 子进程整体受 20 秒限制的步骤，
不能判断是脚本宿主启动还是对象读取阻塞，也不能算已启动 EXE。

测试候选只替换该子进程。沿用真实原生 Profile、现有路径检查和 20 秒时限；
子进程在同一 Profile 中自行定位固定的 `Dottttt.lnk` 与 `Dottttt.exe`，
不接受目标参数，不扩展或使用快捷方式返回的路径。以
[IPersistFile::Load](https://learn.microsoft.com/windows/win32/api/objidl/nf-objidl-ipersistfile-load)
只读取得数据，读取
[IShellLinkW 原始目标](https://learn.microsoft.com/windows/win32/api/shobjidl_core/nf-shobjidl_core-ishelllinkw-getpath)
和[参数](https://learn.microsoft.com/windows/win32/api/shobjidl_core/nf-shobjidl_core-ishelllinkw-getarguments)；
只接受与预定目标逐字相同且参数为空。不调用 Resolve、ShellExecute 或保存，退出只给固定状态码。
只有检查成功才允许随后验证独立选定的普通 EXE；不声称点击了开始菜单或通过 Windows 原生验收。

可在已审查的 Windows 测试节点独立运行
`python -B -m unittest -v windows.test_read_default_shortcut.NativeShortcut`。
它只在新建临时目录内生成合成链接，测试空参正确目标、非空参及不同本机目标，并核对原文件未改；
不触碰默认安装目录，不启动任何目标。两个历史一次性工作流保持不变且不重跑。

### 修复后的一次性正式对照（本候选不调度）

[Windows 源码回归](https://github.com/timi233/dottttt/actions/runs/50680074395) 在
`b2eccfadb056d0ded01a34e268a1fd2849e341ac` 通过两项原生合成快捷方式检查，仍不是默认安装器
生成的实物链接或普通 EXE 重启的证据。若维护人评审同意，再使用全新
[`native-profile-shortcut-once-b2eccfa.yml`](../../.github/workflows/native-profile-shortcut-once-b2eccfa.yml)，专用任务为
`native_profile_installer_after_shortcut`。仍限唯一父提交 `b2eccfadb056d0ded01a34e268a1fd2849e341ac`，只将以
`Run native-profile installer after shortcut fix once` 为精确标题的那一个正常向前提交推至 `feat/dot-benchmark`，只接受
首个 attempt。候选的普通评审标题不会运行；分支若已前进就停止，不倒回或重跑旧路径。

仅新增入口及其准入绑定、测试与本说明。真读器和它的原生/便携测试保持父提交字节，
不得作为此推送的变更；新任务另行钉住两者和原来三份审过的文件。在同一全新
`windows-2025` 托管测试 Profile 完成原生预检、同提交构建和原来的正式安装验证，
不加调用、不改原验收、超时、依赖、环境或授权；一条合成会话仍须在干净退出后由
第二次普通 EXE 启动找回。以前两次工作流与归档执行所使用的源文件仅供查证。
通过也只代表托管 Server 原生 Profile 对照，不代表 Windows 11 标准用户、私有工作区、
真实手机或发布验收。

### 安装和首启已观察到，退出后的端口证据仍需补齐

[修复快捷方式后的正式对照](https://github.com/timi233/dottttt/actions/runs/50682917894/job/156392357865)
（`191bbb6d08168274561f4f5322ec99f802c4abaa`）通过真实 Profile 预检、同提交构建、
默认安装与只读快捷方式核对；快捷方式阶段到下一阶段约 0.42 秒。
进入 `initial_drain` 说明普通 EXE 窗口、信任范围内的唯一回环监听、离线合成会话创建、
以及拥有的进程按原 25 秒上限等待后返回 0 都已经执行通过。此后立即报
`blocked_listener_drain`，**没有**进入第二次启动，也没有恢复会话的证据。
旧判断把重叠的所有 TCP 行都当成冲突，没有保存状态或拥有者类别；仅凭该日志不能断定是
实际监听、仍活跃的套接字、`TIME_WAIT`，还是（即使仅有历史连接）真实的绑定冲突。

新的验收证据只在同一个已拥有的进程退出后使用。之前的安装与初次启动端口判定不变。
退出与重启之前重新读 IPv4、IPv6 的
[拥有者 TCP 快照](https://learn.microsoft.com/windows/win32/api/iphlpapi/nf-iphlpapi-getextendedtcptable)；
活跃、监听、非本次共享范围、未知或缺失证据时停止。唯一可进一步核查的重叠行是精确
IPv4 本机回环连接的 [`TIME_WAIT`](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-rrasm/882bec9c-2fb6-4acd-a9b6-dabcab1ac0d6)，
且记录 PID 为刚退出的子进程或 0（不把 0 当成所有权证明）。
无重叠行或仅有上述行都仍必须实际用产品相同的 IPv4 数字回环地址和
[`SO_EXCLUSIVEADDRUSE`](https://learn.microsoft.com/windows/win32/winsock/using-so-reuseaddr-and-so-exclusiveaddruse)
成功独占绑定一次并立刻关闭；不发送、不接收、不监听、不调整端口或套接字重用。
绑定失败就停止，不睡眠、不等待状态消失或重试绑定。日志只写固定类别，既不输出 PID/地址/异常，
也不把瞬时成功当成第二次 EXE 启动；第二次启动的进程、真监听和相同会话仍须单独通过。

可在独立 Windows 节点执行
`python -B -m unittest -v windows.test_native_profile_listener_drain.NativeDrain`。
它用系统分配的本机临时端口核对真实监听拒绝、关闭后实际独占重绑，保留实际退出子进程证据，
不启动安装器或产品。便携测试验证合成 `TIME_WAIT` 与活跃/未知/缺失行的分流；
这些都不是已取得的 Windows 普通重启结果。不改或重跑已有一次性工作流。

### 退出证据修正后的完整对照（仅一次；本候选不调度）

[Windows 原生合成回归](https://github.com/timi233/dottttt/actions/runs/50686287812)
（`243b668b70ef7caed5c27d67ef38c6f58ddbcce3`）通过真实 WinSock 监听冲突和独占重绑测试，
尚不是默认安装版的第二次启动。只在维护人审阅并选择运行时，启用新的
[`native-profile-drain-once-243b668.yml`](../../.github/workflows/native-profile-drain-once-243b668.yml) 和任务
`native_profile_installer_after_drain`：唯一父提交固定为 `243b668b70ef7caed5c27d67ef38c6f58ddbcce3`，
以 `Run native-profile installer after listener drain fix once` 为精确标题，只把这一个提交正常向前推至 `feat/dot-benchmark`，
只接受首个 attempt。普通评审提交不会运行；分支前进、并步推送、强推、重跑、手动执行
均不参与，不回拨已推进的分支。

除新工作流、入口绑定、它的回归和本说明外，不允许其它文件变更。七份钉住的源文件
包括原来的入口、回归和本说明，以及在父提交已验过的读链接和端口核查两个实现及相应测试。
仍使用一台新 Windows Server 原生测试 Profile；构建、真实默认安装、窗口检查、首启前碰撞检查、
监听条件、两次干净退出、原会话标识和所有时限不变。第二次普通启动必须在同一原生 Profile
读回该合成会话的同一个内部标识，不能用同名、新会话、端口可绑定或单独原生测试替代。
若未能取得这项证据，记录具体阻塞，不自动重试或继续堆叠相同作业。即使通过也只代表
这项托管 Server 对照，不代表 Windows 11 标准用户、真实手机、私有工作区或发布通过。
