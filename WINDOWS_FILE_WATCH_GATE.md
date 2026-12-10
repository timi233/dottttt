# Windows 单文件快照关注：维持关闭，先过原生门槛

适用基线：`timi233/dottttt` 的 `feat/dot-benchmark`，提交 `490619d87487f5f63a4fc4d178991d0731537e12`。**不要启用 Windows 上的文件关注。** 本文给出 Windows 方案的最小验证步骤，不新增读取器、不修改运行入口、不接触用户设备或真实文件。已有 Linux 行为不变。

## 已验证与未验证

- [该提交的 Windows Server 2025 托管回归](https://github.com/timi233/dottttt/actions/runs/48454896065/job/148840279413) 中，现有的 `test_unsupported_platform_is_inert` 和 `test_non_linux_opt_in_fails_before_binding_or_opening_database` 均通过；16 项 Linux 快照核心用例明确跳过。这证明 **关着时不进入读取流程**，不证明 Windows 上可以安全读取。该日志另有一条既有飞书端口冲突用例失败、PowerShell 却把作业标绿的问题，请以用例输出而非绿色徽标为准。这与本模块保持禁用的结论不冲突。
- 当前可执行环境为 Linux。未在 Windows 上运行新的句柄读取器或改变工作流，未测试 Windows 11 客户端体验。GitHub 托管 Windows 默认以管理员运行且禁用了 UAC；管理员 RTM 行为并不能证明普通账户的权限边界。见 [GitHub 托管 runner 权限](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)。
- 附带的 `test_file_watch_windows_gate.py` 是禁用门槛回归，不是支持代码。本地 Linux 可执行模拟门槛用例；其中真实平台用例只在 Windows 运行。不得将任何已通过的禁用门槛用例统计为 Windows 功能验收。

## 为何不能用路径检查代替原生方案

| 缺口 | 安全要求 |
| --- | --- |
| 祖先 junction/reparse | `CreateFileW(FILE_FLAG_OPEN_REPARSE_POINT)` 适于检查被打开的 reparse 对象，不宜据此推断整条多段路径都不会穿越。不要先 `is_symlink` / `resolve` 再按原始字符串打开，也不要把事后规范化当作事前管控。新 API `CreateFile3` 的禁止路径重定向标记可作额外防护，但该 API 最低为 Windows 11 24H2 或 Windows Server 2025，且不解决 ACL、卷与 SQLite 文件。见 [CreateFileW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew)、[CreateFile3](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfile3)、[重定向标记](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/ns-fileapi-createfile3_extended_parameters)。 |
| 句柄相对打开 | 微软的 [NtCreateFile 文档](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntcreatefile) 明确支持用 `RootDirectory` 打开相对名称；[OBJECT_ATTRIBUTES 文档](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/wudfwdm/ns-wudfwdm-_object_attributes) 记录了 `OBJ_DONT_REPARSE`，但用户态函数页的 `Attributes` 说明没有列出它，且一些目录选项不能随意拼用。可尝试句柄持有期间**逐段**只打开一个最终名称、每段检查标签并拒绝所有 reparse。不能把未实测的标志组合或成功的单个系统版本外推到其他平台。 |
| 本地卷与别名 | 先以纯字符串拒绝 UNC、设备命名空间、盘符相对路径、ADS、点段、重尾点/空格及不合规快照名；选已批准的直连固定本地 NTFS 卷。拒绝重新映射盘符、SUBST、远程卷、挂载点、云占位文件，不能仅靠盘符或 `GetDriveTypeW`。核对真实根和逐段句柄的卷标识、原生路径及精确长名称，拒绝 8.3 和大小写别名。见 [命名规则](https://learn.microsoft.com/en-us/windows/win32/fileio/naming-a-file)、[真实卷信息](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumeinformationbyhandlew)、[句柄路径](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfinalpathnamebyhandlew)。 |
| 所有者与 DACL | `st_mode` 和目录名前缀不是 Windows 隐私检查。用同一已验证句柄读取安全描述符，核对实际进程 token 的用户 SID 是所有者。第一版只接受明确受保护、非空的 DACL，允许 ACE 的受托者仅为该 SID；其他 SID、缺失/NULL DACL、未知 ACE、自动改权限、提权或备份特权均拒绝。新建专用文件夹只能由用户显式操作，在创建时附带私有 ACL；不要修复或接管已存在文件。若默认资源管理器复制无法继承出合格 ACL，先保持不可用，另验收一个显式私有快照导入流程；不要为易用性扩大访问范围。见 [GetSecurityInfo](https://learn.microsoft.com/en-us/windows/win32/api/aclapi/nf-aclapi-getsecurityinfo)、[安全描述符控制位](https://learn.microsoft.com/en-us/windows/win32/secauthz/security-descriptor-control)。 |
| 稳定版本与本机状态 | 只读已通过验证的，同一文件/卷标识的非目录、单链接、默认数据流，不超 128 KiB。读取前后比对文件标识、链接数、大小、最后写入/变更时间和绑定目录，仍要求两次稳定观察及撤销 CAS。Windows 下不能把 SQLite 文件和 `-wal/-shm/-journal` 的路径打开假定为已有 Linux 保护；优先复用应用已可信打开的状态连接，或独立证明它与同一私有根绑定。不要在安全边界未证实前接上 Workbench。见 [句柄的文件标识](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_info)、[链接数和大小](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_standard_info)、[变更时间](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_basic_info)。 |

## 最小下一步：只做元数据探针，不开启关注

1. 把探针独立于应用及 SQLite，固定只接受该进程刚创建的合成临时目录。限定已验证 Windows Server 2025 的本地 NTFS。使一份普通、正确 ACL 的合成文件能通过身份判断作为正对照；探针只输出通过/拒绝和原因分类，不读正文。
2. 首先验证一项原生能力：在持有已验证的父目录句柄时，逐段打开相对单一名称，普通子目录返回该对象，最终 junction/symlink 一律拒绝且未解析到目标。用同一 API 覆盖目标一级的普通对象与同级别的 junction 负样本，并验证上游任意一级 junction、末级别名、尝试替换目录、已重命名父目录句柄等情形。若平台行为无法证实，停止，不使用基于路径的后备方式。
3. 第二关只做 ACL、固定本地卷、标识和大小验证。合成负样本至少覆盖共享/继承 ACL、错误所有人、NULL DACL、硬链接和不一致标识、设备或 ADS 语法、UNC/SUBST/映射盘、云占位/离线路径。无需真实 SMB：用纯路径与驱动器分类的负样本，证明拒绝发生在任何打开或网络解析前。若某个负样本因 runner 无法构造，被跳过不等于通过；记录为门槛缺口。
4. 探针在授权的托管 runner 上单独执行，校验真正的非管理员测试 token、NTFS 和系统版本，禁止新装软件或启用提权；使用默认已安装的 Python 及系统 DLL。可使用已有非提升账户或经过验证的受限 token；若现有 runner 无法提供则保持关闭。测试进程非零须让作业失败，不能被后续成功命令盖过。保留提交 SHA、OS build、文件系统、非提升证据、逐条通过/拒绝以及零跳过。仅 Server 2025 通过就只构成该 Server 版本证据；Windows 11 客户端需独立托管虚拟机验收，不能拿用户电脑补测试。
5. 元数据关全部通过后，才在单独变更中加实际读取及 SQLite，验证并发替换/撤销、重启去重、静默基线与回执不含内容。最后才讨论启用开关和 UI。到那之前，当前 `FileWatch` Windows 拒绝必须保持为第一道检查。

未经明确授权，不发布探针工作流、不创建测试账户、不注册或购买 runner。
