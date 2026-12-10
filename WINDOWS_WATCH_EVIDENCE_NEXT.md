# Windows 快照关注：托管 runner 可行性证据增量

对象：`feat/dot-benchmark@48c6fae`。保留现有 `WINDOWS_FILE_WATCH_GATE.md`、Windows 禁用回归和原安装验收流程，不修改产品、不推送。这次单独提供一个待接入的诊断工作流，不改已有工作流。

**当前决策：产品仍 NO-GO；只允许下一轮单独验证一次受限令牌探针。** 现有 `installed_app` 已明确使用 `windows-2025`，有 Python 3.12；Windows Server 2025 的发布基线是 [OS build 26100](https://learn.microsoft.com/en-us/windows-server/get-started/windows-server-release-info)。[标准 Windows 托管 runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges) 默认管理员、UAC 关闭，不能直接按现有测试进程推断普通访问控制。独立诊断作业是为验证这一点准备的，不能视为 Windows 客户端验收。

## 第一个新证据：同一 SID 的受限令牌，不是另一个 Windows 用户

附带 `windows_watch_restricted_token_probe.py` 只用于可丢弃的托管 Windows Server 2025 x64 机器。其父进程只在已验证的托管 `RUNNER_TEMP` 新建随机命名的合成目录与两个空文件。它只认可当前仓库、分支和诊断工作流的托管环境，要求直接固定 NTFS 盘符，拒绝非规范路径、SUBST、祖先 reparse 和句柄转向；探针持有已核验目录句柄。创建时给合成目录和文件附加受保护 DACL：目录和其中一个文件只许可当前用户，另一个文件只许可管理员组。父进程必须能打开两个文件并申请数据读访问权。**不读正文**；只打开和关闭测试句柄。

父进程用 [CreateRestrictedToken](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-createrestrictedtoken) 将管理员 SID 置于 deny-only、移除特权（最多保留 `SeChangeNotifyPrivilege`），降低到 medium integrity，然后用 [CreateProcessAsUserW](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw) 启动独立 Python 子进程。向子进程传入干净环境和测试目录，不继承句柄，不创建用户，不登录或更改系统策略。

| 验证点 | 有效的正／负对照及结果 |
| --- | --- |
| 真正的受限子进程 | 子进程复核实际 TokenUser 和父进程相同、medium integrity、TokenElevation 为 0，管理员不参与 allow，且无备份、恢复、夺取所有权等额外特权。若失败，停止。 |
| 数据权限的差异 | 父进程能打开两份合成空文件的 `FILE_READ_DATA` 句柄；同 SID 的受限子进程仍能打开 owner-only 文件，必须对 admin-only 文件收到访问拒绝。文件丢失、共享错误或父进程也拒绝都不算通过。微软 [Mandatory Integrity Control](https://learn.microsoft.com/en-us/windows/win32/secauthz/mandatory-integrity-control) 说明创建者可能给对象带来 high integrity，但系统默认仅禁止向上写（NO_WRITE_UP），不会仅因 medium token 而拒绝读；本探针在两个对照中均只请求读权限，不修改 mandatory label。若托管继承带来额外限制，正对照失败即 NO-GO，不放宽标签或 ACL。 |
| 进程创建失败 | 常见错误 1314 代表现有 runner 未满足启动所需权限。例如系统可能要求父进程有 `SeIncreaseQuotaPrivilege`；限制版调用者主令牌并不总能绕开所有前提。失败只报告 NO-GO，不用管理员子进程替代、不授新特权、不用额外凭据，不改 runner 配置。 |

单独的 `.github/workflows/windows-watch-preflight.yml` 只在 `feat/dot-benchmark` 推送修改本诊断的 3 个确切路径时触发。标准 `windows-2025` runner 上，checkout 和 setup-python 固定到与飞书验收相同的提交 SHA；解释器沿用主 Windows 回归的 CPython 3.12 x64 选择器，不固定到具体补丁版本，实际版本以 setup-python 日志为准。只给内容读权限，不持久化 checkout 凭据，不传密钥，不配置缓存、不上传产物，不接受手动调度。该作业不得列入任何发布或合并必需检查。它会把非零结果显示为独立 NO-GO，不用后续命令吞掉失败。

[首次托管作业](https://github.com/timi233/dottttt/actions/runs/48464755601/job/148873832012) 因 Windows Server 2025 未找到 x64 的 3.12.16，在解释器准备阶段失败，探针没有执行。调整版本选择器只解决这一阶段的阻塞；必须等下一次同样受限的托管运行才知道令牌和 NTFS 对照的结果。

[第二次托管作业](https://github.com/timi233/dottttt/actions/runs/48465378420/job/148875929299) 成功准备了 CPython 3.12.10，但按 `PATH` 查找时同时命中正式解释器和 WindowsApps 别名，探针仍没有执行。现在只接受已固定的 setup-python 步骤提供的 [`python-path` 输出](https://github.com/actions/setup-python/blob/ece7cb06caefa5fff74198d8649806c4678c61a1/action.yml)：必须是单个、绝对、已存在的本地 `python.exe` 文件。值通过步骤环境传入，验证后清掉无关环境变量，再按该绝对路径启动。缺失或模糊就仅报告通用 NO-GO，不在 `PATH` 中寻找替代，也不打印解释器路径。

[第三次托管作业](https://github.com/timi233/dottttt/actions/runs/48466015628/job/148878119182) 启动父端并取得受限子进程句柄，但只收到未归类的终止状态。此轮未证明子端 Python 已进入诊断，令牌对照也未通过验收。[微软文档](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw#return-value)说明进程创建可在子进程初始化前返回。新版仅以保留退出状态回传诊断阶段；普通 0 不算通过。不识别的返回只说明未收到阶段，不能断定是 Python、依赖加载或异常退出。日志不打印原始退出码、路径、SID、标识或异常文本；任何失败维持 NO-GO。

[第四次托管作业](https://github.com/timi233/dottttt/actions/runs/48469222458/job/148888910090) 仍未收到子端诊断阶段。现在先用同一个受限令牌句柄、已验证的绝对解释器路径、相同的环境、工作目录和启动选项运行一个固定的 `-I -B -c` 退出对照。它不接收输入、不打开测试文件，只返回一个保留状态；未收到这个状态就报告启动对照失败、保持 NO-GO，不运行脚本子进程。若对照通过但脚本仍未报告阶段，只能说明该解释器能在相同条件下执行这条固定语句，不能证明脚本、标准库导入或任何 ACL 检查通过，也不推断具体根因。

工作流在限定的托管上下文按以下形式启动探针；这里的解释器指上一步已验证的绝对路径，不是按 `PATH` 重新解析：

```powershell
& $python -I -B tools/windows_watch_restricted_token_probe.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
```

程序不读真实文件、不触发 watcher、不运行 SQLite，不产生远程通信。涉及同一 SID 的校验只经子进程环境传输散列，不保存、不输出。清理只通过两个普通文件 CREATE_NEW 时返回、且仍匹配其标识的原始句柄删除本次新文件，绝不按名字回退、递归清理、删除未知对象或修复 ACL。CreateDirectoryW 不返回创建句柄，打开目录和创建目录之间不能证明还在同一个对象，因此持有的目录句柄不请求 DELETE 权限，探针永不删除目录。空目录或失败后留下的私有夹具交由一次性 VM 释放。通过只说明现有 runner 可以再承载「同一账户降权」的系统调用/ACL 证据。**不证明**另一个 SID 无法访问、不代表客户机配置、不证明 Windows 11，也不是 Watcher 可启用证据。请只记录仓库 commit、系统 build、NTFS、父子对照的布尔结果；不要输出 SID 或合成目录路径。固定启动对照的语法和模拟分支已在 Linux 检查，尚未在托管 Windows 执行。

## 受限令牌通过后，最小可证伪的路径矩阵

第二轮也只能在刚创建的合成私有根、使用通过上一关的子进程；先写测试，再实现测试专用、只返回标识与拒绝原因的句柄探针。使用 [NtCreateFile 的目录句柄相对命名](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntcreatefile)，每段只能是一个名字；用系统返回的 reparse 属性判断，不靠多段路径预查。测试中可以观察元数据标识，不能读取内容或改真实文件。

| 关口 | 最小区分性样本 | 何时判失败 |
| --- | --- | --- |
| 选中快照确实可用 | 纯普通目录链，owner-only 受保护根和单链接、大小合法的 `plan.txt`；同一目录的第二份合成文件标识不同。验证读取器只拿到选定目录相对句柄、正确卷与文件 ID。 | 合法正对照打不开；选错文件；使用绝对路径重开替代已验句柄。 |
| 祖先与末级 reparse | 用同一个正对照句柄链，对比末级 junction/symlink、以及中间一级 junction。它们指向同一合成区内的诱饵，标识与正常对象不同。分别要求「原生拒绝」或「看到 reparse 对象自身、后续未遍历」。 | 返回或探查诱饵对象身份后才宣布拒绝；把合法目录也一律拒绝；无法构造样本却计为成功。 |
| 个体 ACL 变化 | 先通过 owner-only，再只对同一个对象加 Everyone allow，确认底层同样可获得 READ_CONTROL，但探针必须拒绝。分别放松私有根、以及保持根私有却放松快照；NULL/缺失 DACL 另在临时夹具证明拒绝。 | 仅核对用户名、可打开文件或路径前缀即允许；自动修复错误 ACL；无法验证真实 ACL 却回退成通过。 |
| 句柄稳定与换位 | 保留已核验目录/文件句柄，同步触发目录改名及旧路径替换；另验证同名文件更换。临时副本的 ID 不同。允许系统拒绝改名，与「改名发生后不接受任一过时样本」两种安全结果。 | 对象被换后仍接受读前快照，或重新按旧路径取到替换文件并错误认可。 |
| 硬链接与大小上限 | 对已通过的私有普通文件再建一个同卷硬链接，要求 `NumberOfLinks` 从 1 变 2 时拒绝；删掉链接后正对照恢复。大小为 128 KiB 可尝试确认，128 KiB + 1 必须在任何内容句柄读取前拒绝。 | 因 ACL 同属所有者而误放行硬链接；拒绝结论出现在访问正文之后。 |
| 不触网的名称筛查 | ADS、非标准规范名、UNC/映射路径或设备语法不得触发底层打开或网络解析。用假的目标加 I/O 计数断言为 0，不访问真实 SMB 服务器，不调整盘符。若主机提供 8.3 别名，末级句柄规范名不得错误接纳别名。 | 仅依赖打开失败来判断不支持 UNC；别名意外被接受；未证明真实别名的场景不能计为完整通过。 |

任一正对照不通过或必需负夹具无法构造，结果都是证据不足，不允许启用。Server 2025 本轮实验不需要额外安装；若令牌或 NTFS 测试步骤不能由现有 runner 提供，保持禁用。微软的 [句柄文件 ID](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)、[链接数与大小](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_standard_info)、[同句柄安全描述符](https://learn.microsoft.com/en-us/windows/win32/api/aclapi/nf-aclapi-getsecurityinfo) 可直接对照以上观测。

## 独立的不同 SID 关口（本轮不做）

后续若已另获授权且有**现成**、可丢弃、拥有两个标准测试身份的托管 Windows 场地，才能确认不同用户边界：A 的私有合成目录及文件，A 正向通过，B 能访问明确共享的负控文件，却不能打开私有根/快照或替换其绑定目标；再对 A、B 分别验证拥有者不一致的拒绝。不能把同 SID 令牌回归代替这个关口；这次不建测试用户、不碰用户电脑，不新增付费资源。
