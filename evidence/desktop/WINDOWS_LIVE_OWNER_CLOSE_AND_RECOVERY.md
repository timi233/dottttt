# Windows 关闭窗口、返回助手与完全退出

## 先用现有产品路径：不退出原进程

**建议：关闭主窗口时保留原进程和可见的「本机服务」窗口，从「返回助手」回到原界面。**
「退出本机服务」才是真正退出。不要另起守护进程、系统服务、开机项或账号。这里延续的是
原本的所有者，不是重新授权第二个进程接管数据库。

- [`windows_launcher.run_gui`](../../windows_launcher.py) 的主窗口关闭回调
  `show_control` 隐藏原 Tk 主窗口并显示服务窗口；`show_desktop` 双向恢复原窗口和输入焦点。
  它们在同一进程、同一窗口对象上运行，不扫描端口、不打开第二套数据库、不重建会话。
  继续使用 Windows 已登录用户的交互桌面；不把这种同进程回调误称为新进程认证。Windows 的
  交互窗口站属于各自的登录会话，注销会撤掉该交互环境。[Microsoft：交互窗口站与桌面](https://learn.microsoft.com/en-us/windows/win32/winstation/window-station-and-desktop-creation)、[登录会话与窗口站生命周期](https://learn.microsoft.com/en-us/windows/win32/termserv/terminal-services-sessions)。
- **普通安装版**继续走现有 `main → Backend → run_gui`。有效的普通用户数据库仍可按原流程
  使用。它不是受保护的冷启动。端口已占用时，仍提示返回原服务窗口；不能按端口、窗口标题
  或 PID 把另一个进程当成自己的服务。现有普通启动会初始化数据库，不能当成只读恢复操作。
- **受保护的新库候选**才用
  [`WindowsFreshOrdinaryRuntime(confirmed=True).start()`](../../windows_ordinary_owned_runtime.py)
  的准确端口和 `signal`，传入 `run_gui(port, root=..., _ordinary_shutdown=runtime.signal)`。
  由原所有者保有同一套 NTFS 持有句柄和 SQLite 租约。启动等待不放在 Tk 定时回调里；只在
  所有者确认退出后关闭窗口，不强制结束仍在处理的操作。这是已有的源码接口，未接入普通
  安装版。受保护的文件句柄**不**给普通回环 HTTP 新增登录认证，也不证明隔离同机其他客户端。

### 为什么不做第二进程自动唤回

已经有可调用的 Windows 隔离证据：
[`evidence.mobile.windows_fixed_child_lifecycle._Win(opt_in=True).suspended(...)`](../mobile/windows_fixed_child_lifecycle.py)
只允许活着的父进程创建并确认**固定的测试子进程**，用限定的继承句柄交换固定记录。
[现有验收范围](../mobile/WINDOWS_INHERITED_CONTROL_ACCEPTANCE.md)不覆盖任意快捷方式启动的
新进程、已安装客户端、数据库接管或开机恢复。把临时句柄方案拿来接正在运行的助手，
会变成另一项 IPC 和启动控制改造，不是本轮最低成本路径。系统确实提供
[Windows App SDK 实例激活转交](https://learn.microsoft.com/en-us/windows/apps/windows-app-sdk/applifecycle/applifecycle-instancing)
或[带访问控制的命名管道](https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights)，
现有 Inno/Python 启动器没有这些经过核对的入口。只有将来明确要求再次点开始菜单也唤回时，
再评审「仅显示活窗口」的激活转交；这不能携带数据库路径、会话、手机操作或权限。

手机配对仍由独立的可信桌面入口和显式会话授权管理。`run_gui` 的受保护退出参数不能与
`mobile_owner`、`desktop_outbound_owner` 或普通手机检查一起启用。普通收起流程现有的
关闭设置窗口、撤下出站控制行为照旧；「返回助手」不续期、不恢复已撤销的手机权利。
不把同进程返回验收当成真机或配对证据。

## 完全退出、注销或重启后的恢复

没有存活的所有者，就没有上一轮的持有句柄和可信的预期文件身份。不能凭当前账号、
匹配路径、此刻的文件 ACL 或不忙的 SQLite 租约，把现在看到的文件自动当作原工作区。
[原生同生命周期验收](https://github.com/timi233/dottttt/actions/runs/50699141664/job/156443717166)
与[普通安装两次启动](https://github.com/timi233/dottttt/actions/runs/50689272780/job/156412490161)
是两种不同的证据。前者不认证下一进程；后者证明正常使用，不证明受保护的身份延续。

| 路径 | 取舍 |
| --- | --- |
| 原位打开并当作受保护重启 | 不做：目前没有独立的持久身份依据和可调用的受保护开启接口；也不能回落到会写入原库的普通启动。 |
| 只读查看当前数据 | 已有 [`inspect_current_windows_private_workspace`](../../windows_current_private_inspection.py) 只接受独立的私有槽、配对标记和符合要求的主库／租约格式，不支持普通 `Dottttt/data` 或任意备份。保留为参考，不拿它冒充普通库恢复。已有任务 Markdown 导出也不是整个工作区备份。 |
| 用户明确选择已知完整备份，恢复到新的工作区 | **如果以后要做，优先这一条。** 先仅检查所选来源，另一步明确确认新目标；不得改或覆盖原库、ACL、锁文件及日志。它是从选定备份恢复，不认证原工作区的身份。目前没有可用的普通完整备份导入路径，本轮不实现、不自动读取。 |

在新模式无法证明保护时，产品应如实提示「无法核实上次受保护的工作区，原文件未改动」。
普通版本中已可用的数据不搬家、不重新标记、不禁用其既有正常入口。

## 怎么验收

1. **活着的所有者 / 返回窗口。** 只用合成工作区，通过真实 HTTP 创建两条同名会话，并在
   原 ID 留一条未发送草稿。触发真实主窗口关闭，再从可见服务窗口点「返回助手」。比较
   原窗口、选中的 ID、草稿、监听器及租约；不新建任务、不换库、不重复发送。随后显式退出，
   用已有 [`test_ordinary_shutdown_review.py`](../../test_ordinary_shutdown_review.py)
   与 [`test_fresh_ordinary_shutdown_review.py`](../../test_fresh_ordinary_shutdown_review.py)
   保留「等待已接收操作，只有所有者确认才退出」的真实 GUI 和 SQLite 检查。
2. **独立冷进程。** 在合成工作区完整退出后，受保护的只创建入口拒绝已有目录且不进入 SQLite；
   原文件与原 ID 和同名对照都保持原样。另跑普通安装恢复对照，确认既有正常入口不受影响。
   没有新恢复功能时，不能把拒绝之后的只读测试或普通打开计成保护通过。
3. **以后才验备份方案。** 原资料全程只读，取消、来源异常或目标已存在均不写入。经明确确认后
   仅新目标产生内容；核对原 ID 和同名对照、原文件和 ACL 不动、无手机端口、配对或模型执行。
   这些是未来验收条件，不是当前功能。

在 `5d8a91b` 的隔离 Linux/Xorg 临时测试中，实际走了上述「关闭 → 返回」路径：原窗口、
原 ID、草稿、服务实例、端口和持有的租约均保持，随后干净退出。现有 GUI/退出相邻回归
20 项通过。该测试使用 Windows 原生文件保护的替代对象，不证明 Windows 客户端、
非管理员实际安装、开始菜单转交或受保护恢复。
