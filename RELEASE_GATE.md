# Personal Agent 发布前验收清单

目标是个人助理，而不是聊天模块合集。使用同一个测试用户、同一个本机数据目录和同一项待办，尽量沿真实使用路径验收。不要把过了某个测试等同已对标完成。以下都是人为构造的测试数据。

## R85 实际托管验收：首次建会话超时与 Aqua 选择器

精确提交 [88735d1](https://github.com/timi233/dottttt/commit/88735d104843e840e007825199e100cd95024b11) 私有 Xorg 全量 2656 项、2452 通过、204 条条件跳过、0 失败；独立非管理员私网原生 51/51。这里分开记录实际托管验收，不能用上述本地数据覆盖托管失败。

- [Windows 安装版](https://github.com/timi233/dottttt/actions/runs/52139999403/job/161226474533)：R84 的两项新标签页失败此次未再出现，手机端授权、续聊、附件上传/原文、结果与手机就绪组通过。但普通键盘组的 `test_unconfirmed_first_turn_keeps_draft_without_replay` 等待首次建会话收据超过原 5 秒门槛。实际服务在 2359ms 进入创建，2578ms 完成 INSERT 后仍在 SQLite COMMIT；5 秒失败采样时已耗 4781ms，之后实际 COMMIT 返回耗时 8172ms，尚未启动 turn，不是已经证明的 turn 丢失。页面显示等待建会话，未显示已保存气泡。尚不能判定平台延迟根因，也不能放宽原门槛。独立源码旧首写候选仍因 `assistant_store.py` 与审查基线不一致而拒绝执行。
- [macOS 安装与源码归档](https://github.com/timi233/dottttt/actions/runs/52139999457/job/161226474211)：实际 Apple Silicon 可见 Aqua 安装版三个进程生命周期、同会话消息与端口保护通过；整包内容运行前后 SHA-256 `6f43cacd0c5c352cc6970c3e24b6964df960b6b140eab2cee74a9fb750936db9` 不变。已持 FD 读与经审查写入/取消独立源码用例 4/4（12.324 秒）通过。之后真正目录选择器候选返回 `NO-GO: Aqua modal witness unavailable (rc=22, posted=0)`，未观察到可核验的本地模态事件目标或键盘提交；没有选中路径、取消回执或获取 FD 的证据。不能用强制 URL、全局输入、无障碍权限或伪造事件代替真实选择。目录候选并非文件 FD 读写，更非公证签名安装版。
- [Ubuntu 与 Arch Linux 安装](https://github.com/timi233/dottttt/actions/runs/52139999398)：两平台成功。独立配套 [普通源码任务](https://github.com/timi233/dottttt/actions/runs/52139999493) 的 Arch 已通过，Ubuntu 取消；macOS 普通源码随后取消，未运行，不能归咎源码。

真实 iPhone 私网同一会话续聊、Win11 非管理员工作区、真实模型三附件准确率、Mac 已安装归档获取与签名公证/合法发行仍为独立未通过门槛。仅凭合成回归、开发安装或此前一次低延迟不发布成品。

## R84 实际托管验收与新标签页测试迁移

精确提交 [866c444](https://github.com/timi233/dottttt/commit/866c4440d83daed5f895be2c076218967008fb8a) 私有 Xorg 全量 2648 项、2444 通过、204 条条件跳过、0 失败。Ubuntu 和 Arch 实际安装、独立私网非管理员原生45/45 通过，Arch 普通源码整组通过，Ubuntu 与 Mac 普通源码及独立冻结/Aqua候选任务取消。

[Windows 安装验收](https://github.com/timi233/dottttt/actions/runs/52133616077/job/161205991314)新独立离线首发0.375秒、准确核对0.047秒，两次显式POST、一次GET、零重发。其后实际 Edge 键盘与手机附件结果的两组测试各失一项：工作台在明确点击后已按 R84 设计在新标签打开并保留旧聊天，但原测试仍在旧页寻找工作台的 `#instruction` 或 `#list`。R85 必须捕获真实新标签并执行原有任务、键盘、原件逐字及下载断言，保留原时限；不自动重载旧页、不移除草稿保护。新实际 Edge 验收尚待运行，不能把两组计为通过。

窗口打开、真实 Aqua 目录/文件 FD、iPhone 私网、Win11 非管理员、真实模型准确率及签名公证/发行许可仍分别验收。

## 12 月 27 日 R83 实际托管验收

精确提交 [aaacbc1](https://github.com/timi233/dottttt/commit/aaacbc1504c778d7ab2fcaf3c0049f0f47358f27) 私有 Xorg 全量 2643 项、2439 通过、204 条条件跳过、0 失败。实际托管结果：

- [Windows 安装](https://github.com/timi233/dottttt/actions/runs/52129883578/job/161193971288)通过，普通键盘 32/32、手机页34/34，新离线首发0.375秒、准确人工核对0.063秒，两个显式POST、一次只读GET、零重发。开发EXE 13,410,303字节 SHA-256 `db4a1893d3c15252a1812590b935a3ccd936bfdab63ba729db8e2e6ca2ae3b5c`。普通源码2643项、906跳过、0失败，旧冻结候选仍拒绝改变基线。
- [Ubuntu 安装](https://github.com/timi233/dottttt/actions/runs/52129883615/job/161193974199)及 [Arch 安装](https://github.com/timi233/dottttt/actions/runs/52129883615/job/161193973834)均通过，独立非管理员私网原生39/39。Ubuntu 源码2482项、227跳过、0失败，后续取消；Arch 源码2482项、289跳过、0失败，整组成功。
- [Mac Apple Silicon 源码](https://github.com/timi233/dottttt/actions/runs/52129883603/job/161193971238)真实全量2628项、2092通过、536条件跳过、0失败（667.203 秒），原生审核写入再次独立通过（stage27 status0，body1 bridge1 anchor0 selected1）。后续任务取消；独立冻结/Aqua目录选择器候选在执行前取消。既不能把取消当候选代码失败，也不能将成功原生归档源码当作安装版或真实文件选择器验收。

尚未完成的真实 iPhone 私网续聊、Win11非管理员、Aqua选择器、真实模型三附件准确率和签名公证/许可发行条件，与此前一致。

## 12 月 27 日 R82 四平台实际安装及上一轮失败复验

精确提交 [1db4afb](https://github.com/timi233/dottttt/commit/1db4afbd6237913f96a67c61ac390c45220852f4) 私有 Xorg 全量 2637 项、2436 通过、201 条条件跳过、0 失败。实际托管四种安装均通过，各源码工作仍单独报告：

- [Windows 安装](https://github.com/timi233/dottttt/actions/runs/52126894560/job/161184421725)：R81 原失败的 Word/TXT 组合提示以及原件续传验收在真实 Edge 上通过。普通键盘 32/32、手机网页 34/34；独立离线首发 0.485 秒、准确核对 0.047 秒，原 5 秒门槛不变，两次主动 POST、一次 GET、零重发。EXE 13,401,540 字节 SHA-256 `cc6e9f1adce575c48816b091504bad34d9ab73a7332b5f2bcc6950b125d4d6ff`。源码 2637 项、900 跳过、0 失败，随后旧冻结首写候选严格拒绝已经改变的 `assistant_store.py`。
- [Mac Apple Silicon 冻结](https://github.com/timi233/dottttt/actions/runs/52126894520/job/161184421079)：真实安装和整个内容摘要运行前后不变（`d3ed2777273be9e2f6ec446362e548351c1454118218a420f3e299b2e7e51217`）。独立源码 APFS/arm64 已持 FD 读及原生审核写入/取消 4/4（13.327 秒，零跳过），明确未证明 Aqua 选择器获取已存在文件的 FD、已安装归档读写或签名发行。普通 macOS 源码任务取消。
- [Ubuntu .deb](https://github.com/timi233/dottttt/actions/runs/52126894541/job/161184421375)及 [Arch .pkg.tar.zst](https://github.com/timi233/dottttt/actions/runs/52126894541/job/161184421015)安装成功，非管理员独立私网实际原生32/32。Ubuntu 普通源码全量2476、221跳过、0失败，随后原来中断的 coalesced 附件历史两项在真正 Tk8.6.14 均通过（原独立组4/4，5.365秒），再后的任务被取消；Arch 普通源码2476、283跳过、0失败，附加组也成功。
- 仍缺真实 iPhone 与可信私网同会话续聊、Windows 11 非管理员工作区、真实模型三附件准确率、Aqua 选择器和正式签名公证许可发行。通过的四平台安装是托管开发候选，不应宣称对标完成或公开发版。

## 12 月 27 日 R81 托管验收

精确提交 [12bd9b6](https://github.com/timi233/dottttt/commit/12bd9b60f26fac7393f2f1fe9c85746cdc02ec6e) 私有 Xorg 全量 2627 项、2427 通过、200 条条件跳过、0 失败。以下实际证据分开报告：

- [Ubuntu 安装包](https://github.com/timi233/dottttt/actions/runs/52122404906/job/161170084594)和 [Arch 安装包](https://github.com/timi233/dottttt/actions/runs/52122404906/job/161170084288)成功，独立私网非管理员原生任务均 29/29；Arch 普通源码也成功。Ubuntu 普通源码全量 2466 项零失败，其后附加原生附件历史测试进入第二个 Tk 进程周期时 `Tcl_AsyncDelete: async handler deleted by the wrong thread` 异常终止，不能计为源码整组通过。
- [Windows 安装版](https://github.com/timi233/dottttt/actions/runs/52122404956/job/161170084661)实际新离线首发 0.563 秒，准确只读核对 0.047 秒，两次显式 POST、两份独立同名会话、零重发；手机页面 34/34、键盘 32/32。但后续 Word/TXT 附件组合提示缺失了原有「按版本比较」，导致已安装 Edge 验收失败；不能计整组通过。Windows 普通源码 2627 项零失败，旧冻结首写候选继续按原规则拒绝改变的基线。
- [macOS Apple Silicon 实际源码](https://github.com/timi233/dottttt/actions/runs/52122404892/job/161170084726) 全量 2612 项、2087 通过、525 条条件跳过、0 失败（662.630 秒）。Darwin 已持 FD 读取 6/6，包括真实 ACL 与受保护 inode 拒绝；此前未通过的原生归档发布候选 `test_exact_owner_review_intent_then_real_native_candidate_publication` 此次实际通过（stage 27 status 0，body 1、bridge 1、anchor 0、selected 1），原始桥接写入与双核验后取消不发布也实际通过。任务随后在附加安装源码验收中被取消，冻结任务尚未运行即被取消。真实 Darwin 源码通过不代替 Aqua 选择器到安全 FD、正式包中的归档读写、Developer ID 签名、公证或发行资格。

R82 修复必须保留原有用户可见能力及原断言，继续核对源码异常原因，不以放宽时限或重试掩盖问题。真实 iPhone、Win11 标准用户、真实模型三附件准确率、Mac 归档及正式发行门槛仍未完成。

## 12 月 27 日 R80 托管验收

精确提交 [1d72321](https://github.com/timi233/dottttt/commit/1d72321795473ee70ef673946446a6a46fc5c4fa) 的私有 Xorg 全量 2611 项、2412 通过、199 条条件跳过、0 失败。新增 Web/原生双端无绑定草稿，切换同名会话保留精确原稿，手动发送前不写；旧首发未知回执和批准流程仍拒绝自动重发。独立浏览器新草稿 9/9，原生专项 23/23，手机阅读 2/2，附件及通知 6/6。以下为实际同一提交托管工作结果：

- [Windows 安装版](https://github.com/timi233/dottttt/actions/runs/52116971251/job/161152740280) Edge 新离线首发实测 0.484 秒，丢回执后精确人工核对 0.063 秒（各保留 5 秒门槛），两次显式 POST 产生两个不同同名会话、一次真实响应阶段截断、一次只读 GET、零重发，原会话与退出后 SQLite 核对通过。普通键盘 32/32、手机页面 34/34。开发 EXE 13,399,993 字节 SHA-256 `2c4b21991497ee4671f33120f3bfe3af5fa01b73f0d75200465a23fa9d008a45`。Windows Server 托管管理员不等于 Win11 非管理员，不能据一次延迟宣称稳定达标。
- [Windows 源码](https://github.com/timi233/dottttt/actions/runs/52116971251/job/161152740018) 2611 项、886 条条件跳过、0 失败；后续固定旧首写候选严格拒绝已变的 `assistant_store.py`。不重新固定未经审查的旧基线。
- [Ubuntu 安装包](https://github.com/timi233/dottttt/actions/runs/52116971294/job/161152740471)及 [Arch 安装包](https://github.com/timi233/dottttt/actions/runs/52116971294/job/161152740763)通过，独立私网隔离非管理员原生专项均 22/22。Arch 源码 2450 项、271 跳过、0 失败。Ubuntu 源码及 macOS 源码、冻结版任务关闭前均被取消，不能视为新安装证据或产品故障。
- 未通过的正式发版门槛与 R79 一致：真实 iPhone 私网续聊、Win11 非管理员数据 custody、macOS Aqua 归档选择/写入及签名公证、开放式真实模型附件准确性、许可与发行。各道门独立，不能用托管平台或固定回复测试替代。

## 12 月 27 日 R79 实际交付进度（仍未通过正式发版门槛）

精确提交 [0577410](https://github.com/timi233/dottttt/commit/0577410a7d999a32293b1e54e6f29aa3ceab893f) 的独立私有 Xorg 全量回归 2606 项、2407 通过、199 条条件跳过、0 失败。以下为同一提交的实际托管结果，不等同用户目标设备验收。

| 平台 | 已证实 | 尚未证实 |
| --- | --- | --- |
| Windows | [安装](https://github.com/timi233/dottttt/actions/runs/52110958691/job/161133620194)通过；Edge 键盘 32/32、手机页面 34/34。普通源码 2606 项零失败，旧冻结首写候选仍按原规则拒绝变更基线。 | Windows 11 x64 非管理员、普通工作区首写 custody、快于 5 秒的稳定首发（旧提交真实出现慢持久 COMMIT）。 |
| macOS | [Apple silicon 冻结版](https://github.com/timi233/dottttt/actions/runs/52110958714/job/161133620449)实际安装通过；源码任务取消。 | 原生文件选择器到安全 FD、写入候选实际正例、Developer ID 签名和公证。 |
| Ubuntu | [amd64 包](https://github.com/timi233/dottttt/actions/runs/52110958674/job/161133619946)实际安装与私网隔离原生专项 18/18；源码任务取消。 | 目标用户真实主机，独立设备网络。 |
| Arch | [x86_64 包](https://github.com/timi233/dottttt/actions/runs/52110958674/job/161133619560)实际安装与私网隔离原生专项 18/18；[源码](https://github.com/timi233/dottttt/actions/runs/52110958600/job/161133619526)2445 项、267 跳过、0 失败。 | 目标用户真实主机，独立设备网络。 |

R79 新增可选的「离线发送普通文字」：符合条件的未绑定新对话把会话和第一条纯文字、固定离线回执一次持久提交，保留原普通发送、审批和模型入口。原稿、操作 ID、服务代次与精确回执绑定；失去回执只读核对，不自动重发。原生独立实际测试 19/19、WebKit 新路径 9/9；未证明 Windows 的新路径实际延迟。此路径不在 Windows 受保护的首次写入候选、模型或移动入口中自动开启。

**仍未完成**：实体手机与目标电脑的真实私网配对及同一会话续聊；最近一次独立真实模型三附件盲测 18 题中原候选严格正确 6/18，用户可见严格正确 1/18，仍不能当作可用开放问答；独立的 Windows 非管理员与 macOS 原生归档、签名、公证，以及正式许可和发行。无公开正式安装物。通过合成浏览器、托管安装或新增本地功能均不豁免这些门槛。

## 12 月 25 日 R47 四平台验收及三附件入口复核

精确提交 `7cd88fca722b9e9f9c0596638457351294bfe274`，树 `fd5c1ae7839dc4a9986424f40929255cb25be725`：8 项常规平台工作中 4 项通过、3 项失败、1 项取消；独立一次性工作流跳过，不计入。实际安装包四平台均通过，但源码附加验收尚有失败，不作整体通过判断。

| 验收 | 实际结果 | 证据 |
| --- | --- | --- |
| Windows 安装版 | 全部步骤通过，实际手机网页 34/34（129.903 秒），键盘 32/32（109.946 秒），仍为 workspace_not_proved，未启用配对 | [159899142266](https://github.com/timi233/dottttt/actions/runs/51724603896/job/159899142266) |
| Windows 源码 | 2259 项、1573 通过、686 跳过、0 失败（699.635 秒）；之后旧首写候选拒绝已改变的 assistant_store.py 基线 | [159899142553](https://github.com/timi233/dottttt/actions/runs/51724603896/job/159899142553) |
| Ubuntu 源码 | 2145 项、2009 通过、136 跳过（481.174 秒）；后续显式普通原生三件 Word 入口 1/2，默认入口在已完成回执之后按钮未映射的断言失败 | [159899143228](https://github.com/timi233/dottttt/actions/runs/51724603970/job/159899143228) |
| Arch 源码 | 2145 项、1953 通过、192 跳过（424.322 秒）；同一独立入口失败，前置安装回归 26/30（4 跳过） | [159899143120](https://github.com/timi233/dottttt/actions/runs/51724603970/job/159899143120) |
| macOS 源码 | 取消、无可用执行日志，不能算运行通过 | [159899142804](https://github.com/timi233/dottttt/actions/runs/51724603970/job/159899142804) |
| macOS 冻结 .app | Apple silicon 原生构建，内部链接闭包测试 11 通过、1 Linux 条件跳过；实际安装实验归档不存在，三次可见 Aqua/Launch Services、同会话三条消息、占用端口/重复启动验证通过；可执行摘要 `8c40b7e18a59765f6d486a49a1930cc205e3a8694660402ce77aecfa9ff70779` | [159899142575](https://github.com/timi233/dottttt/actions/runs/51724603956/job/159899142575) |
| Ubuntu / Arch 包 | 原生包管理器隔离安装、重开、卸载保留数据、同包重装通过；摘要分别 `2ddb3b45a51cbeba997f94eb01544414cf690318ee9c7a36ec88b4f5b6edbe88` 和 `a1abf4cdce4c0142b5f82a6c3fabc6ea63e0ab3d6772167059fdfdbbae6e5da6` | [Ubuntu 159899142438](https://github.com/timi233/dottttt/actions/runs/51724603921/job/159899142438) · [Arch 159899142020](https://github.com/timi233/dottttt/actions/runs/51724603921/job/159899142020) |

Windows 安装候选 EXE 13,261,400 字节、SHA256 `d0c7693ea1fcc9a60b22a5aa776c5bc6809bd5002bde71b76c1732e6374f3596`，未发行；Windows Server 托管管理员不等于 Win11 标准用户，仍不满足原生首写连续持有证明。所有测试为隔离合成数据，真机 iPhone、真实模型开放式附件问答及正式签名分发门槛不变。

- **三 Word 原生入口的独立复现：** 两平台失败为相同 `winfo_viewable` 断言，实际独立私有 Xorg/Tk 基线通常 2/2 通过（根 2.706 秒），不能替代托管。受控调度只在同一个 Tk pump 让真实 HTTP 回执入队，下一零延迟 timer 在几何 idle 前检查；实际已收齐、active 0、精确目标/当前会话匹配、已 pack 但未 map，原断言真实失败（1.201 秒）。夹具更新仅处理 Tk 几何 idle，不重试服务/事件循环，不放宽 12 秒，严格保留 viewable 断言；前后核对同一精确目标、当前聊天 tab、真实按钮命令，仅捕获最终浏览器发起的精确本地任务 URL。相同受控条件实际 1/1（1.116 秒），原两种实际入口 2/2（根 2.136 秒）。尚非 Ubuntu/Arch 新一轮实际托管通过。

- **独立实测的附件记录错误：** 真送三份合成 Word，旧的空历史 GET 在真实返回前被持有，提交后新读合并进旧读；实际 SQLite 已完成任务，但旧界面仍显示「没有查到本会话的附件记录」，精确按钮消失，至少 250ms 无新 GET，需手动刷新或等后台 tick。修复只在当前会话已有非收集中回执且旧空列表时显示正在读取，旧回包版本失效后仅在原会话仍选中、非发送中、无待确认附件时补一次当前范围只读 GET。保留既有 epoch、作用域、选择、写入与重试门槛，不恢复其他会话、不添加合成任务行。原两个实际回归红例；真实私有 Xorg/HTTP/SQLite 相邻 14/14，强化最终 2/2（3.882 秒）。同会话仅三次确切 GET（旧、补读、用户明确交接），切换后旧会话不补读，明示回到原会话才读；恰一次注册 + 三份原件上传，确切完整任务、一个通知、原会话与文件顺序/摘要保持，冷重开无重放。新增两条回归纳入 Ubuntu/Arch 普通 CI，不修改超时或路径权限，尚待该托管实际复验。

- **安装后原件核对旧断言：** 继续跑前一托管在三 Word 入口失败后尚未执行的安装验收，真实 exact/open 两分支失败于原件预览新返回的 `word_locator` 未被旧夹具期望（不是错误原文）。独立复现 2 个分支同红（11.257 秒）；只更正验收要求整字典精确相等，包括该确切任务编号、从 1 开始的原件序号、直接对原始字节计算的 SHA256、物理段落数 2 及完整原文。实际安装三次运行重启、六份原件验证、原任务/通知和 SQLite 完整性通过（1/1，两分支 11.919 秒）。接口不变，不忽略任何字段。

- **草稿退出独立测试的子控件映射：** 本轮第一次全量 2259 项、157 跳过、1 失败（536.427 秒），实际失败在 Linux 上隔离 Windows shell 逻辑试验的「退出本机服务」可见性断言。独立原正常两个场景 2/2，真实受控零延迟 timer 在父 Toplevel 已 normal/viewable、子框和按钮已 pack 但尚未 map 时复现旧断言 2 个红例（1.901 秒）。仅在验收 helper 提前核对真实父窗口、pack 管理器并处理 Tk 几何 idle，仍严格要求按钮可见才执行原命令；同受控条件 2/2（1.836 秒），原取消、中断、确认、草稿/任务/消息持久性门槛及 12 秒、原 25ms 轮询不变。没有修改产品窗口或退出路径，也不把受控模拟当真实 Windows。

## 12 月 25 日 核心交付缺口的独立推进

**本轮最终精确集成：** 私有 Xorg 全量 2259 项、2102 通过、157 条平台或条件跳过、0 失败（568.791 秒）；真实非 root 安装/恢复 64/64（37.097 秒）。固定严格显示隔离的新增只读面板另行实测 4/4（全量动态显示中该组按安全条件跳过）。首次集成全量 2259 项、157 跳过、4 失败（559.148 秒），全部是新版普通配对 CSS 被独立 enrolled pairing 共享，固定摘要仍为旧内容；核对原 3 项其它资产摘要未变、CSS 仅含已审阅的新规则，更新这一项精确 SHA256 为 `615d6985f53100e9d15baf6e35c8afd2baa780c21299387f285e78219538b7ae`。没有放宽加载权限、匹配、CSP、撤权或旧 Windows 首写基线；实际私有 mTLS/X11 原 4 项红例修后整组 7/7（根4.840秒），最终全量通过。六路完成，不是已交付。

- **手机配对回执未确认：** 真 HTTPS 配对及电脑端确认已提交，Cookie 头送达但 JSON 截断、以及整个回包丢失两种情况，旧页面把键盘焦点强制回新邀请输入，可能诱导重复配对，且夺走用户主动选择的帮助焦点。新界面仅把已有同源续聊链接作为不确定结果的主导航，要求用户明确检查，重新邀请仍可手工选择。不新增授权、按钮、自动导航、监听或请求。真实 WebKit/TLS 红例 2/2，修后 3/3，320/375/800 三视口；原 claim/redeem 各一次，未确认回包不自动 BOOT，显式空 BOOT 分别实际 200/403；零 SEND/REPLY/模型/历史读取。根集成 3/3（7.208 秒）。不是 iPhone 真机证明。
- **附件原文核对：** 原独立字段验证器识别出与单一明确字段无关的模型候选、未覆盖的兄弟原件和真正矛盾的记录，但旧投影仍把该候选作为原文组呈现；同一实际 Word 段落或 TXT 行中的重叠字节也可能伪装成两条不同证据。明确单一纯 TXT 原文字段仅在独立整批字段核对成功后显示结论，否则仅保留未验证提示，原独立离线核对结果仍可用；一般/带限定词/TAB 问题仍明确仅列原文证据，不扩大推断。对 TXT/Word/Excel 的同一槽位及实际行/段/单元格，拒绝重叠字节的独立主张，保留不重叠原文和独立原件的正例。4 组旧单测/9 负例及 2 个实际原生入口红例；合成相关 80/80，真实隔离原生入口 10/10（明确授权一次、固定回包、只核对合成原件、重启不再发送/读取），根集成 68 项中 66 通过、2 固定条件跳过（43.288 秒）。未调用实际模型，不把拒答和合成验证当作开放语义准确率提升。
- **当前普通工作区首写：** 独立源级验收用真实 ordinary Backend，App 和 lease 初始均不存在，11 个真实初始化语句/提交边界；每个边界有另一个实际进程用当前 Workbench 争租约，验证未进入 App 打开，观察已提交 schema。76 个精确 catalog 项摘要 `94fd73f174af0fe8b7e887c3a1f8a39e7c0e6146a7ec9a63afb08b08fa110679`；正常关闭顺序 [2,1,4,3,0]（owner 最后），正常重启留原会话/消息；后期 Assistant COMMIT 拒绝留下精确39项提交前缀、Markdown 创建拒绝留下74项，另一个真实进程在 Assistant COMMIT 前骤停留下同样39项，真实 journal 恢复后明确重新启动完整76项。含实际晚期 journal/独立并发 SQLITE_BUSY；根独立 1/1（27.164 秒）。运行入口 `bash evidence/mobile/run_webkit_relay_draft.sh current-ordinary-boundary`（私人 Linux 隔离环境）。没有修改旧候选 pin/产品代码、Windows 准入或声称 NTFS 实际持有。
- **Mac 归档读取谨慎替代：** 未接入安装或产品的用户主动提供 JSON 文字只读面板，继续复用严格 bytes 解析器。无文件路径、主动剪贴板查询、导入/数据库/网络/执行/模型操作；输入后明确核对，展示精确本次文字 UTF-8 摘要、条数与来源限制，另一次明确确认仅只读显示完整原文。实际 XTest 粘贴，拒绝路径/URL、扩展角色/字段、超界，输入变化、ABA、旧回调或关闭后撤销，极小窗口仍可滚动。真实独立面板 4/4、原 parser 7/7；根固定认证私有 X11 4/4（1.732 秒，独立 runner `supplied-text-reader`）。只证明用户提供的字节，不证明原文件或 Mac native 文件选择 FD，正式读取仍 NO-GO。
- **Mac 安装包归档隔离：** 原仅按名检查且不跟随链接，实际普通名外部符号链接等会漏检。新仅基于 bundle 内目录 FD/元数据清单验证相对链接闭包，拒绝包外目标、断链、循环、非常规条目和包外 hardlink，不读取外部目标或内容；实际 PyInstaller 风格内部目录链接/Frameworks/Resources/Versions/Current 及包内 hardlink 正例通过。九个旧负例漏检，新 root 打包 12/12，邻近 writer/bridge 32 通过、14 Mac 条件跳过。只加强验收证据，未安装/启用实验归档，不证明签名、运行时身份或本轮原生 Darwin 打包，待正常 CI。

- **本地提醒与跟进时间：** 普通原生及 Web 表单真实复现夏令时跳过/重复时刻静默转成另一 UTC 时间；纽约 2099-03-08 02:30 和 11-01 01:30 本应拒绝，旧两类表单共 4 次错误 POST。新以目标本地时刻精确 UTC 回转，只有唯一有效时间才提交；覆盖非整小时跳变、UTC 和上海，保留无日期跟进及原创建/回执/调度规则。新增实际原生、调度、相邻回执与浏览器共 36/36；根真实 WebKit 四独立时区 4/4。真实原生关闭并在隔离另一区域重开，已保存两条 UTC 事项仍为原绝对时间、零重复/误提醒。未修改宿主时区。

## 12 月 25 日 四平台真实托管验收（当前交付仍未完成）

精确开发提交 `489ad06b499faf33a33eb4f5891f037c5071d1c7`，树 `e5d87f1ea766e8efc0ab1bf574ccf1b80f420585`，常规托管 7/8 成功；单独一次性工作流按配置跳过，不计入成功数。四平台普通安装均实际通过。下列均为隔离合成数据验收，不等于目标机或发布。

| 验收 | 实际结果 | 证据 |
| --- | --- | --- |
| Windows 源码 | 2248 项，1569 通过，679 跳过，0 失败，656.560 秒；HTTP/Tk/普通门槛成功；最终独立已注册首写候选拒绝旧基线 | [159544800391](https://github.com/timi233/dottttt/actions/runs/51617499291/job/159544800391) |
| Windows 安装 | 全 22 步成功；真实原生一键菜单、退出/重开、Edge 手机网页 34/34、键盘 32/32（117.014 秒）、独立原生 owner 撤权 1/1（7.361 秒）。普通工作区仍为 workspace_not_proved，未启用配对 | [159544800854](https://github.com/timi233/dottttt/actions/runs/51617499291/job/159544800854) |
| Ubuntu 源码 | 2134 项，2003 通过，131 跳过，0 失败，435.970 秒 | [159544800126](https://github.com/timi233/dottttt/actions/runs/51617499311/job/159544800126) |
| Arch 源码 | 2134 项，1947 通过，187 跳过，0 失败，423.156 秒 | [159544800522](https://github.com/timi233/dottttt/actions/runs/51617499311/job/159544800522) |
| macOS arm64 源码 | 2233 项，1871 通过，362 跳过，0 失败，516.157 秒；相邻验收成功 | [159544800584](https://github.com/timi233/dottttt/actions/runs/51617499311/job/159544800584) |
| Ubuntu/Arch 原生包 | 私有隔离装机、三次进程与同会话三条消息、拒重复启动、保留占用端口、卸载保留原数据、同包重装续用 | [Ubuntu 159544799482](https://github.com/timi233/dottttt/actions/runs/51617499217/job/159544799482) · [Arch 159544799968](https://github.com/timi233/dottttt/actions/runs/51617499217/job/159544799968) |
| macOS 冻结包 | 可见 Aqua、明确 Launch Services 入口，三次进程与同会话三条消息、拒绝重复启动及保留占用端口，实验归档未打包 | [159544800055](https://github.com/timi233/dottttt/actions/runs/51617499208/job/159544800055) |

Windows 实装候选 13,254,047 字节，SHA256 `4da82a4d1105154d1b7ec1d3829530830bb0acfdc53b87c48796574f547fd37d`；4 个生命周期，3 个独立附件来源，三次一致的导出，只有一条通知，重开保留已撤通知及数据库完整性，卸载不删数据库。原重启菜单探针在这次实际观察到 unique_native_command_metadata，后续验收都执行通过；此前单次 probe_unavailable 的具体原因未确认，不放宽任何限制。

Ubuntu 包 SHA256 `7248e97c870ca7d83c6de7c20d97ec598079aaa6be8d607e954ec6d30f69b3f7`；Arch 包 `a4f42fba7b9d8bd51674c3da79e78107727e1c9a78a330e3d1788fe62e829ec4`；Mac 冻结可执行文件 `5f50d6d4b610a5b43d033bf8693e7904d1ea2085e74296008d56476255708f1a`。以上不是发布物、签名公证或正式授权。

**仍不得交付：** Windows Server 2025 托管管理员不能替代 Win11 x64 非管理员工作区证明；实际独立首写候选严格拒绝 assistant_store.py 已变基线，旧候选不机械重钉、不跳过；真正 iPhone 与桌面端控权配对及同会话真实模型回复未完成；真实附件开放问答 v5 独立盲测 0/18 严格可用（5 实际完成，13 未尝试）；Mac 归档读端 NO-GO、写端实验未开放；正式许可及签名发行均未确认。模型真实推理和下载须另行授权，不能用合成回复或 CI 成功率替代。用户不承担内测找漏洞的责任。

## 12 月 24 日 Windows 重启菜单探测复验

**本轮最终集成：** 精确私有 Xorg 全量2248项、2095通过、153条件或平台跳过、0失败（535.129秒）；真实非root安装/恢复64/64（33.150秒）；根独立菜单等43/43（2.146秒）。两路完成，仍需真实 Windows 验收及剩余发布门槛。

前一精确提交 `3812b52686c8d779cbc199ce1db78061f11190ea` 实际 Ubuntu 源码 Job159530570005 2131项、131跳过、0失败（434.920秒），Arch 159530569629 2131项、187跳过、0失败（443.258秒），相邻测试通过。两套真实 Linux 包安装验证（159530569788/159530570496）均通过，3次进程/同会话3条消息、重复启动拒绝、占用端口保留、卸载保留工作区、同包重装续用；Ubuntu SHA256 `9a8eec8449d22d7d4a80aecb7287f7dbd8d5ca334258288a69004517c54a20b5`、Arch SHA256 `effa91cd45ffdb4a3b6737cd6855d5fe47e1c7eee9a182461338806345c31b7f`。Windows 源码 159530570542 实际2245项、679跳过、0失败（684.225秒），上轮后台真提交晚回执新用例已实际通过；固定旧候选仍拒绝 assistant_store.py。Windows 安装 159530570086 在包资源/实验隔离及真实恢复对话通过之后、明确私有工作区重启时，已知选中会话原生手机准备菜单初始 probe_unavailable，未继续键盘与 owner 后续验收，不能算通过。该合并状态不区分具体 Win32 API、进程窗口或菜单身份，不能从单次失败推断产品缺失菜单。Mac 源码及冻结工作 159530569961/159530570131 最终取消。因此普通四项通过，二项失败，二项取消。

- 独立实际产品侧对照：私有 X11 真实 run_gui/Tk、真实回环 HTTP/SQLite，初始空工作区和原会话/原 turn 的冷重启两次进程均在首个 Map 时完整唯一菜单且可用，实际只读手机准备面板可打开，普通手机入口仍404（1组2个生命周期，2.048秒）。额外真实 Tk 生命周期2次、仅对 Win32 菜单构造条件作便携模拟（1.431秒），同样无可复现产品缺陷；不是实际 Windows HMENU 证据，不提前改变产品。
- 安装夹具原 probe_unavailable 仍立即失败、不等待、不执行。新增固定白名单阶段（进程/窗口、库、无菜单时身份变更、初始数量、每行 Win32 API 失败、最终进程/窗口/菜单/数量变化）及可用的数值 count/index/Win32 last-error，原元数据和双一致快照不变，不记录 PID/HWND/HMENU、标题、路径、正文或命令 ID；仅原先确认的启动未附着/准确命令暂缺状态可在原25秒范围内等待。真调用的返回类型明确、私有 last-error 正确捕获。便携 ctypes/实际夹具 driver 控制31/31，未知首/次快照0 dispatch，真一致控制仅1 dispatch；邻近安装、恢复、payload/profile38/38。根独立 menu/startup/phone/diagnostics 43/43（2.146秒）。没有实际 Windows 根因结论、没有产品代码改动、没有放宽超时或权限，须下一轮安装 CI 验证。

## 12 月 24 日 跨平台回归六项通过

**本轮最终集成：** 精确私有 Xorg 全量2245项、2092通过、153条件或平台跳过、0失败（526.789秒）；真实非root安装恢复64/64（29.831秒）；根真实WebKit首稿/丢回执5/5（20.369秒）、正常首发独立列表1/1（4.837秒，实际收据3.12秒）；根独立终态/通知争用16/16（21.626秒）。两路完成，仍未达到发布门槛。

前一精确提交 `a790cb9d0ff455e9b7421546cc88d38f3afd17e0` 普通 CI 6/8 通过、2 失败。Ubuntu 源码 Job 159512550215 2126 项、131跳过、0失败（473.499秒）；Arch 159512550948 2126 项、187跳过、0失败（433.974秒）；macOS arm64 源码 159512550829 2225 项、362 跳过、0 失败（498.855秒），三者相邻验收通过。Ubuntu/Arch 实际安装包分别 Job 159512551000/159512550403 安装验证、3次独立进程与同会话3条消息、拒重复启动、保留占用端口、卸载保留工作区、同包重装续用通过，包 SHA256 分别 `9d0983e511004ed64e55f7ca1e083e2ec34735c5cd1c6b5018c4c59a3938e933` 与 `fb0955c672af4de62e4c5fb77f9b0ddc5628d0afe8b5c25593e57ad7b9783318`。Mac 冻结版 Job 159512549928 实际 visible Aqua/Launch Services、3次独立进程/同会话3条消息、拒重复、保留占用端口通过，可执行文件 SHA256 `f0ddb8f819586e7da77f479b28a512ecd37eb5bfdc972ae1c8d9cfe8c823b5f1`；实验 archive 不在安装包，未获签名发行/真机证明。Windows 安装 Job 159512551015 网页手机34/34、普通键盘31/32；上一轮两项首次未知新建文案及上传错配回执现在实际通过，原生 owner 撤权连续第二轮通过 1/1（7.622秒）。新失败为首次正文回执故意未确认场景 5秒断言时仍在真正新建会话 COMMIT（create 2454ms、INSERT 返回3625ms、失败7469ms），原 UI 正确显示未提交的等待面板，0 turn、无已保存气泡、composer 锁定，不能算已进入正文回执阶段。Windows 源码 Job 159512550216 2240项、679跳过、1失败（663.136秒），失败 test_retry_reconciles_an_already_committed_exact_result_once 的 probe.reconciled.wait(5)，实际15.418秒；之后固定旧候选仍拒绝 assistant_store.py。开发 EXE 13,258,703 字节 SHA256 `13b1baf3ef0277dfe81591cb246688690e26b73edcac9d5eed2aefcf2d38260b`，未发行，仍不是 Win11 标准用户、真实 iPhone 或真实模型证明。

- 首次正文故意丢回执验收：原 Windows 现场五秒断言并未进入正文请求。保留正常自动创建与首条发送的独立端到端严格5秒用例不变；故障用例明确各自真实阶段：实际创建 POST 必须在5秒内完成真实200，在原服务观察其返回 ID（不读取无界浏览器 body RPC），否则以已明确创建阶段失败，不跳过或计通过；真实创建完成事件起才给该故障正文的原5秒独立绝对预算，要求近端一次准确尝试及一次只读核对、完整原稿、无提交、无重放、真实空历史。真实 WebKit 及时创建与故意丢正文传输回执，前者31ms，后者0.159秒出现明确未知提示；真正 INSERT 后阻塞 COMMIT 超过5秒的负例证实独立库0 rows、0 turn/lookup、无假保存或正文未知提示，创建确切5.106秒因此前置条件失败，释放后另一个正文阶段真0.108秒。代理5/5（20.275秒）、正常列表独立两次真实1.5秒额外COMMIT 3.12秒；不把独立两个预算宣称为新的端到端性能门槛，不掩盖 Windows 慢创建，未重跑目标 Edge。
- 普通后台结果晚回执：真实原终态 UPDATE 与通知 trigger 已 durable commit，但返回/丢回执发生在原2秒写预算之后，旧 while 直接退出、随后仅阻塞新的独立 RESERVED 写者的 readiness，在已有精确结果和通知时仍不能确认。实际隔离真实 SQLite/HTTP 红例（4.026秒）。修复仅普通无 projection/cue/pair 终态，在已实际尝试且未停止时允许最后一次只读现有精确结果/错误、通知 ID/状态及无派生数据的完整核对；仍使用原 busy_timeout=0、短锁取得，非真实物理 IO 时间保证，原写预算与条件重试完全保留。不再为已精确提交的回执要求新的 writer reservation；无第二个 UPDATE/通知、读取失败或运行态保留未知；缺失/结果不符不确认，真实排他锁读忙失败关闭、已读撤除状态保留，释放后另一任务仅处理一次。真实相关34/34，补充实际负例和原终态耗时失败诊断后两套16/16；旧停止/长锁/队列回归不变。Windows 现场确切因果尚未证实，原5秒验证未放宽。

## 12 月 24 日 安装版复验

**本轮最终集成：** 精确私有 Xorg 全量2240项、2087通过、153条件/平台跳过、0失败（516.395秒），真实非root安装与恢复64/64（29.892秒）。根实际WebKit上传2/2（8.250秒）、Word队列3/3（13.566秒）、首稿3/3（11.771秒）。三路完成，仍未达到发布门槛。

前一精确提交 `79688dbca3582c9eb73a46dcbf2d7987a2fe643a` 普通 CI 4/8 通过，2 失败，2 取消：Ubuntu 源码 2126 项、131 跳过、0 失败（418.146 秒）；Arch Linux 2126 项、187 跳过、0 失败（442.152 秒），相邻验收均通过。Ubuntu Job 159482907654 / Arch Job 159482907311 实际安装、三次进程和同会话三条消息、拒绝重复启动、保留占用端口、卸载保留工作区及同包重装续用均通过，包 SHA256 分别 `8beeda268d437d07114f26980ad43ae599d071337c7345fb5b3407f91796715b` 和 `224d7fbeb1f48dce9324e7e725415795e48118dcbad89eb287583d28ff81ded6`。Mac 源码及冻结工作均取消且无日志（159482906374/159482906324），不认定为代码失败或通过。Windows 源码 Job 159482906955 全量2240项、679跳过、0失败（552.572秒），随后固定候选仍严格拒绝旧 assistant_store.py 基线。Windows 安装 Job 159482906441：手机网页 34/34，普通键盘 30/32，其中旧首次发送 5 秒门槛实际通过。前轮撤权验收 120 秒超时在本轮实际 Edge/安装 EXE 的原生配对、第一条消息、撤权后真实空核对/403/清空、同源仍新鲜旧 proof 真实 resolver 拒绝、恰当原记录、独立作用域和正常退出等全部通过（1/1，7.604 秒，阶段走到 gc-done）；未放宽期限。开发 EXE 13,258,494 字节 SHA256 `55726738f58a5d87d355d4f91df04e289eadf6ee0caa179dd94964c9a905a631`，未发行，仍非 Win11 标准用户/真实手机/真实本机模型证据。

- Windows 键盘首次未知新建：旧断言仍要求静态帮助行始终显示「草稿仍在」，但当前产品明确区分编辑器未改和另存本页原稿。实际独立 WebKit/HTTP/SQLite 同标题真 200 已提交但网络回执丢失，未改输入框逐字保留、真实动态告知「原稿仍在输入框」、两种 pending/recovery 区都收起且无内容副本，严格零 turn/重复 POST；真实迟到列表和主动选择两空会话不抢当前新稿或焦点。更正仅旧测试断言与增加无重复恢复检查，原五秒、实际同名选择及两次快捷键的零重复证据保留；独立 1/1（2.964 秒），仍需真实 Edge CI。
- Windows 工作台上传错配回执：该现场只到 upload-requested/server-post，在原5秒断言时页面仍锁定，具体原因未知。独立实际 HTTP/SQLite 15次普通和压力上传 + 两个真实独立进程争用（17/17）：原上传中位 1.649 ms、观察版 1.263 ms，真实 COMMIT 0.031–0.034 ms；并发普通 GET 2.253–3.391 ms，未证实内部自锁。真实外部 SHARED 读锁使 Inbox._transaction:109 COMMIT 慢至 5137.895 ms；独立 RESERVED 写锁则令 BEGIN:106 在 INSERT 前待 admission 1231.831 ms。二者均表现为原 coarse trace 只有 server-post，随后原文件完整、实际恰一次写、同一次真实 200 回执被夹具故意改摘要；未改变 SQLite 设置、持久性或截止。
- 另一个实际用户可见缺陷：真实 WebKit 以独立 SQLite 写事务在原上传等待超过5秒，旧工作台禁用所有操作却没有反馈。新每个附件在准备字节时以及实际提交时分别显示准确阶段，明确等待本机确认、不重复提交；未提前释放按钮、切换任务、取消、重试、清除 picker 或确认成功。故障锁解除后实际原 200 被改摘要、列表回包503，页面保留 picker，显示待核对不重复提交，数据库只有唯一精确原始摘要。正常真实错配仍满足原5秒；代理新 WebKit 2/2、相邻 Word 3/3、HTTP/receipt9/9。验收夹具仅添加实际解析、storage admission、Workbench、Inbox transaction 等阶段及原 worker 2秒/失败时无隐私栈观测；真实上传、错配门槛、5秒不变。未证实 Windows 实际是何锁或磁盘原因，仍需普通 Edge CI。

## 12 月 24 日 最新安装验收与首次发送、撤权诊断

**本轮最终集成：** 精确最终私有 Xorg 全量 2240 项、2087 通过、153 条平台/条件跳过、0 失败（505.502 秒）；真实非 root 安装/恢复 64/64（28.399 秒）；根独立 WebKit 首稿三组 3/3（11.640 秒）、独立列表正常控制 1/1（4.837 秒，真实收据 3.15 秒）、慢 turn 只读核对 1/1（4.052 秒）。三条独立工作线均完成，仍未达到发布门槛。

前一精确提交 `ea87d97ffbdc695f158517d97a7e7526767e6464` 的实际普通 CI：八个常规平台工作中五个通过、两个失败、一个取消。Ubuntu 源码 2126 项、131 跳过、0 失败（417.201 秒）；Arch Linux 源码 2126 项、187 跳过、0 失败（432.642 秒）；两者安装包独立构建/装机/重启/卸载测试通过（Job 159456394561/159456394943）。Ubuntu 包 SHA256 `0f3dea847956f0ad059ee93a9bdd88172f7eea1e7c89975ec612efc9de6d934e`；Arch 包 SHA256 `7c136a70181d8e3c96533186da737c7c721a4107b2a3f569fa6b616b79527b8c`。Mac arm64 冻结版 Job 159456393725 实际检查 10 个原字节资源、93 个模块、实验 archive 不在安装包，三次真实 Aqua/Launch Services 独立进程、同会话三条消息、拒绝重复启动且不占已有端口均通过；安装可执行文件 SHA256 `12945f76c19f51f3cc38aae435f283dd4402084ae385f5a1a46a30b0e96a47f2`。Mac 源码 Job 159456394647 取消、未得到新日志；不能把冻结版通过当作该源码工作通过，更非签名公证或真实手机验收。

Windows 源码 Job 159456393931 2240 项、679 跳过、0 失败（940.190 秒），随后独立候选按固定基线拒绝 assistant_store.py 变化，门槛未变。安装版 Job 159456394341 手机网页 34/34、普通键盘 31/32；首次发送在 5 秒内仍显示处理中，实际建立会话的 INSERT 卡在很慢的宿主环境并在断言时等待 COMMIT，尚未调用 begin_turn。不能视为历史已写或把此现象归咎于独立列表刷新。安装候选 13,258,629 字节 SHA256 `a8e88cc52107c0b42d33f56fee2d5e748e5b7a27982a20adeb4072e42e626da8`；未发行。安装 owner 在真实配对/首次消息/撤权/BOOT403 后停于 revoked-continuation（3.766 秒），原 120 秒总超时，后续具体调用未证实。普通新用户路径仍 workspace_not_proved。

- 存储侧现场类比：真实隔离 HTTP/SQLite，正常队列及概览/任务查询活动中原样 8 次、带观察器 8 次，首次建会话中位数 1.555/1.435 ms，真正 COMMIT 0.03–0.07 ms，无产品内部自锁重现；独立真只读进程持有 DELETE 日志的 SHARED 锁时，首次写实际停在 _tx:236 commit，释放后仅一次收据和消息；独立竞争写进程则阻塞 _tx:227 BEGIN、尚未到 INSERT。仅类比 Windows 现场，不能区分 Windows 真磁盘刷盘、外部锁或调度。保留原 SQLite 同步、日志、权限和超时，不提交推测性数据库修改。
- Web 首次发送等待：真实独立列表回包暂停，同时 SQLite 创建事务在真实 INSERT 后、COMMIT 前故意暂停超过原 5 秒，独立读库证实 0 已提交会话/正文/turn，旧界面只显示泛化处理中。新阶段只在尚无已确认会话 ID 时显示「消息尚未发送」与单独可展开本次原文（不作为历史气泡、不持久化、不新增请求/自动重发）。真实释放后完整 create→单次可选提议预检→单 turn、数据库正文正确，原下一稿与焦点保留，列表仍暂停。真实已提交但回包丢失时同名会话不能被自动选择，待发送区域从 DOM 清除，必须明确选择，未发送正文仍可继续编辑；两会话正文均为空。代理实际 WebKit 两组新场景 9.778 秒，独立正常持列表 + 每次 1.5 秒真实提交控制 3.12 秒、两次提交、原 5 秒门槛通过；已有慢 turn 正确只读核对 1/1。Windows 原 5 秒验收仍保留，只在错误诊断增加四项状态布尔值，无用户原文；尚未证明 Windows 实际存储延迟已解决。
- 首稿恢复补充：真实新建回包丢失且提交等待期间用户已输入下一稿，旧待发区域清空时原始未发送文字也未在任一 SQLite 会话/编辑框、没有任何恢复入口（真实反证失败）。增加独立于任何会话的本页只读「未发送原稿」，仅在实际 create 未确认/拒绝且输入框已变时保存逐字原文（含空白），默认折叠，显式查看/选中供自己复制/清除，不触发系统剪贴板写入、不自动选会话、恢复、关联或发送，不写浏览器持久存储。切换会话折叠且清空 DOM 文本；不会覆盖当前新稿。未绑定时禁止再次自动新建覆盖这份原稿，仍允许用户主动选会话或手动新建；原输入未变不生成重复副本。真实 WebKit 3/3（12.335 秒），覆盖提交超过 5 秒后成功、200 丢回包、400 拒绝且文稿改变/不变；已提交空会话均无任何正文、0 turn POST、同名兄弟不自动选择、迟到列表不抢选择。原 5 秒独立列表控制 3.10 秒，两次真提交；慢 turn 1/1、Node/HTTP 独立文字 1/1。不是跨页面草稿持久化。
- 安装 owner 验收夹具：手机在 403 头到达时即拒绝请求，不须消费正文。旧 Playwright Response.json/body RPC 无 action timeout，真实代理在分开传输的 403 头/体场景验证 UI 先清空。新夹具分别验证实际浏览器 403/no-store、原空 POST、精确 UI scrub/禁用、单 BOOT/provider 一次；观察实际 TLS server 完成 sendall 后精确原请求与 DENIED bytes，限时 2 秒（不是浏览器正文已收）。独立撤权旧 proof 仍须真同源 POST、完整 JSON、真实 resolver、无额外 provider、SQLite 与正常关闭核验。实际私有 Tk/WebKit/TLS 正常及延迟正文 3/3 通过，新增固定小阶段不暴露敏感值。原 8 秒及 120 秒门槛不变，尚需实际 Edge CI，不宣称已解释全部 Windows 超时。

## 12 月 24 日 日常交互、通知和恢复进一步打磨

**本轮集成：** 六路实际问题已局部核验，根全量精确回归 **2240 项、2087 通过、153 条条件或平台跳过、0 失败（512.483 秒）**。根实际 WebKit 关联11/11（53.336秒）、首稿返回1/1（4.518秒）；真非 root 私有 Xorg 安装/冻结入口/恢复64/64（29.569秒）。

- 普通 native 纯文字草稿：实际 Unix launcher 双会话在隐藏 A、当前 B 各有未发普通文字，不含附件，旧窗口关闭无确认，重开两稿均消失，真实仅两次建会话写入。扩展原显式退出门槛，当前输入覆盖缓存，按各会话统计尚未提交或待核对的纯文字、不重复计原附件/未确认批，未建会话亦提示，不展示草稿正文；默认取消，确认期间文本或附件范围变动则不沿用旧批准。实际 X11 取消保持 A/B、嵌套 modal 改文拒旧 Yes、重新明确 Yes 才退出，重开仍不持久化或重发。Windows 原主窗收起保持草稿、仅显式 Stop 确认（Linux Tk 源入口夹具，非目标 Win11）；强制信号/专用模式不变。代理实际31/31+28/28，原 R40 三附件和 launcher 等邻近回归保留，旧夹具终态故意保留草稿时新增明确最终丢弃选择，不修改产品默认。
- Web 普通对话无 hash 入口：两条真实 A/C 任务关联均已写入仅丢回包，标签内摘要仍保存；从工作台真实「返回对话」进 B 的无 hash 页，旧界面无法发现核对入口。新以本标签摘要 ID、同 epoch 已经加载且确切会话名称作为可见列表；用户明确选择才读取该任务预览，随后另一次明确选择才只读核对原关联。实际两条独立 pointer 逐一 open/park/clear，X11 Return 实际焦点、原 B 草稿不变，3 次明确任务预览、2 次明确原关联 GET、0额外 POST，已提交原 A/C 关联不变。跨服务 epoch 仅旧 ID，不借同名新会话，不主动读取新工作区，点击旧项也 0 GET/POST；已观察服务变化丢弃迟到预览。代理真实 WebKit11/11（51.941秒），原12秒/5秒及容量16、digest规则不变，无跨标签/稳定 workspace 身份承诺。
- 手机 direct 首次草稿：WebKit 真 GTK 窗口 hide/show 导致实际 visibility change，旧版返回后已撤权仍绿且可编辑，下一 Send 实际403才清掉草稿，未触发模型或泄露历史。新实际后台返回令 idle SEND proof 失效，顶部和 composer 都标「发送前核对」，保留当页可编辑草稿，无自动网络或发送；用户明确点击发送才复用现有空 BOOT，原范围通过才发送。断网保留草稿，撤权/不同范围先拒绝并按现有规则清理，跨后台晚到首次 proof 同样退役；已提交操作和 coordinated 模式不变，不持久化草稿，实际冷重开为空。真 WebKit 五模式通过，首稿4.705秒；真实用户动作输入→切后台返回→手动发送遇空核对回包丢失保留原稿→编辑→手动发送，共一个 SEND/REPLY、一个固定合成 provider、另一会话空；撤权/迟到场景各明确一次空 BOOT403且0 SEND。代理 Node16/16；根独立真实首稿4.737秒和直接网络 Node10/10。不是实际 iPhone。
- 普通概览提醒和跟进一致性：真实旧 GET 先读 alerts 后停在独立 threads 操作，另一个真实 GET 触发到期，前一个显示 fired 却缺原 alert；另一停机跨过到期后重启产生三个实际通知，首 GET 读旧 alerts，第二请求明确完成跟进 A 后首 GET 显示 done 却仍含旧 unread。新仅 reminders/followups/alerts 用原有 SELECT 在一次真实只读 SQLite snapshot 读；外围 tick、其他字段、配对、权限及原通知写/撤回/已读/调度不变。真实旧2红→新3/3，第三个实际 WAL 独立 writer zero busy_timeout 在读事务期间确切 commit，旧 snapshot 保持 open+unread、随后读 done+无该 notice，未占 writer。代理相邻57/57（24.279秒），停服到期/同名兄弟/完成/已读/重启无重复。不是跨所有概览字段或可选文件监控的原子性。
- Linux 普通真实只读卷：新合成合法 V3 单文件冷备位于私有 bind-readonly 卷，mode0600/0700满足且实际非root O_RDWR EROFS；旧 staged Linux stock native 启动失败提示重装应用，但已有独立恢复新目录可行。新仅 SQLite primary CANTOPEN/READONLY 归类「工作区存储无法打开或写入」，不猜具体原因，保留原库和所有辅助文件、检查卷目录读写或另处完整可写副本，不删除/覆盖/修改。仅真正 Linux package router 支持 recover-chat 时提示已有帮助命令，独立备份需要明确取回选择/确认；不自动访问/恢复。真实同一 stock UI/实际 help/独立新目录同 ID 正文、原 bytes/mode/单文件目录不变，代理真非root37/37（11.048秒），端口占用、锁和损坏原分类保留。
- Windows 安装 owner 120秒超时诊断：该次实际根因尚不明。独立真实私有 Tk/WebKit/TLS 发现原直接 page.evaluate fetch Promise 无界（Playwright 8秒动作时限不约束），两条真实已计算403实际 hold；旧请求 8秒后仍 pending，新测试专用同源 POST AbortController 按原8秒中止含完整 body 读取、拒迟回包、不重试，放行后仅旧请求返回403。两独立 BOOT 请求、0额外 SEND/模型/DB 写，真实撤权旧 proof 同原范围且仍新鲜的解析拒绝、正常关闭均保留。新增固定 allowlisted 阶段/20、60、100秒等待标记不打印凭据/路径/正文；父进程原120秒期限及其他8秒门槛不改。代理实际最终10.941秒 witness；仅验收夹具，不宣称 Windows 超时已消失，待真实 Edge 日志。

## 12 月 24 日 aad7e85 后续托管复核

[aad7e85](https://github.com/timi233/dottttt/commit/aad7e85d863582bdc567c179a08de38774b40c0e) 常规最终 **5/8**。[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51571292403/job/159390385172) 2117项131跳过0失败（442.642秒），[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51571292403/job/159390385153) 2117项187跳过0失败（443.889秒）。此次 Ubuntu 实际全组完成，不再出现上版 Tk 销毁134。[两套 Linux 安装包](https://github.com/timi233/dottttt/actions/runs/51571292419) 通过。[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51571292403/job/159390384762) 真 arm64 2216项1858通过358跳过0失败（490.217秒）；[冻结 app](https://github.com/timi233/dottttt/actions/runs/51571292376/job/159390385052) 取消无执行步骤，不计本提交冻结包通过。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51571292370/job/159390384894) 普通2231项1558通过673跳过零失败（581.560秒），独立旧固定首写候选拒绝变化的 assistant_store.py，未重钉。[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51571292370/job/159390385069) 第12步真实 Edge 手机34/34（163.537秒）、第14步键盘32/32（153.018秒，包括原预览与KBD关联），第15步安装 PYZ/附件真源与浏览器前13组124/124通过。独立 owner+paired browser 子进程实际服务ready 11:14:50 UTC 后至11:16:50触发既有120秒父进程 timeout；无阶段或断言，不能归因为某段真实网络/模型/权限/锁，仍待具体诊断。开发安装包13,248,605字节 SHA-256 `7d2738c3f7c6dd92918c49dfa91d23942f10d68811494709ff4eafd6c83d79de`，未发行，普通 `workspace_not_proved`。尚非真 Win11 ordinary storage、真实 iPhone 续接、真实模型与签名/归档/发行验收。

## 12 月 24 日 托管失败定位与未定数量任务

**集成验收：** 根实际私有 Tk 草稿退出→历史顺序 11/11（6.955 秒），实际 WebKit 关联10/10（47.766 秒），全量精确复测 **2231 项、2078 通过、153 条平台或条件跳过、0 失败（503.326 秒）**。

- Ubuntu 的 Tk 退出134不是附件断言失败：新草稿退出3项实际通过后，运行同标题历史时，重复 Python3.12 Variable.__del__ 跨线程警告，最后 Tcl_AsyncDelete。独立真实 Linux Python3.13/Tk8.6 初始 fresh history8/8与顺序11/11偶然正常；诊断旧 selected-older 裸窗口销毁后闭包仍保留 root+9个 Tk StringVar，实际让后一个 worker 运行正常 GC 就确定复现同类 exit134。改仅测试夹具，在 owner 线程采用已有 launcher timer 清理/销毁/解除 trace/释放 view，闭包不保留、owner cleanup GC 后 weakref 必须归零。相同 worker GC 对照实际11/11（7.226秒），无跨线程 finalizer 或 abort；fresh8/8 3.095秒，顺序11/11 7.225秒。未关闭 GC 或吞掉异常，真实点击/HTTP/源身份断言不减，无生产代码修改。预装Python3.12/Tk9因本机缺可用字体在 Tk 初始化失败132，非 Hosted 同一环境；等待真正 Ubuntu3.12/Tk8.6。
- Edge 键盘工作台预览实际 5 秒内为空，不是关联写入慢：真实合法 `expected:null` 即附件数量未定的 collecting 任务，被 R40 新输入判断误拒。先用真实 WebKit 复现 GET200/null/collecting/正确标题但预览空，修为只接纳合法 null 或正整数，0、非法及飞书仍拒，原始摘要与 API、12秒/5秒门槛不改。两新增实际网页控制通过：正常单 POST，真实预览与关联各在5秒内；另一未定数量任务丢关联回执后在原任务明确上传和封存，`expected`仍null、原摘要匹配，同标签重载在 B 仅明确原 A 只读核对，单写、B草稿/焦点不变。根真实当前整组10/10、旧8例仍通过，等待 Windows Edge。
- Edge 手机键盘34项中33通过，旧断言要求后续 SEND/SEND/REPLY 而 R40 已改明确 Continue 一次空 BOOT；真实额外 BOOT200正确。只修测试，要求最后 BOOT 严格空JSON无 operation、原3请求同原编号、无额外发送/模型/历史。独立真实 WebKit 合成重试→键盘续聊同编号和焦点、空稿及准确请求序列1/1（5.011秒）、原撤权/过期1/1（4.26秒）。
- Windows 安装附件测试前13组124项全部实际通过；唯一 owner 测试旧line155要求撤权后仍可编辑，实际上 R40在续聊前真实空 BOOT403已拒。只修测试：exact 空BOOT403，禁用清空输入及旧回复、0 UI SEND。独立真实同源负控用当前测试会话首发仍未过期的旧 proof、新 operation，产品一致 strict-origin/redirect:error，真实 adapter resolver 同会话/旧proof比对成功但拒绝解析，actual403/no-store，仍一条合成 provider/会话记录。真实私有 Tk owner + WebKit/HTTPS/SQLite 两次对照通过；非实际 Windows 安装/真机结果。没有保存或输出 proof，无权限或 timeout 变化。

**既有独立真机验收补充记录（未执行）：** 从全新手机配对到精确同电脑会话续聊，记录人工步骤、是否需额外账号或隧道、断线/失回执后后台再开并只保留一次原发送和一次准确可查的持久结果、撤权或过期时真实界面行为。目标仍为 Dot 全产品体验；这是现有真机门槛的可观察指标，并非新增推送或外部服务要求。不用浏览器模拟冒充真 iPhone。

## 12 月 24 日 9ff5680 后续托管复核

[9ff5680](https://github.com/timi233/dottttt/commit/9ff5680021b159e219cc2d8889f6f4f2e035edcd) 常规最终 **4/8**。[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51566545275/job/159374478883) 2117 项187跳过0失败（429.946秒），[Ubuntu与Arch实际安装包](https://github.com/timi233/dottttt/actions/runs/51566545306) 通过；[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51566545275/job/159374478809) 实际 Tcl_AsyncDelete/exit134，未跑完，不计成功。[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51566545275/job/159374478354) 真 arm64 2216项1858通过358跳过0失败（498.732秒），实际 signed controls 保持；[Mac 冻结app](https://github.com/timi233/dottttt/actions/runs/51566545359/job/159374478771) 取消无步骤，不宣称当前冻结包通过。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51566545332/job/159374478800) 普通2231项1558通过673跳过0失败（594.054秒），旧独立首写候选严格拒绝改动的 assistant_store.py，未重钉。[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51566545332/job/159374479260) 第12步手机键盘33/34（146.641秒）实际多一个预期空BOOT200但旧断言拒绝；第14步32项31/32（156.689秒）真实未定数量任务预览失败；第15步前13组124项全通过，独立 owner 旧撤权条件不成立（9.441秒）；新修复见上，不承诺未跑的当前Edge。真 Win11 普通用户安全、真机配对同会话、真实模型、归档/签名发行仍未完成。

## 12 月 24 日 普通使用路径六项实际缺陷

**集成验收：** 首次私有 Xorg/HTTP/SQLite 全量 2231 项、2078 通过、153 条平台或条件跳过、0 失败（504.211 秒）。独立真非 root 安装随后发现新模块触及既有 112 文件上限；容量修复后完整精确复测 **2231 项、2078 通过、153 跳过、0 失败（496.180 秒）**。六项均有独立的真实界面/事务红转绿，而非仅静态推测。

- 工作台会话关联：原 A 请求已到后端但尚未提交，浏览器实际 12 秒截止后切 B、同源同标签重载，旧界面允许 B 再发请求抢先形成不可改绑关系。新在 POST 前只保存最多 16 条 `{kind,task,thread,epoch,digest}`，摘要含确切原任务投影和原会话；写入/回读失败、损坏或满时拒绝新写，不逐出旧编号。重载同一任务只允许明确原 A 只读核对，原摘要、同 epoch 且真实单一关联才清除；错摘要、缺失及跨 epoch 均不解锁，B 的草稿与焦点仍在。实际 WebKit 8/8（根集成 44.322 秒），旧 A 单 POST/B 零 POST、真实 A 持久，存储写/清失败、容量释放及独立 B 任务。原 5 秒与 12 秒不放宽。不承诺跨标签、后端原子 epoch 或稳定工作区身份。
- 普通 native 显式退出：旧实际 Unix WM_CLOSE 在 B 时不提示 A 隐藏的两份同名原件与未发问题，重开丢失。新默认取消退出，按所有会话统计未提交附件草稿，另区分登记尚未确认批次、读取中；用户明确确认且 loss scope 仍完全相同才退出。实际键盘取消后 A 的原件字节和问题保持；确认退出仍不持久化。实际已登记任务重开只显示同一 collecting ID/缺件，不重发文件或登记。Windows 主窗 hide 保持草稿，仅显式 Stop 警告；此为真实 Tk 中 Windows 入口的 Linux 夹具，不是 Win11。根相邻实际 14/14，代理 36/36；无强制信号、数据持久化或授权变更。
- 附件证据可读性：旧真实普通 TXT 与 TXT/DOCX 的固定合成回复，完整引用行/段混入未选中相邻字面值，用户看不出模型选中何值和对应位置。新严格从已核对实际原文 span 形成每组字面+位置（TXT 行、DOCX 段、XLSX 工作表与单元格），完整原文按原件顺序一次显示；未确认对象/条件与不能据此判矛盾的警告仍在，不把模型答案状态、错误或相邻值升级为结论。两真实普通链路红转绿，根专项 39 项 38 通过 1 可选 producer 跳过，代理单元关联 78/78、另真实 UI 3/3，无真实模型/密封盲测内容、语义准确率或模型默认升级。
- Linux 普通安装打开冷备：真非 root (UID1000, CapEff=0) 只读 0400 合成冷备原可恢复，旧普通运行失败前却新建 `.service-lock`，破坏单文件恢复。共享 Unix normal preflight 在任何 Tk/服务启动前拒缺 owner 读写位的主库及 7 种 companion，保持原字节/模式/目录，不 chmod 或删锁。真实原备份仍可 inspect/recover，实际新工作区同原 ID/消息且明确新发只到复制品。仅静态权限位，不是任意 ACL/path race 或 Mac 实机保证。
- 普通手机 direct 续聊：真实私有 HTTPS/WebKit 在已回复、浏览器缓存 SEND proof 尚未过期时，桌面撤权后旧界面仍绿且允许再输入，实际下一 SEND403 才清掉稿（未泄露模型或其他会话）。新明确「继续提问」先一次空 BOOT 核对：无正文、无自动轮询/重发，离线保持原回复只读，撤权/不同范围拒绝再输入。真实旧有效 BOOT 回执延迟也不能覆盖新连接。根实际 fresh/expired 1+1（3.934/3.527 秒）、代理 Node 13/13、Python 21/21；coordinated 入口不变，Edge 新断言待 hosted，非真机或真实模型。
- 普通 loopback 服务停机：旧真实 Backend POST reminder 已完整解析、在实际 schedule 前暂停，关闭提前释放服务锁；解除后 HTTP500、原记录不存在。新普通入口在验证/解析后到 storage 完全材料化期间持同一 owner 的 drain borrow，stop 即封新 admission；等待已接收实际事务完成再真实关闭 worker/Store/服务锁。真实单 POST/持锁/200、冷启精确 GET；实际未读完 header/body 的迟到 GET/POST 关闭后明确503/零写，已经形成回复字节的慢客户端不再占数据库。未改正常 timeout 或额外线程；专用 mobile/outbound/selected Unix/watch 不变，未启用归档。代理实际47/47（迁移前）和21/21（迁移后）。初次新增运行模块导致真非 root 安装清单 113 > 112，24失败3错误；修复将唯一 drain 实现放在已发行的 server.py，原源码实验 import 仅同身份 re-export，不安装 facade，保留 112 文件上限及原白名单，既有容量拒绝规则不改。实际旧 112 文件版本更新至新 112、回滚、卸载均保留原资料。独立同系统解释器非 root 私有 Xorg 43/43（27.300 秒），根精确候选复测 43/43（27.788 秒）；另隔离使用现有字体配置 43/43。无下载、无真实模型或公共端点。

## 12 月 24 日 4db460f 后续托管复核

[4db460f](https://github.com/timi233/dottttt/commit/4db460f80695fc5cc933dd5a7d19ed533c92097f) 常规最终 **6/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51556358932/job/159340442198) 2105 项、131 跳过、零失败；Arch [源码](https://github.com/timi233/dottttt/actions/runs/51556358932/job/159340441630) 2105 项、187 跳过、零失败；[两套原生安装包](https://github.com/timi233/dottttt/actions/runs/51556358958) 通过。

[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51556359001/job/159340442047) 全部通过：实际 Edge 键盘 32/32（153.767 秒），包括前版未及时返回的关联和首次发送；实际 Word 3/3（20.651 秒），包含同名三原件及多个服务生命周期。原时限未放宽。实际开发版 EXE 13,246,244 字节，SHA-256 `4cb4353c14a16568b5eada4529213db22621c1ddcb26260b1bb5eba816da696d`，非正式发行。此前提交延迟的具体原因仍不明；一次通过不证明 Win11 普通用户存储。安装版普通工作区仍为 `workspace_not_proved`，不可开启配对。 [Windows 源码](https://github.com/timi233/dottttt/actions/runs/51556359001/job/159340441707) 普通 2219 项、1553 通过、666 跳过、零失败（682.736 秒），但独立固定首写候选在执行前正确拒绝变更的 assistant_store.py（未重钉）。整个 verify job 因此失败，不能计为常规全通过。

[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51556358932/job/159340442157) 真 Apple silicon 2204 项、1851 通过、353 跳过、零失败（522.783 秒）；新的真实签名 metadata 三阶段 close-wins 负控均执行通过。此次 [冻结 app](https://github.com/timi233/dottttt/actions/runs/51556358917/job/159340441559) 取消，无执行步骤或日志，仍不能视为当前冻结包通过。Mac 归档未开放；真实手机、真实模型质量、Win11 普通用户保护和发行门槛继续阻塞。

## 12 月 24 日 工作台关联、附件操作与安全启动/恢复

**本轮集成：** 修复旧 Node fixture 后精确重跑私有 Xorg/SQLite/HTTP 全量 2219 项，2066 通过、153 条平台或条件跳过、0 失败（492.352秒）。实际 WebKit任务关联5/5，实际 Tk附件33项32通过1跳过，真实Linux恢复25/25，Windows启动相关48项45通过3跳过（合成目标），只读 bytes26/26，真实回环 drain相关14项13通过1跳过。

- 普通 Web 真实红：A 会话关联 POST 已收请求但实际 SQLite 写前掉回包、尚未提交；切换 B 后旧按钮可发第二 POST，B 先持久绑定而无法改绑（实际2.545秒）。新当前页固定原任务+原会话+最后观察服务 epoch，原12秒 actionRequest，未知只允许准确原 A task-links GET，空/错编号、观察到服务变更均不解锁/不跨 epoch确认，不改变当前B、草稿或焦点。正常真实 exact POST 回执后显示确切 href 并标注“已关联 · 任务状态待刷新”，不等待列表、不编造任务状态；后续 scoped list 核对，不抹去兄弟链接，精确焦点保持。根真实 WebKit5/5（23.144秒），快合成真实点击至 DOM 6ms、后续列表独立hold，实际12秒超时、迟 A 回执、epoch 更换，以及错/缺/正确读。**同页保护，不是跨重载或原子 workspace epoch 前置条件**。 根首轮全量2219项中1项旧 Node 词条投影夹具失败，独立复现是抽取的实际 renderer/loader 新依赖 `confirmedAttachReceipt`、`document.activeElement` 和 `contains`，旧 VM 缺字段被原 catch 吞。补真实 inline 无手工 receipt/无焦点初态和节点包含语义，原真实 HTTP stale projection、Detail、Word marker、跨会话及零模型全部断言不变；独立实际 Word pair 6/6。仅夹具增量。Windows 实际5秒尚无事务回执就不显示 href，保持期限与 COMMIT 耐久性，不能据此宣称实际 Windows已修复。
- 普通原生多附件两条实际红：重新加同名附件后重画仅恢复高亮、Tk active/anchor丢失，实际按 Down/Delete 删掉非预期原件乙而不是丙；会话 Listbox 已切换但虚拟事件未到时旧 Remove 实际修改旧草稿。新恢复准确 source_key 的 active/anchor/selection，删除前检查当前 visit 与 chat tab/viewable，真实物理键盘/同名3原件顺序 SHA和服务器 bytes，旧/新会话草稿分别保持。根原生相关33项32通过1可选 producer skip26.730秒。另R38同名旧批选择测试只在Linux导入私有 XTest/`/proc` helper，非Linux保留普通 Tk invoke 和所有原 scoped HTTP/错跨线程断言；新跨平台逻辑分支实际 Linux 对照通过，不声明目标 Windows/Aqua通过。
- Linux `recover-chat` 冷备份源旧 `O_RDONLY|O_NONBLOCK|O_NOFOLLOW` 在拒非普通文件前已打开真实 FIFO，独立进程非阻塞 writer 能真正连接。静态和原路径换位两个真负控，现先 metadata 验证普通/私有/单link/有界，`O_PATH|O_NOFOLLOW` 固定同一 inode stamp，再仅 `/proc/self/fd` 打开数据端并核对 fd 和原路径，拒绝原/换位FIFO、pin后换位及 O_PATH/proc 不可用，无路径 data-open fallback、未扩宽SQL/选择/sidecar检查。真实独立源路径和冷恢复等根25/25；代理真实安装源码恢复与两次确认冷开26/26（只用预装字体，无新 ELF 包或下载），原备份字节不变。
- Windows 普通启动静态缺口（真实仅私有 Linux synthetic launcher）：主 DB symlink 让 Workbench 解析并将13张助手表、service-lock写到另一个真实合成 DB；app data目录 symlink 同样改写另一 DB SHA、创建锁。新直接 `lstat` 拒绝非普通/重解析主 DB 与直接 app/vendor/data 目录 link/non-dir，先于 Backend，真实负控目标字节和目录 inventory 不变。根48项45通过3平台跳过；这只证明静态拒绝观察到的对象，不证明任意祖先、竞争换位、Win11/NTFS native 连续 handle custody 或冷开可信身份。
- 实际 Word 3 次服务重启 test fixture 原复用一页和可变origin；旧实际 Workbench 2.5s GET 跟到新端口阶段被 guard 截获。独立真实私有 WebKit 对照1次旧 origin GET，实际导航 about:blank 后>3秒零额外旧读。新测试同隔离浏览器 context 各次新 page/固定 exact origin、page.close先于对应真实 service close，累积准确单create/三上传/单Word核对，保留零outside/error、不白名单旧地址，来源/段落/重启下载断言不减；源码相关5/5，真实Edge新验收待跑。
- Mac 只读输入备选源级实验：已有明确由使用者提供的纯文本或不可变 bytes（UTF8/≤1MiB，不获取文件路径/URL/剪贴板、File/Blob chooser不作为原生regular FD获取证据）；严格既有 codec，预览 generation+精确byte snapshot单次确认，取消、换值、迟到解析、越界/非合法UTF8/额外 metadata拒绝。只输出 literal title/roles/text，无执行/恢复/会话/记忆/authority。根相关26/26；独立实际私有 ephemeral WebKit textContent合成恶意样式文本只得Text node、零链接/脚本/元素/HTTP/HTTPS/file请求。仅传入字节摘要非原始文件 provenance，不装包、无普通 Mac reader 解禁。
- 另真实 Linux 私有 actual `server.serve` 源级 adapted fixture：真实提醒POST已提交但hold响应，OrdinaryRequestDrain封新 admission，先实际排空请求、再实际 scheduler退出和 Workbench worker join，同一 service owner持Pin+真实独立SQLite writer lock与service-lock、固定合成 child目录/token，实际B后等待真正退出。两个已accept但未读完headers的真实POST分别在child held与监听器关闭后完成均拒绝、无新 draft/action。真实原ExitStack关闭后普通shutdown CLOSED与归档unknown严格区分；普通关闭0 child。根14项13通过1无Tk display skip，代理28/28；仍为隔离单向适配器，不是正常GUI/optional transport owner迁移、在线导出、实际archive写入或Mac签发。

## 12 月 24 日 449f2ac 后续托管复核

[449f2ac](https://github.com/timi233/dottttt/commit/449f2ac9a627ee6a212fdce2e4f167c8250c9d25) 常规 **4/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51549972583/job/159319354256) 2084项131跳过、Arch [源码](https://github.com/timi233/dottttt/actions/runs/51549972583/job/159319353833) 2084项185跳过、0失败；[两套安装包](https://github.com/timi233/dottttt/actions/runs/51549973048) 均有真实冻结归档与逐条合成模型控制通过。Mac [源码](https://github.com/timi233/dottttt/actions/runs/51549972583/job/159319354389) 与 [冻结包](https://github.com/timi233/dottttt/actions/runs/51549972527/job/159319353252) 均因未取得 hosted arm64 runner/容量限制取消，无执行步骤/编译证据，非新产品失败；上一版实际成功不能冒充当前。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51549972539/job/159319352998) 2198项，659跳过，1错误（新增旧批附件真实 Linux XTest fixture 错调用 `/proc/self/net/dev` 于 Windows），另旧固定首写 pin 正确拒绝；无重钉。[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51549972539/job/159319353599) 第8步原生窗口/重启菜单和后续安装通过；实际无进一步菜单失败，但未提供早期等待的具体归因。实际 Edge memory、proactive crash、审批通过，键盘31/32：`test_workbench_keeps_exact_task_focus_through_poll_and_keyboard_navigation` 原5秒条件没有关联 href，实际 POST 已到 backend `link_chat_task` 的唯一 COMMIT (server.py:991) 尚未返回，未见响应或后续 GET，物理控制 dispatch true/page error0；未确定其他锁持有人或 I/O 原因，不可将未确认事务误称已关联，也不放宽5秒或耐久性。第20步 Word recheck 2/3，实际功能断言前均通过，但一个回环旧端口 `/api/tasks` 被 outside guard 捕获；原测试三次不同服务端口复用同页和可变 origin，旧页面轮询可跨到下一服务阶段，具体修复见本轮。候选 dev .exe 13243127B SHA256 92f5adb5b5b9dbcb94439cc96740eeffae71a26520167e4c0adda917b4eacad0，尚未发行；普通 workspace_not_proved，无真 Win11普通账户或真实手机。

## 12 月 24 日 刷新后撤回保护、所选附件与生命周期门槛

**本轮集成：** 私有 Xorg/HTTP/SQLite 2198 项，2047 通过、151 平台或条件跳过、0 失败（499.041秒）。根最终真实 WebKit 9项撤回（58.201秒）、4项提醒创建（9.350秒）、4项跟进创建（9.693秒）均通过；实际 Tk25项24通过1跳过；真实非 root 37项29通过8 Mac-only skip；Win portable profile25/25、menu42项32通过10跳过。

- 真普通浏览器 R37仍在12秒实际 abort、旧撤回尚未提交时重载可点击旧计划，实际相同编号两次 POST（14.752秒红）。新同源同一标签页 sessionStorage 仅保存最多16项 `{kind,id,epoch,digest}`，SHA覆盖准确原ID/原服务 epoch/原正文和时间；无明文、不会在重载/重启后自动 GET精确或POST。明确撤回先保存并回读最小指针及核实浏览器最后观察的 epoch，写失败/容量满/损坏/未知拒绝新写，不驱逐旧指针。在同原 epoch 才可凭精确终态清除；读到计划、缺失、错 ID/摘要或读取期间 epoch 改变仍锁原操作。实际4次同源服务/SQLite 生命周期：缺失/同 ID异文、原DB完全相同内容的克隆后来撤回、原DB仍计划，跨 epoch精确终态只确认当前服务，原编号保留，回原 DB 仍不能重复撤回。真实摘要期间观察到 epoch 变化0 POST，旧 epoch 迟到读不清除，清除失败仍只读。正常兄弟提醒可操作；无后端 API/12秒/权限变动。**不是跨标签保护、稳定工作区身份或服务切换时后端原子前置条件证明**。 并行根真实浏览器初次8/9，触发竞态复合检查失效；独立真实 MutationObserver 对照3/3表明原未知提示确实先出现，随后正常列表通知将全局提示改为“有新通知”，实际单POST/只读卡/摘要保持。测试同步真实 HTTP 400 与 overview 屏障，先断言原未知信息、放行后独立断言新通知和待核对卡并存，再显式 GET 证实实际已触发未撤回；重复真实局部5/5。仅测试增量，无产品或截止变动。
- 普通 Tk 展开同会话附件记录选旧批，原 toolbar “查看附件任务”实际打开最新批另一个 UUID（同名原件红）。新展开时“查看所选任务”只走当前批、明确一次原会话 scoped task-links GET，再核实同访问/卡片 revision、真实当前所选及有效非 collecting 状态；未就绪/错 ID/切换/延迟 A→B→A 不打开其他批；最新还 collecting 不影响明确选旧已完成批。收起记录仍使用既有显式已确认上传/续传回执；无自动读取原件、下载、模型或后台行为。实际物理空格键、同名两批、提前未触发 selection 事件、跨线程选取与同访问切换。根实际25项24通过1可选 producer skip（15.635秒）。
- Windows 安装测试窄修：同一真实可见 HWND 在原25秒预算只允许观察菜单尚未挂接或初始准确命令未出现；已有 HMENU 脱离/更换、异 HWND、重复命令、禁用/不合格叶立即拒绝。唯一启用命令必须立即再观察完全一致，复核活进程及截止，才一次原生 PostMessage；不重发，后续面板共享原截止、不可凭模拟结果声明真实 Windows 原因已解决。独立模拟 Win32 struct 实际解析、0.16秒真实 wall-clock 延迟及负控56项53通过3平台跳过；根相关42项32通过10 native display/OS skips。本次仅 fixture，不改正式菜单、权限或验收门槛。另独立 source-only Win11标准用户/默认 profile 证据筛查，严格复用 Win11/x64/主令牌/无管理员链接/本地交互条件，原生 GetUserProfileDirectoryW 同一 TOKEN_QUERY handle，TokenUser/TokenId/AuthenticationId/ModifiedId 两次观测；4 原生 KnownFolders 对应3继承变量、固定 NTFS非reparse目录同卷不同ID、两次完全一致。Win10/Server、过滤管理员、未知/变动、重定向均拒绝，只返回候选进程 profile context fixed status，无 authority、不打印路径/查看用户数据。根合成25/25；真实 target 无授权或未验，普通安装首写/冷启动不因此开放。
- macOS independent source-only marker 新增 M/claim/A 三段：验签、目录检查和真实 wait 在锁外，rights+claim+固定 synthetic token 各自与 close 共享短状态锁，一次实际 nonblocking send（CPython EINTR可自动重启，无应用级补写/重发）；close先获胜时证实真 C EOF 55/57/56，分别未送权、已送权无claim、已验权无token；send先赢不能撤回已送内容，必须保持实际 lease 至真正退出；短写/阻塞/异常保持未知。满 socket buffer 实际负控，未增加真实 writer/产品接线；Linux实测8项重复6轮48/48，新3项实际Mac待正常CI。
- 独立真实 Linux 服务 drain fixture：Workbench `.service-lock` SQLite 连接 thread-affine，创建、Pin lease、顺序关闭由同一 service owner。实际 Workbench/Inbox worker、真实 Store.tick scheduler（测试实施同逻辑非真正 HTTP server）、真实 Markdown preview/普通 Store 先封准入，等待已经入场的调用与两线程真实 join，才送固定合成正文/目录。独立 main SQLite writer 与 `.service-lock` 实际 BUSY 直到真实子进程退出、依序 Workbench runtime→Markdown→Store→Pin→service-lock 关闭；中断任务可能留 running，真实冷启动标 interrupted failed、不自动重跑；正常已完成任务、提醒保持。关闭先于 admission 0 child。实际 Linux总相关37项29通过8 Mac-only跳过4.159秒。仅单向停止独立服务，无真实在线导出、HTTP/GUI/所有原始引用迁移或 Mac writer/reader 已安全。

## 12 月 24 日 873e951 后续托管复核

[873e951](https://github.com/timi233/dottttt/commit/873e951876ef3969b28f25dc550fa0857fb92465) Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51544833103/job/159302293636) 2065项128跳过、Arch [源码](https://github.com/timi233/dottttt/actions/runs/51544833103/job/159302294023) 2065项175跳过、0失败，原生 [Ubuntu/Arch 安装包](https://github.com/timi233/dottttt/actions/runs/51544833053) 有实际冻结归档及逐条合成模型控制通过，[Mac 真冻结应用](https://github.com/timi233/dottttt/actions/runs/51544833046/job/159302293618) Apple silicon、LaunchServices 显式工作区、3次实际可见 Aqua 进程/同会话3条消息、重复拒绝、占用端口保持，实验归档确认未安装；仍非正式签名发行或真机手机。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51544833058/job/159302293257) 普通2179项、1530通过649跳过0失败792.855秒，E2E 通过；固定首写旧 pin 正确拒绝，未重钉。[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51544833058/job/159302293708) 第8步在显式 QA 私有目录普通 EXE 冷重启时首次手机续聊菜单检查失败，不到原25秒等待，报“installed readiness menu not stable, unique and enabled”；后续真实 Edge 测试均未执行，不能沿用前版当新提交通过。若无细粒度 Win32 诊断不能判定是未挂接/缺命令/重复/禁用或身份更换。源码 title 先设置，完整菜单后构造且原首次读取立即执行，存在可解释的夹具时序缺口，尚非实际根因证明。

[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51544833103/job/159302293957) 真 Apple silicon 2164项、1825通过339跳过0失败482.555秒，实际 HTTP/Tk 与 handoff通过。5个新真实 signed metadata wait 联合控制（正确 pin stage27/0、错误 pin stage6/-67050）全部实际通过：坏 token、close 异常仍 wait、真实目录+token 后移动路径拒绝、真实 pending 直到 exit 保持 Pin/SQLite、错误 pin不送目录/token。仍为无发布/真实归档正文的合成测试。标准最终 **6/8**，Mac 两项及 Linux 四项通过，Windows 两项明确失败（旧 pin 和新菜单现象）。

## 12 月 24 日 提醒撤回回执、原件范围与首写/超时实验

**本轮集成：** 私有 Xorg/回环/SQLite 全量 2179 项，2038 通过、141 平台或条件跳过、0 失败（494.907 秒）。新增原生非 root 控制在映射 root 环境故意跳过，独立真实非 root 27 项22通过5 Mac-only 跳过；真实 WebKit 13/13；实际 Tk 附件专项31项30通过1跳过。

- 普通桌面 Web 提醒撤回：旧真实 WebKit 同名不同日期两条，第一条 POST 已实际 commit 但回包丢失、列表503；仍显示旧撤回按钮，真实收到同编号第二次 POST（2≠1）。新当前页一次提交丢回执进入原编号只读核对；读到仍计划也不得解锁重发。准确原 POST 回执可确认，旧接口未给出真实撤回时间时不编造；准确 GET 可核对已撤回或已触发，后者保留实际通知、不假称撤回。旧列表、错编号、会话变化不覆盖回执或草稿，保留兄弟控件焦点。根真实 WebKit 撤回 5/5（34.539秒，实际12001ms超时且原后端仍未 commit）、创建4/4（10.046秒）、关联跟进4/4（10.375秒）。实际同源同标签重载仍只有1次旧写、零自动 POST 和精确 GET；当前页待核对标记不持久化，重载后仍未 commit 时旧计划可见，**不声称防止重载后用户再次手动点击**。真实 Windows Edge 新结果待验，不改12秒限制、后端或数据表。
- 真实普通附件答复之前仅显示“附件 N”出处，没有留存本次已授权原件顺序，两个同名长文件无法直接确定引用对象。成功的原文片段/逐份字段卡追加该次问题原文、最多8件获批顺序全名及完整 SHA-256；明确未引用不能视作无证据。清单从本次已验证不可变 preview 取值，不从模型推断，不新增读取/发送/持久记录。失败、不确定与历史不渲染此范围；实际切换新会话销毁范围，重启只显示原状态不重发。独立真实私有 Tk/Xorg 320×310及600×460 物理 PageDown/End 逐一读完整长名称、摘要及只读关闭焦点；根实际相关31项30通过1可选生产器跳过（39.524秒）。仅证据可用性改进，不提高语义盲测分数。
- Windows 固定候选仍冻结。取历史两份精确 PRE 并原 patch 核对三份 POST 字节，新旧 isolated scratch 分别运行真实 SQLite，而非混用旧 store 与当前 API。现普通与实验注册首写38条 `sqlite_schema` 完全相同；current 普通 Workbench+Store+Markdown 与实验 composition 76 条逐字相同。旧/新各首 DDL、末 DDL、COMMIT 真实 authorizer 拒绝回滚（6项），TEMP/ATTACH 各自拒绝（4项），独立进程实测 pending 锁、未提交 catalog、真实暂存 journal 与回滚/commit 清理、连接同一身份、关闭 app 后 lease 仍忙直到 owner 释放。根独立 opt-in 核对通过；未改变历史 pin，不是 Win11/NTFS 或正式首写资格。真实普通 KnownFolder 仍未证明持续 no-delete handle custody 及冷启可信来源。
- 新独立 Linux 非 root owner 见证 7/7，真实目录 SCM_RIGHTS、FD_CLOEXEC、固定合成正文和 child ACK 后仍活；关闭 M/A 前后阻止后续目录/正文发出，普通 NativeTextOwner 入口、关联旧确认及申请隔离，独立 SQLite 锁至实际 Popen.wait 后仍保留，按 NativeTextOwner→Store→Pin 关闭。迟到、异常及移动路径均未知或 retired；实际普通服务全部 owners/scheduler/UI 未统一接线。无真实模型/用户数据或生产归档。
- 另一仅源码实验联合 v2 与真实目录权能：独立编译宏 C marker（非 APFS writer），M 后验证签名运行态才送2个新建临时目录 SCM_RIGHTS 与固定范围标签，A 后再次 attestation 才送固定合成 token，B 后 native wait(20ms) pending 保留同票据，关闭 quarantine、独立 SQLite 锁、迟到 C marker 均不能释放 lease；只有实际终止才解除。路径换位与坏 token 拒绝；独立 peer 发现 socket close 异常会跳过 wait，已用嵌套 finally 修复并注入真实关闭后 OSError，实际 EOF code53、再次借用拒绝、显式允许 wait 后才终态。根真实 Linux 非 root 相关27项22通过、5 Mac 跳过；新原生 Mac 5项尚待实际正常 CI。联合实验只证明 B 后隔离，不宣称 M/A 前关闭与传权串行；非真实归档写入、签名发行、进程执行前原子身份或 Darwin ambient FD 证明。普通入口继续禁用。

## 12 月 24 日 d630266 后续托管复核

[d630266](https://github.com/timi233/dottttt/commit/d630266d6aadcdc18bf85e9440be040aa1d7e127) 常规 **6/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51539125742/job/159283495643) 2049 项、123 跳过无失败；Arch [源码](https://github.com/timi233/dottttt/actions/runs/51539125742/job/159283496010) 2049 项、159 跳过无失败；[两套安装包](https://github.com/timi233/dottttt/actions/runs/51539125666) 均有实际冻结归档和逐条合成模型回环通过。真实 [Windows 安装](https://github.com/timi233/dottttt/actions/runs/51539126051/job/159283496440) 全部通过，真实 Edge 记忆及下一稿保留通过，键盘32/32（151.795秒）；候选13242926B、SHA256 ab7b068d215dc87cc24009591185bb961a5ce477c29ca7ee48215a341659bc2f，dev0.2.0，尚未发行。Windows Server 2025 仍无普通 Win11 标准用户首写/恢复证明，`workspace_not_proved` 不会开启配对或 TLS；预建专用目录不能当普通首次创建证明。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51539126051/job/159283496065) 普通2163项、633跳过、0失败（765.846秒），真实 E2E 通过；仅固定首写旧 pin 正确拒绝，未重新钉 pin。独立源码复核精确旧/现 `assistant_store.py` 9993f641…→a6be5e66…、`server.py` caadf42e…→aafcd174…；真实首写新增 native turn provenance 表、Workbench 原 autocommit 改事务，且当前 `assistant_api` 依赖旧固定源没有的 `OFFLINE`,`memory_create_id`。不能混用旧 overlay 和当前依赖或机械 re-pin。

[macOS 源码](https://github.com/timi233/dottttt/actions/runs/51539125742/job/159283496014) 真 Apple silicon/Aqua 2148项、1820通过、328跳过、0失败（511.044秒），旧正常入口及 handoff 通过。实验 V2 实际原生4/4：静态错误签名 stage6/-67050 拒绝，正确 stage12/0→27/0；同票据经过截止仍 live、独占实际 wait、非零退出与 stale refusal；普通 flag off 断言通过。仍为无目录权限、无正文 marker，未接入产品。[冻结 app](https://github.com/timi233/dottttt/actions/runs/51539125690/job/159283495518) runner 容量未分派取消，不计新提交原生冻结通过，也非实际产品失败。真手机接力、真实模型语义质量、普通 Windows 私有存储、Mac 原生目录权限与 archive reader/发布签名仍未达门槛。

## 12 月 24 日 记忆截止、附件问题空白与 Mac 超时实验

**本轮集成回归：** 私有 Xorg/回环/SQLite 全量 2163 项，2038 通过、125 条条件或平台跳过、0 失败（495.667 秒）；独立真实 WebKit 3/3，真实 Tk 附件专项与邻近 36 通过1跳过。独立非 root Linux Pin 控制 11/11（Mac 14 条平台跳过）。

- 上轮真实 Edge 记忆迟到回执诊断：47ms browser request/route hold/fetch、78ms 已提交正确 200，12047ms net::ERR_ABORTED，原 fetch clock 12002ms signal abort/12003ms AbortError，12125ms 下一稿标记及代理 fulfill。故 12 秒真实截止正确。夹具 live exact-name 定位“保存记忆”，产品 pending 同一按钮实际改名“正在保存…”，is_disabled 在旧名字恢复前等待，标记在该 probe 之后，实际 fill 时间先前未单测。改为稳定 submit 控件，并分别断言 pending/idle 精确名称与 disabled、记录 fill 后立即时间、必须在原 12 秒前释放真实上游响应、真实 headers 200 且无 abort，原始两条独立 ID、原文、草稿、整行冷重启核对不放宽；生产不变。根实际 WebKit 3/3（34.463 秒）：保持回执3.178秒真实200、按钮正确地 pending/disabled，下一稿保持；12.057秒实际 abort、只读核对；新真实同源同标签冷重启12.068秒实际 abort，迟到响应不能确认、原未确认指针/未发送编辑保留，后者未提交；旧 HTTP/socket/SQLite 真关闭、新 epoch 同一端口打开，页面只保留摘要指针，无明文，明确一次 GET 才核对原行，两个服务生命周期共 1 POST / 1 durable row / 1 explicit exact GET，刷新不复活、不重播。独立真实 XTest（5.093 秒）：原 POST 已持久20.2ms但响应扣留且普通 overview HTTP 同时扣留，焦点仍在编辑器，Ctrl+A 逐字输入下一稿耗322.9ms、开始后485.2ms完成；pending Enter 不重投，独立精确 GET 核对原行，原回执释放后1.993s显示确认且焦点及下一稿不变，明确下一次 Enter 才产生不同 ID。此为私有 Linux/WebKit，不冒认目标 Edge；等待新 CI。
- 普通附件一次性问题已允许内嵌 TAB 且精确 UTF-8/hash 发出，但旧 typed 和 TXT 回执检查硬拒合法问题，导致正确的有出处固定合成回复仍被 withheld，消耗一次授权。旧真实 stock Tk/Xorg 两条同构（混合 TXT/同名 DOCX/XLSX、纯 TXT），各一次真实 synthetic HTTP POST、exact 问题和 withheld 已持久，不能自动重发。新只对已准入问题的 TAB 字符放行，原字节/hash 不归一化，候选值、出处、原文和控制字符检查不放宽；带 TAB 的纯 TXT 问题只允许原文片段，不新增字段一致结论。错误 hash、值/locator 中 TAB、CR/NUL/VT/FF/bidi/U+2028 等仍拒绝。根实际混合/纯 TXT 两条真 Tk 重启无重发，邻近37项36通过1条件跳过0失败（4.000秒）。另独立私有 synthetic 1–8 槽 JSON/GBNF 共16实际固定 HTTP：有序原文、同名不同原件、locator 和请求 hash 完整；缺失/倒序/改 pin 拒绝、隐藏 Word/公式 XLSX/坏 UTF8/超单元限制四项无 socket；未改原件解析或提示词，非真实模型语义正确率，不访问留出题或金标。
- Mac 归档实验仍未安装。新增仅 PA_ARCHIVE_TIMEOUT_FIXTURE 编译旗标的 Swift v2，重用严格原签名 launcher，内部保留 Run、单调不回绕 ticket、锁外等待原 Process termination semaphore，pending 保留原 ticket（不写状态/不消费），仅真正观察退出才单次消费；错误、并发、旧票据不等同终止。正常 v1/bridge/产品不变。新 hosted 测试只用签名无权限 marker 子进程及 socket，绝无目录 SCM_RIGHTS、归档正文或用户数据；正确/错误 pin、pending 再 wait、非零正常退出、并发唯一消费，另旧构建不能导出 v2 ABI。实际 Linux C marker 3/3（E=0/F=37/EOF=45），Swift/Apple SDK 及 5 项 native 证据均尚待 routine Mac 源码执行。非零正常退出不是 native uncaught signal 证据；launch/attest 仍持锁，非完全 UI 非阻塞 API。
- 独立 Linux 非 root 真实 NativeWorkspacePin 单一 owner 测试 7/7：worker 在同一线程实际持有/结束原 pin 目录租约，UI 小锁 busy refusal/close quarantine，不冒认 SQLite 可关闭，不暴露 FD/Popen、不唤醒第二操作。确证 child exit 前（包括 marker 完成但未取 wait）不能释放 lease，实际独立 SQLite writer 锁在 deadline 及真实退出后均 BUSY，直到原 owner 合法关闭；真实 abnormal code33 为 UNKNOWN、目录移动/还原不复活 retired pin。根真实非 root 25 项11通过14 Mac 条件跳过；其中现有4+新7真 Linux 通过。非 root 控制在私有 Xorg 映射 root 刻意跳过。真实产品 raw pin 当前仍可绕过测试 adapter 并阻塞，所有入口及关窗必须统一所有权，不能假设 kernel I/O 有界。未连接 Swift v2 到工作区，未放开产品、签名发布或 Mac reader。

## 12 月 24 日 ce0bd9c 后续托管复核

[ce0bd9c](https://github.com/timi233/dottttt/commit/ce0bd9cf32394bd2e7e26e2127d643f80c9b3bff) 常规最终 **6/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51534549857/job/159268594826) 2035/118 skip，Arch [源码](https://github.com/timi233/dottttt/actions/runs/51534549857/job/159268595347) 2035/147 skip，0失败；[两套安装包](https://github.com/timi233/dottttt/actions/runs/51534549829) 实际冻结 archive 与 one-shot controls 皆 PASS。Mac [源码](https://github.com/timi233/dottttt/actions/runs/51534549857/job/159268595436) 2134/1813通过/321跳过0失败504.381秒、真实旧源码安装流程与 handoff pass；[冻结 app](https://github.com/timi233/dottttt/actions/runs/51534549882/job/159268595759) 真 arm64 LaunchServices 三次可见 Aqua、同会话三条、重复实例拒绝、占用端口保持、归档实验未安装。仍非正式签名发行或真实手机。

[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51534549749/job/159268595094) 上轮 Word 第34行的 5 秒条件所在实际安装测试已通过；安装/重启/卸载、后续真实 Edge Word 3/3、inline 各1/1、审批通过，记忆脚本第14步诊断为上文真实截止；非整体安装通过，后续键盘全组未完成。一次候选 13,237,222B SHA256 84ed877c39aa7c5ad8aa980a4c41d891c74b57789dd14f61803152a89d180bfc，未发行，普通 workspace_not_proved。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51534549749/job/159268594500) 2149/1528通过/621跳过/0失败610.667秒，真实 E2E HTTP/Tk 通过，旧固定首写 pin 在 stage 前拒绝 assistant_store.py base changed。没有重新钉 pin 或额外执行特殊 workflow。仍不是 Win11 标准用户本地工作区保护证明。

## 12 月 24 日 文档整批排队及回执延迟

**本轮集成回归：** 私有 Xorg/回环/SQLite 全量 2149 项，2036 通过、113 条条件或平台跳过、0 失败（497.157 秒）。独立非 root FD 见证 4/4；实际 WebKit 3/3。

- 真实 Windows 安装测试 Word 同名三件自动收齐后 5 秒验收失败，DOM 从“收集中”到“已排队”，未测得实际 worker 状态或接收时间。私有 Linux 实际同步对照，最终上传持有回执锁 200 ms（独立 SQLite 已确认三件持久排队），旧 worker 锁内唤醒后 50 ms 领取失败，释放后 850.05 ms 才实际领取、852.75 ms 终态；新锁释放后唤醒，释放至领取 0.65 ms、终态 6.89 ms。保留 fallback 和写事务，持久写后即使回执读取异常仍唤醒；失败事务不唤醒，关闭后队列冷启动只处理一次。新专项 5/5、相关 56/56，根集成 5/5。受控 race 修复，不证明 Windows 原因。
- 独立真实 WebKit/HTTP/SQLite 旧列表 GET 夹具：三份同名合成 Word 正确 complete 落盘（169.5 ms），旧列表响应被扣留，用户 5 秒仍“已排队”且无完整引用。新确认自动收齐后的当前精确任务独立短读（最多 6 次、500 ms 间隔、单请求 1.5 s，切换/隐藏/终态/不匹配/失败停止），核对任务 ID、指令、数量、原件顺序/哈希/状态与结果 manifest；无 POST、无重跑。旧列表 epoch 不覆盖新终态。根集成实际 worker durable 164.9 ms，完整 Word 结果与引用 569 ms，精确读取 running/complete 共两次；错 ID 停独立读取且普通列表可恢复，切换新编辑器旧回执不侵入，释放旧列表不回退，实际同名第 2/3 份原文定位正确。根私有 WebKit 3/3（13.954 秒）；Windows 原 5 秒条件不变，待实际 Edge。人工每份持久提交延迟 1.4 秒、worker 两次更新各加 0.467 秒时真实终态 5.164 秒；外部 RESERVED writer 持 0.6 秒时最后事务等 0.633 秒且仍 2/3 收集中、零通知，释放后 1.212 秒终态。每份上传独立持久回执，不为提速合并事务或放宽耐久性，也不是实际 Windows 磁盘诊断。
- 新真实 HTTP/SQLite 进程边界完整性 3/3（根集成）：封存三原件、未领取时停止，冷启动原 ID 生成两份准确 Word、单次完成通知，重复事件/槽位不增加写入；实际子进程两份 Word hash 已产生但未发布时中断，冷启动原任务失败、单次失败通知、无结果及自动重跑，明确新 ID 才生成正确两份并保持重启。封存队列同名原件 raw 损坏拒绝发布，单一失败通知跨重启。仅自有合成目录和 child，不改生产恢复逻辑。
- Mac 归档依旧 NO-GO。新增 Linux 独立非 root 真实 child 目录 FD 元数据见证 4/4（根独立 0.269 秒）：刻意违反旧同步 lease caller contract，child 未退出时 scope 可释放并关闭 pin，child FD 仍有效；把 lock 留在 worker 则 current() 阻塞，child 真退出也要等 context 释放。纯合成 supervisor 由唯一 owner 持 disposable FD 和真实 Popen wait，前端截止 UNKNOWN、第二 begin/close 立即拒绝，仅真实退出才释放、原截止仍 UNKNOWN；异常退出 33 也不能标成功。子进程仅核验实际继承 0/1/2 与目标目录 FD，兄弟 sentinel 和空 DB 不变。私有 Xorg 映射 root 刻意跳过四项，非 root 实测单列。非 Mac ABI/生产接入或可信发布；仍需真实签名 native non-consuming wait、APFS after-rights/body timeout return、独立安全审查及普通入口证明。

## 12 月 24 日 3fa9cd3 后续托管复核

[3fa9cd3](https://github.com/timi233/dottttt/commit/3fa9cd3e1546bf6468a5a451e6b3be251720c7db) 常规最终 **5/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51530286939/job/159254742353) 2023 项/118 跳过、Arch [源码](https://github.com/timi233/dottttt/actions/runs/51530286939/job/159254742011) 2023 项/143 跳过零失败；[原生安装包](https://github.com/timi233/dottttt/actions/runs/51530286971) 两套实际 archive 与 one-shot 控件皆 PASS。Mac [源码](https://github.com/timi233/dottttt/actions/runs/51530286939/job/159254742314) 真 arm64 2122 项、1805 通过、317 跳过、0 失败（483.693 秒），另 offline handoff 成功。Native 首附件 8/8、首稿 7/7，既有 custody/writer 13/13、picker 4/4、handoff 7/7、identity 2/2；错误静态签名 stage6/-67050、正确 stage27/0、M 后目录移动被拒、live identity 12/0→27/0→25/-67050。Mac [冻结应用](https://github.com/timi233/dottttt/actions/runs/51530286948/job/159254742022?attempt=1) 无执行步骤且因官方托管 arm64 未获 runner、容量限制和内部错误取消，无本提交冻结包证据。

[Windows 安装](https://github.com/timi233/dottttt/actions/runs/51530286942/job/159254742089) 实际 word_identity_flow.py 第34行 5 秒未达已完成，实际已排队；安装启动及数据恢复通过，后续 Edge 记忆专项未执行。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51530286942/job/159254742481) 2137/1520 通过/617 条条件跳过、0 失败，普通 HTTP/Tk 阶段通过，后续旧固定首写候选 stage 前拒绝 assistant_store.py base changed。独立旧 overlay 重构哈希吻合但当前 store 与 server 都变化，新 native origin DDL（FK、CHECK、WITHOUT ROWID）及 Workbench BEGIN IMMEDIATE 首写结构已变，旧 startup 不变假设失效。不可机械重钉；需独立评审全部现有 schema、首写同 owner lease、later DDL rollback、精确两文件 identity、journal 清理与竞争锁，普通 Win11 standard-user 另证明。现有 Windows Server 2025 非目标 Win11 标准用户；未启动特殊候选。

## 12 月 24 日 记忆回执截止、首次附件入口及跨进程合成协议

**本轮集成回归：** 私有 Xorg/回环/SQLite 全量 2137 项，2028 通过、109 条条件或平台跳过、0 失败（486.271 秒）；新增首次附件8/8实际。独立纯合成协议3/3（48.379秒），不计入真实质量。



- 保持生产 12 秒 actionRequest、严格同源与一次性编号不变。真实私有 WebKit/HTTP/SQLite 对照 2/2（根18.701秒）：已提交回执持有3.018秒、真实响应200，确认原记忆而保留下一编辑；已提交回执持有12.102秒、AbortController实际中止，页面仍未核实、晚正文不能冒认，主动精确 GET 才确认当前原记录；仅一次 POST，无自动重发。旧 Edge 夹具先取 epoch，拦截仅记录不嵌套 evaluate，真实上游200精确 receipt 后只编辑下一草稿，直接交付原 APIResponse（完整元数据，不先 dispose），再独立读持久记录一致；原成功提示、下一草稿、新一份明确保存及重启两份独立记录断言保留。新增有限相对时间/status/abort诊断不输出正文/ID，无新实际 Edge 结论。原 Windows 超时或响应交付原因未测定。旧兼容飞书用例超时未归因实际锁，不增加飞书作为产品入口。
- 普通原生首态旧附件按钮实际 disabled，直接调用也不打开 picker；旧手工创建后，文件确实归属具体会话，不允许未绑定预选。新显式「新建会话并加附件…」是创建标题确认后才进入既有文件选择器的捷径，准确新ID/原会话访问/原稿/当前能力均核对，提交无模型或附件上传；文件选完再验证同一访问范围，从磁盘真正按顺序读取且原快照不被后续磁盘编辑改变。无文字先加附件、能力禁用、取消标题/文件、丢/错回执、迟到换会话或改变输入、嵌套 picker 切出再切回均不会错误读取、泄露或上传。原件归属新会话，其他会话无该文件；实际私有Xorg/HTTP新8/8及邻近39/39（41.091秒）通过，不是目标Win/Mac原生签名测试。
- 独立实际手机 WebKit/XTest 核对不需改产品：320/375实际配对、长文本已发送回复丢失后只核对原操作，读取丢失保持原控件、用户 Tab 后迟到结果不抢焦，按钮滚动命中44px以上；明确两条消息为两个ID，第一次只读重试同ID、不重发，全局记忆/其他会话/旧同会话未进入合成模型请求或手机页面，撤权清当前/历史显示，服务历史正确。单新见证1/1（6.607秒），现有过期跟进1/1（4.059秒）；未添加冗余生产修改，不等于真实手机/真实模型。

- 只作为未来真实会话 IPC 的纯合成证据：不构造真实 PinnedSession，不加载权重，不读取留出题；独立私有 Xorg 中每案新 OS 进程，现有真实 native consent 面板、实际一次性 `claim_send()`；父拥有固定 loopback 假 HTTP，对专属 AF_UNIX SOCK_SEQPACKET 每帧核对实际 SCM_CREDENTIALS、冻结 synthetic GBNF logical 与 wire digest/manifest/nonce；精确 grant 和写半关闭后才一次父假 POST，独立真实可见原文卡。根先发现真实窗口已存在但按钮未映射竞态，夹具等实际可见/有尺寸/可操作，不放宽原14秒门槛；修后完整三组3/3（48.379秒），18/18假POST及可见卡、第6案同意前死亡5发5卡13未发、发后死亡6发5卡12未发，后12无启动，9种坏pin/manifest/实际PID/nonce/重复键或grant/实际取消/已知死亡均0请求且核对精确拒绝原因；39个子进程及组全部退出。另一 agent完整3/3（49.726秒）和独立再18（24.157秒）。此测试不能证明真实模型安全迁移、可信子代码身份或最后存活检查到发送的原子性（仅已知死亡对照），正式真实监督器及授权未修改，v5真实0/18不变。

## 12 月 24 日 1cf6f1e 后续托管复核

[`1cf6f1e`](https://github.com/timi233/dottttt/commit/1cf6f1e00cbc490ea8a860045ea597a76bf6c743) 最终常规 **4/8**。[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51525832564/job/159240230469) 2015项118跳过、[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51525832564/job/159240230737) 2015项143跳过零失败，[两项 Linux 冻结包](https://github.com/timi233/dottttt/actions/runs/51525832585)通过。Mac [源码](https://github.com/timi233/dottttt/actions/runs/51525832564/job/159240230747) 和 [冻结应用](https://github.com/timi233/dottttt/actions/runs/51525832562/job/159240231166) 均取消，无执行步骤；官方 job 注解为多次无法分配 hosted arm64 runner、容量限制与内部错误，无本提交新证据。

[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51525832523/job/159240230575) 记忆脚本 `late_save_preserves_next_draft` 第295行失败于原保存提示：浏览器显示未确认、原下一份编辑仍在；在此之前真实上游一次保存返回200、原文和派生ID正确，独立已持久化记录断言通过。测试代理释放前的时长、浏览器信号 abort、HTTP 接收元数据未记录；不能断言实际 Windows 只是超时或仅测试错误。后续真实 Edge 审批仍通过，键盘组因前置脚本失败未执行。保持现有12秒真实请求截止与禁止重复保存，测试夹具精确诊断。Windows [源码](https://github.com/timi233/dottttt/actions/runs/51525832523/job/159240230866) 2129项609跳过、1错误：旧兼容飞书 intake 并发用例等待1秒超时，另旧固定首写候选 pin 拒绝；飞书不作为本产品入口，暂不归因产品共享锁或扩展旧能力。没有真Win11或手机验收。

## 12 月 24 日 Web 记忆与首次模型目标设置交互

**本轮集成回归：** 私有 Xorg/回环/SQLite 全量 2129 项，2020 通过、109 条条件或平台跳过、0 失败（476.191 秒）。首次原生草稿7/7实际；集成最终复测长提议及手机附件键盘各1/1（9.030、12.496 秒）。



- Web 手工记忆现走服务 epoch 与一次性创建编号派生的准确行 ID；发送前同一标签页仅保留 kind/epoch/id/digest，不保留正文或 nonce，摘要 await 后再次核对当前 epoch，服务变化不发旧请求。未知只手工 GET 当前原编号，不重发；实际现有记忆仍透明可见并标注、可以明确停止核对后再正常编辑删除。已观察到真实当前原行正文/created 改变或消失后，后续陈旧同 ID 原文和 GET 不能冒认；无效／缺字段／重复 ID 总览不是删除证据，保留有效现有列表，不把旧创建行压过真正新编辑/删除。故意重输同文需另一次独立编号。根实际私有 WebKit 5/5（12.194秒），相邻跟进4/4（10.047秒）、提醒4/4（9.152秒）、草稿及文件审批10/10（30.585秒）。原 Playwright 精确旧路由/载荷断言更新，保留次数和 if_match，待实际 Edge，无后台模型或历史记忆权限变化。
- 原生首次文字交互旧实际 Xorg/HTTP：未选会话且输入原稿后，本机模型目标按钮禁用；后来明确新建会话，原文留在不可见的 `typed[None]`。修复仅允许未绑定文字草稿去用户主动新建的、准确回执确认的全新 ID（不是列表旧行），首尾空格和换行不改变；首列表未知时拒绝创建并保留原文提示刷新，迟到回执、原稿改变、切换到其他会话、错误旧 ID 均不转移、不自动发送。已有偏好管理允许未绑定首草稿，但仅保存目标偏好，绝非本条发送授权。实际另一竞态列表尚未渲染选中行时模型按钮保持禁用，渲染完成再执行已有 scope 同步；错 scope 不启用且不得调用模型。新原生7/7实际，邻近43通过2 Windows特定跳过0失败（22.459秒）；合成观察 socket 零连接、零消息、零模型授权。无真实模型使用。
- 实际真模型 fresh-process 的接入仍为 NO-GO：现有 pinned 程序及加载映射、模型 PID/父 PID/本机对端身份、一次性 SQLite ticket/claim callback 都绑定同进程；不可 fork 或传递会话、绕过鉴定、把预先测试授权当作本次发送。未来单一父持真实模型会话并使用认证专属通道，每案 GUI 独立生命周期同步检查原来的授权票据与 DB，仅一次挑战及精确确认后经原路径发；任意断线/崩溃即停，完整分母，区分授权未发/发送无结果/完成，禁止重试。需独立安全实测及新模型授权，当前未改正式监督器或读取 v5 数据。

## 12 月 24 日 原生长提议及手机附件键盘可达性

- 真实私有 Xorg/Tk 基线：合法1297字待确认提议的正文 Label 请求614 px，在1280×800、768×600、700×500时将确认/拒绝整行挤出可见界面，实际34次 Tab 无法抵达，正文亦不可滚动。最小修复让完整原文保留于有界只读滚动区，底部先预留操作栏；相同内容刷新不重置阅读位置，新的提议从头展示。根实际1/1（9.000秒），三尺寸两按钮完整可见并可 Tab 到达；PageDown 真正读到1297字最后标记、键盘不能改内容，只有明确按拒绝才提交原 ID，0 次确认及0 新跟进；终态不丢、旧原生决策／过期／回执及重启8/8（21.769秒）。非真实 Windows 或 Mac DPI 验收。
- 私有配对 WebKit/X11 实际手机网页附件结果：320/375/390 px 的配对、比较验证码、连接、选/取消/上传、读回等控制实际滚动命中且44px以上。真实服务延迟后丢读取回执时，旧版 native disable 让焦点掉回 BODY，原键不能再次核对；另一真实延迟结果期间用户 Tab 移至帮助，旧版无条件抢回结果标题。修复保留原操作键焦点并用 aria-disabled 表达等待、现有守卫禁止重复请求，成功只在用户尚聚焦此键时移至结果标题。根真实负控与重试1/1（12.406秒），相邻读取重试和原件选择2/2（6.225/6.589秒）。实际三次只读核对、一次上传、零普通发送，撤权清结果；无授权或上传协议变动，仍不替代真实 iPhone/Safari。

## 12 月 24 日 b0a2608 后续托管复核

[`b0a2608`](https://github.com/timi233/dottttt/commit/b0a260891da0a51365dec0ff8489b5799689cb03) 常规托管最终 **6/8**：[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51521650441/job/159226640127) 2008 项118跳过、[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51521650441/job/159226640687) 2008项143跳过，零失败；[两项 Linux 冻结包](https://github.com/timi233/dottttt/actions/runs/51521650648) 通过。[Mac 冻结应用](https://github.com/timi233/dottttt/actions/runs/51521650477/job/159226640058) 精确 SHA 复验通过：arm64、实际可见 Aqua、Launch Services 明确工作区、重复启动拒绝、已有占用端口保留、三次离线启动同一原会话三条消息，实验归档确实不在安装程序内。仍是托管合成普通聊天验收，不签名公证或发布。[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51521650441/job/159226640602) 取消且无执行步骤；官方 job 注解为多次未获得 hosted arm64 runner、容量及内部错误，无本提交新源码签名实测。Windows 源码 [常规](https://github.com/timi233/dottttt/actions/runs/51521650530/job/159226640264) 2122 项602跳过零失败，固定候选随后按旧 pin 拒绝；[安装版](https://github.com/timi233/dottttt/actions/runs/51521650530/job/159226639923) 所有步骤通过，实际 Edge 键盘32/32（147.280秒），包含原拒绝预检与工作台，真实审批测试也通过。托管安装器 13,232,840 B，SHA256 `2bc0a758761f121e07dd35a4063702689d397a9924321f1a8030bcb59d8285d1`，普通工作区仍未证明。不计作真 Win11 或手机验收。

## 12 月 24 日 Web 跟进、原生记忆及独立附件夹具

**本轮集成回归：** 私有 Xorg、回环及实际 SQLite 全量 2122 项，2013 通过、109 条条件或平台跳过、0 失败（461.939 秒）；额外实际原生记忆五项和完整18个合成附件案例 6/6（60.089 秒）。



- 手工 Web 跟进创建与原生精确接口统一：同标签页摘要指针只记录 kind/id/digest，绑定原文、下一步和规范 UTC 时间或明确无提醒。新建一次，失去回执/刷新后只主动精确 GET，未知不重复提交；关联提醒必须同原事项 ID、精确正文、时间、创建时刻和状态；未核阶段广表只用于约束、不作为证明，见到合法终态后旧回执不能重开，矛盾同 ID、伪造关联/重复兄弟绑定拒绝。明确放下不删除或撤回；独立同文同时间事项、通知不受影响。真实私有 WebKit 4/4（根9.860秒），已有提醒4/4（9.240秒）、审批10/10（30.797秒）、严格 CSP 预检5/5（29.109秒、故意迟到5072 ms仍判失败）。没有新 Edge 或真手机结果。
- 新建记忆不能简单把已删行的稳定 ID 反复插入：旧的原 ID+正文编辑/删除校验会被再次匹配。真实私有 Tk/HTTP 旧路径在保存成功丢回执后再次手输入同文，存两个不同 ID。新原生手工入口采用服务进程随机 epoch 与一次性编号派生独立行 ID，在存储前消耗、同服务不重放；每服务最多4096已用编号、失败也不回收，跨重启旧 epoch 拒绝，不以同 ID 复活已删记录。新本机同源严格 POST 和只读精确当前行 GET，旧 memory/edit/delete 接口与 schema 不改。当前原生窗口保留原文，不自动重复 POST；可能已保存并影响回答的记忆在实际列表中仍可见并标注，手工读取时必须正文一致且不覆盖已观察较新编辑/删除；明确停止跟踪之后照常编辑/删除原有记忆，不自动重建。真实 HTTP 及邻近31/31；真实私有 Tk 记忆邻近13/13、新五项包含真实丢响应、迟到回执、外部编辑/删除和停止核对后直接编辑（旧回执不复活），不承诺跨窗口保留原文。Web 手工记忆仍沿旧兼容入口。
- v5 独立真实盲测曾因同一 Tk 进程第6案启动前中止。只用公开合成 ART 票号扩展现有 test-only fresh-process 夹具；预冻结18个唯一请求摘要与分母，逐案独立设置、运行和重启，完全原件/实际确认、一次假 peer HTTP POST 与实际可见原文引用卡。真实私有 Xorg 根五种模式5/5（130.543秒）：18个合成案例18次请求18可见回执、54独立生命周期；第6案确认前故意 SIGABRT：5发/5可见、13未发；第6案发包后 SIGABRT：6发/5可见、12未发，每个后12未启动且无目录、未重试，故意遗留后代被清理。原8案及单案发后崩溃保留通过，5模式合计114独立生命周期、38合成 POST、36可见；没有真实模型、下载或读取 v5 留出输入，不改变 v5 真实0/18结论。真实授权与固定模型会话监督器未修改，未来真盲测需单独授权并接入受控会话。

## 12 月 24 日 255525f 后续托管复核

[`255525f`](https://github.com/timi233/dottttt/commit/255525f0ef36c827d796ed30ac484073380ae509) 最终常规托管 **6/8 项通过**；Mac 冻结包取消且无执行步骤，Windows 源码固定候选拒绝旧 pin。[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51516595259/job/159210278953) 2004 项118跳过、[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51516595259/job/159210278909) 2004项143跳过、均零失败。[Linux 冻结包](https://github.com/timi233/dottttt/actions/runs/51516595370) 两项通过。

- [Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51516595273/job/159210278966) 全部步骤通过，实际 Edge 32/32（162.593 秒）：首次发送、丢原回应恢复、拒绝预检和工作台精确回执都通过；另真实审批步骤通过拒绝／明确一次执行／只读回执／重启／不重放不覆盖。原失败的具体 Windows 延迟成因仍未测得；已通过不是底层 Win11 标准用户证明。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51516595273/job/159210278607) 2118 项602 跳过零失败、实际 HTTP 和 Tk；旧固定首写候选仍拒绝 changed base，未重钉。实际安装工作区仍 `workspace_not_proved`，不开放手机后端。
- [Mac 源码](https://github.com/timi233/dottttt/actions/runs/51516595259/job/159210278536) 实际 2103 项317 跳过、0 失败。签名要求语法修正后真实 arm64/APFS 合成候选的 7/7 归档交接和 2/2 运行身份控制均通过：经审阅正确签名 stage27=0，原精确新文件实际落盘并核对字节；另一真实签名错 pin stage6=-67050，A→B 同进程 exec 后 live stage25=-67050 拒绝；已传目录后移走原锚点仍被拒绝。旧13项 custody/clone/SQLite 锁与4项 NativePickerLease也过。仅证明这组合成签名和绑定的实际原生行为。正式用户入口仍禁用：前置 exec/peer 保证、超时子进程退出前目录租约、任意文件安全选择＋打开、可分发签名仍未证明。[冻结应用 job](https://github.com/timi233/dottttt/actions/runs/51516595270/job/159210278724) 取消，无执行步骤、无本提交新冻结证据。

独立审阅补充：Windows 上述安装器实测 13,228,183 B，SHA256 `cd00af9da878290e17d84dfbe832995a64096b9ad30a52944931f8bb2e2dc9c7`，但仅一次性 Server 2025 测试，不是交付物。准确的 Win11 验收需已经配置的非管理员 QA 用户（不能只是未提升的管理员令牌），Win11 x64 workstation/对应 build、真实交互会话、原生 KnownFolder 与用户目录一致，以新 profile 实装原摘要普通入口；观察私有 ACL/同 NTFS 卷及文件 ID，从首个 SQLite 打开到最后连接及目录租约关闭。当前发布路径有重新获取子句柄边界，冷重启后没有独立可信的持久同一工作区来源证明，不能凭名称、ACL 或仅当前进程见证替代；原普通入口继续拒绝未证明工作区。

Mac 独立读审：现有 Swift finish handle 在观察实际子进程退出前被 `takeRetainedValue()` 消费，超时返回未知后上层目录租约释放，而子进程可能仍持有副本。把现有 lease 无限持有不等同安全异步方案，因为 current/close 同一普通锁会阻塞主界面。未来需要独立可监督的单一生命周期所有者，原生等待 ABI 超时不消费句柄、确认实际退出后才释放；非阻塞 pin 查询/关闭和隔离范围需再设计并真正测试。保持当前实验路径包装排除和普通入口关闭，不以新正例掩盖这些限制。

## 12 月 24 日 Web 提醒与原生跟进回执

**本轮集成回归：** 私有 Xorg/回环/SQLite 全量 2118 项，2009 通过、109 条条件或平台跳过、零失败（463.587 秒）。新增原生跟进三项、结算五项及 CSP 读界限五项均通过。



- 普通 Web 提醒与原生已用的准确创建编号统一：随机 32 位小写 ID，摘要绑定原文和规范 UTC 时间，同一标签页 sessionStorage 只留编号、类别、摘要，不留正文或原时间，也不保存执行权限。丢回执只允许手工精确 GET，未知不重发，放下核对仅清指针，明确提示可能重复；真实取消、缺失/错时间/错 ID/互相冲突终态及取消时间均不能误认，已确认终态不被冲突总览覆盖。迟到回复不清掉新编辑，明确另建同正文不同 ID。根真实私有 WebKit 4/4（9.230 秒），旧草稿与 Markdown 回执 10/10（30.626 秒），另在新页面严格 CSP 5/5（29.329 秒），5069 ms 负控仍拒绝。没有真实手机或 Edge 新结果。
- 普通原生手工跟进旧版真实私有 Xorg/Tk 加 HTTP：实际保存后丢创建回执，再录相同事项、下一步、提醒时间，产生两条跟进与两个独立提醒。新同 ID 与完全一致正文、下一步、UTC 计划在同一 SQLite 事务只创建一次，绑定并核对实际 linked reminder 的 ID、正文、到期时间、创建时间及完成后状态；错内容、错链接、done 但关联待触发/未读通知拒绝。精确 GET 不 tick/创建或完成，旧调用与会话提议保留，同源/重复字段严格拒绝。当前原生窗口保留未知原文，只有主动读原 ID，未承诺关闭后保留未确认全文；两次真实丢回执（创建、完成）均冷重启核对，不重放。精确 done 的关联撤回提醒和通知跨面板保持一致；过时 open/scheduled 概览不可覆盖，独立同文同时间提醒不隐藏。单次原生 Tk 生命周期独立子进程，避免测试跨解释器 GC；新3/3、邻近完整42/42 实际通过，无 schema 变更。Web 手工跟进暂沿旧兼容入口。
- 工作台结算实质改进与上次 Windows running 超时原因分开：如真实终态写入后回执丢失，下一轮先在一致只读快照核对完整结果、错误、原通知（未读或已读）、精确 projection/cue 及可选 Word 双文件绑定，不再为已提交结果重复占写锁。若仍 running 或无结果，保持原条件更新、预算和恢复门槛；不更改首次结算/模型执行/日志状态。真实已提交后持 RESERVED writer（独立零等待第三写者被 SQLITE_BUSY 验证），原版三个持锁场景失败，新正确/已读回执均可恢复，缺通知或错结果均不能冒认或替换；正常仍一次终态更新。新与既有31/31（21.254 秒）通过。此项不是原 Windows 未完成运行根因已修复证明。

## 12 月 24 日 Windows 严格 CSP 与工作台诊断复核

- 只改验收读取方式：保留可信 Ctrl+Enter 到完整 DOM 的冻结单调时钟及 ≤5000 ms，直接函数读取冻结值，不再调用字符串 `wait_for_function` 的 eval。宿主读取仍 ≤7000 ms，晚返回或非法值拒绝；应用 CSP 与其他断言不变。根确定性小测5/5、真实私有 WebKit 5/5（29.352 秒），每场实际证明严格 CSP 下动态 eval 拒绝，直接读取成功；正常1526 ms，三次边界4923/4926/4930 ms，5.05秒故意迟到5071 ms仍失败。尚无新 Edge 结果。
- 原工作台超时 fixture 只有一份17字节 TXT、普通手工启动及另一个空 collecting，未调模型。运行状态要在执行前持久存储，不能为五秒门槛移除防重放语义。加入原 fixture 的限定时间阶段记录（真实 start/claim/process/settle、结算访问返回分类和在途时长），不增加请求/写入/延时，不记录数据、ID 或 SQL，不改变生产。实际旧负载正常3ms，一次结算访问；真实独立 SQLite 读快照对照54ms，第一次访问未确认、释放后第二次成功，根2/2。未归因原 Windows 只凭一次采样的慢 I/O 或具体锁，待真实证据。

## 12 月 24 日 1ee4904 后续托管复核

[`1ee4904`](https://github.com/timi233/dottttt/commit/1ee4904fed5bd401938dd88776059daacb5ee146) 标准托管 **4/8** 通过。[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51511953792/job/159195228819) 1991 项、118 跳过、0 失败；[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51511953792/job/159195229105) 1991 项、143 跳过、0 失败。两项 [Linux 冻结安装](https://github.com/timi233/dottttt/actions/runs/51511953868) 通过。Mac [源码](https://github.com/timi233/dottttt/actions/runs/51511953792/job/159195229072) 和 [冻结应用](https://github.com/timi233/dottttt/actions/runs/51511953787/job/159195228674) 都取消且无执行步骤；没有新原生签名或安装验收，不能计为产品实际失败或通过。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51511953794/job/159195229195) 2105 项、601 跳过、0 失败，旧固定候选仍因已变更源码 pin 拒绝运行。[安装版](https://github.com/timi233/dottttt/actions/runs/51511953794/job/159195228662) 实际 Edge 审批回执／重启／不重复执行再次通过；键盘 32 项中 30 通过，拒绝预检因测试工具使用字符串 eval 违反产品 CSP 错误（未读时钟回执），另一工作台任务完成在五秒内未观察到终态、48 次 GET 最后 running、工作线程采样在 settle_terminal 内。保持严格 CSP 及原五秒门槛，分别复核；不将底层 Windows 延迟臆断为已确定的 SQLite 锁持有者。Windows 普通用户工作区仍未证明。

## 12 月 24 日 普通提醒保存回执与冷启动调度

**本轮集成回归：** 私有 Xorg、回环及实际 SQLite 全量 2105 项，1996 通过、109 条条件/平台跳过、0 失败（455.488 秒）；提醒新增四项均实际通过。未把条件跳过算通过。



- 真实私有 Xorg/Tk + HTTP 旧版对照：新建提醒已保存但回复丢失，再次输入同正文和时间会产生两个持久 ID，停机后重新打开并 tick 就会产生两条通知。仅按单 ID 防重复不足。
- 普通原生提醒使用稳定随机请求 ID。存储同事务按原 ID 比较规范正文和 UTC 到期时间并创建，匹配返回当前 scheduled/fired/cancelled，改变内容/时间拒绝；精确 GET 只读，无 tick/取消/重发。旧无编号调用保留；已有本机源检查覆盖此集合，拒绝重复 JSON 字段、显式非同源和缺 Origin 的浏览器 POST。没有 schema 变更。
- 当前原生窗口保存尚未核实的全文、完整 ID、时间，下一次按钮只能审阅原记录并明确只读核对，拒绝错正文/时间/ID。总览暂缺或冲突不抹去精确回执，不把已撤回改回待触发；合法一致总览接管。在原窗口停止核对或关闭不撤回已保存提醒，也不承诺跨窗口保留未确认全文。真实冷启动跨到期时间观察后台实际发出恰好一条通知，原编号重放不再创建，已读回执丢失后再冷启仍不复活。独立最终专项 4/4（12.078 秒），没有真实手机/模型/用户数据。Web 手工提醒创建暂仍沿兼容旧入口。

## 12 月 24 日 提议与拒绝预检原子性

- 正常聊天提议的原用户消息和待确认提议在同一个 SQLite 写事务内生成：锁取得后的同一真实时刻重新校验原文和提议，第二次插入失败或时间已过不再遗留无提议的消息；已有消息提议、明确确认和期限仍按原规则。实际 HTTP/SQLite 合成触发器阻断第二写入、时间跨界、正常唯一来源三个用例，旧版 3/3 失败，候选与既有提议回归 24/24 通过。未改变数据库 schema 或执行授权。此项不是迟缓 Windows 会话创建的成因修复。
- 拒绝预检采用真实 Ctrl+Enter 到完整可用 DOM 状态的浏览器内单调时钟，核心 5000 ms 门槛不变；外部测试读取冻结值最多 7 秒，故意迟于门槛仍失败。其他断言保持：错误明确、发送解锁、原草稿、普通空历史、持久消息为零及未写 turns。根实际私有 WebKit 5/5（29.544 秒），三次 4.9 秒注入的 DOM 4933/4934/4997 ms，外部观测 5021/5031/5075 ms；5.05 秒负控 5077 ms，两种算法均判超限。独立实际慢创建与旧快照对照 1/1（7.087 秒），4.693 秒拒绝明确、精确原会话、1次创建/1次拒绝/0次普通消息写入，释放旧快照及新刷新不覆盖。未修改生产 Web 逻辑、未证明原 Windows 失败一定是采样误差，待其正常 CI 复验。

## 12 月 24 日 e84dcf1 后续托管复核

[`e84dcf1`](https://github.com/timi233/dottttt/commit/e84dcf1f55c04fa444eddc240df8a1d71df8d30b) 标准托管任务 **5/8**。Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51507495191/job/159180630767) 1984 项、118 跳过、0 失败；Arch [源码](https://github.com/timi233/dottttt/actions/runs/51507495191/job/159180631299) 1984 项、143 跳过、0 失败。[Ubuntu 安装包](https://github.com/timi233/dottttt/actions/runs/51507495143/job/159180631453)、[Arch 安装包](https://github.com/timi233/dottttt/actions/runs/51507495143/job/159180631685) 与 [Mac 冻结应用](https://github.com/timi233/dottttt/actions/runs/51507495088/job/159180630744) 通过各自托管验收，不代表正式签名分发。

- [Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51507495118/job/159180631248) 原审批回执真实 Edge 步骤通过，确认取消、绑定拒绝、一次文件批准、只读恢复、迟到快照、跨重启决定及不覆盖。另一键盘步骤 31/32，`test_rejected_preflight_returns_to_ordinary_empty_chat` 实际会话创建提交耗时约 4.94 秒，随后合成 400 响应，与 5 秒可见提示门槛只差 47 ms；尚不能断言产品必然正常或把旧门槛改宽。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51507495118/job/159180630769) 常规 2098 项通过（含条件跳过），旧固定首写候选仍拒绝哈希变化。未证明 Win11 普通用户工作区。
- [Mac 源码](https://github.com/timi233/dottttt/actions/runs/51507495191/job/159180631150) 2083 项、317 跳过、3 失败。新数字诊断正例及错 pin 均在 stage 2 返回 -67052，Apple 官方定义为无效代码签名要求。按 [Apple Requirement Language 的哈希语法](https://developer.apple.com/library/archive/documentation/Security/Conceptual/CodeSigningGuide/RequirementLang/RequirementLang.html) 只修订 CDHash 常量的双引号形式，静态严格校验、精确摘要绑定、运行身份及产品禁用保持不变。仍需新的正例及负例原生实测，超时子进程租约及任意路径安全读取未证明。

## 12 月 24 日 审批兼容与原生预览修订

- 真实 Edge 原测试全五处网页预览创建逐个观察实际 POST：确切三字段、原文和标题、不同的 32 位小写 ID，响应、原 ID 精确 GET 和持久记录一致。拒绝、取消、丢回应、重启、原文件不覆盖及审批序列原条件保留。云端 Chromium 包装器存在但实际二进制缺失，未下载或把 Linux 测试算作 Edge 通过。另用私有 WebKitGTK 真 HTTP/SQLite 观察两份同正文不同 ID 和明确取消／拒绝／批准；只批准一份才实际写入，原无关文件字节和身份保持，根实际 1/1（2.375 秒），尚待正常 Windows CI。
- Web 草稿审批列表缓存不可变 ID、正文、创建时间、状态和阶段均一致的真实 DOM 控件；无关刷新、同文新行不抢原按键焦点，已决定时只转到该行惰性状态或面板标题，不能误跳到另一批准按钮。真实私有 WebKit 原版焦点对照 0/1，最终十项实测全通过，根独立 10/10（30.395 秒）。
- 原生 Tk 创建 Markdown 写入预览采用稳定请求 ID、完整标题／正文及目标／绑定／状态／时间回执，在当前窗口保存尚未核实的内容，只手动读取原 ID，不重建、不批准、不写文件。普通列表暂缺不抹去正确回执，未确认目标禁止决定；迟到回复不切换其他活动标签、不改变当前已显示的审批对象或弹窗。真实私有 Xorg/Tk/HTTP 9/9：保留原竞态用例，通过实际改选验证旧确认被拒，另验证未改选原确认只写原文件；丢创建回执及错误 ID／绑定后，仅手动 GET、已拒终态准确保留无重发。旧原生草稿验收 3/3。原生关闭后不承诺保留未保存全文；此项不是 Win11 或 Aqua 真机证明。
- Mac 归档仅对现有一次性合成原生测试编译诊断。只返回固定阶段号和数值 OSStatus，正负原断言和所有原签名校验保留，不传路径、签名资料或会话正文；普通产品入口依然无条件拒绝。未在本轮本地编译 Apple SDK 或验证真实签名，不能以诊断为验收。

## 12 月 24 日 b751b12 后续托管复核

[`b751b12`](https://github.com/timi233/dottttt/commit/b751b129228f11e985b4f62df175877054d78471) 标准托管作业 **5/8** 通过。[Ubuntu 源码](https://github.com/timi233/dottttt/actions/runs/51503546279/job/159167661307) 1979 项、118 跳过、0失败；[Arch 源码](https://github.com/timi233/dottttt/actions/runs/51503546279/job/159167660948) 1979 项、143 跳过、0失败。Ubuntu [真实安装包](https://github.com/timi233/dottttt/actions/runs/51503546298/job/159167661029) 及 Arch [真实安装包](https://github.com/timi233/dottttt/actions/runs/51503546298/job/159167661624) 均明确产生归档及单次授权合成模型两条冻结程序通过回执。[Mac 冻结包](https://github.com/timi233/dottttt/actions/runs/51503546250/job/159167661750) 实验归档未进入安装应用；[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51503546279/job/159167661299) 取消、无执行步骤；官方 job 注解报告重试仍未取得托管 runner、内部服务错误与 arm64 容量约束，不是本轮身份验收结果。此前正确签名启动也拒绝，普通入口依然强制关。

[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51503546245/job/159167661375) 常规 2093 项、601 条条件跳过、0 失败；仅旧固定首写候选哈希拒绝，严禁盲目重钉。[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51503546245/job/159167661653) Edge 键盘32项通过、原始丢响应按 ID 恢复通过，仍 `workspace_not_proved`。但源 Web 审批的既有真实 Edge 步骤第195行断言旧创建 POST 只能含标题和正文，未跟进新增原编号；整个步骤失败，不能计作安装验收通过。修复必须核对真实发送的原编号和持久 ID、精确正文及原有拒绝／重试／文件不覆盖条件，不得跳过后续原用例或把失败直接解释成产品正常。新正常 CI 仍待复验。Windows Server 2025 不代替 Win11 标准用户或真机手机。

## 12 月 24 日 审批创建回执跨重启修订

- 普通草稿和本机 Markdown 预览支持显式的 32 位小写十六进制创建编号；编号是该类型的现有数据库行 ID，不是批准令牌。SQLite 原事务内检查并插入，同 ID 与相同规范内容返回原记录（包括决策后状态），不同内容拒绝；无新表、无 schema 或备份 pin 改动。只读精确 GET 不新建、不批准、不运行文件写入；预览回执核对目标、正文和绑定及合法状态／时间戳。旧合法创建请求和旧批准／拒绝／重试规则保持不变。
- 本机 HTTP 注册精确 GET，明确浏览器来源只能是本 origin，禁止跨站、重复 Fetch Metadata、重复 JSON 键；无 Fetch Metadata 的本机原生请求保持原有 Host/Origin 保护。隔离独立服务实际丢弃完整 POST 回包，按原 ID 读取、关闭进程再开原 DB、再显式同 ID 重放，错原文／编号／路由及其他 DB 不匹配；确认只有另行明确批准才写文件，删除测试文件后读取或创建重放均不重建。根联调 67/67（包括先前冷备份严格格式、普通原生许可测试）；后加草稿错误时间戳负控 21/21 通过。
- Web 同一标签页只保留每种审批一个最小编号及正文摘要，不存原文，不存批准权限。刷新后主动显示待核对入口、不会自动精确 GET 或 POST；原 ID 精确只读核对，拒绝错摘要或状态、保留新编辑。未核对编号的卡片不允许审批；无法核对时仅能在明确确认同工作区、完整原文匹配和主动选择后按原编号继续，绝不推断原工作区没有保存。放下编号不删除记录；不同标签页、端口、浏览器环境不承诺带回编号。旧客户端不带 ID 时不具备本轮幂等创建保证。最终真实私有 WebKitGTK 9/9（同后端旧界面刷新恢复对照 0/2），根独立 9/9。
- 原生 Tk 待审批草稿创建改为准确的创建编号与完整文本回执，失联仍在当前窗口内存保留全文，从同一入口打开可滚动的原文和编号，手动仅核对原 ID；不批准、不重发、不持久化未提交正文，不影响另一选中草稿或标签页。准确回执保留至宽列表核实；未核对行显式阻止批准和生成预览。原生窗口关闭后未确认正文不承诺恢复；普通 native Markdown 创建仍为旧接口。实际私有 Xorg/Tk/HTTP 3/3，合并既有原生文件决定回执 7/7。
- 所有请求与数据均为隔离合成，不使用真实模型、不发布、不对外发送。目标 Win11 标准用户、真实 iPhone 及真实模型语义质量仍未通过。

## 12 月 24 日 10fcff6 后续托管复核

[`10fcff6`](https://github.com/timi233/dottttt/commit/10fcff61d9c0495ebaa4292979442c794c7a842c) 的 Ubuntu [源码](https://github.com/timi233/dottttt/actions/runs/51499660515/job/159154904049) 1953 项 118 跳过无失败、Arch [源码](https://github.com/timi233/dottttt/actions/runs/51499660515/job/159154904698) 1953 项 143 跳过无失败，两套实际安装包 [Ubuntu](https://github.com/timi233/dottttt/actions/runs/51499660551/job/159154903998)、[Arch](https://github.com/timi233/dottttt/actions/runs/51499660551/job/159154904332) 均产生原生冻结归档和单次合成模型两条真实 PASS 收据。[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51499660582/job/159154904733) 实际 Edge32/32，首次键盘发送及丢响应回执找到原 ID 均通过。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/51499660582/job/159154904165) 普通 2067 项 601 跳过、0 失败，HTTP/Tk/桌面启动成功；固定首写候选仍旧哈希拒绝，未重钉。因此不能把源码 job 整体记作绿，也不能提供 Win11 标准用户权限证明。Mac [冻结 .app](https://github.com/timi233/dottttt/actions/runs/51499660707/job/159154903895) 真 Aqua 三次生命周期成功，实验归档确认不存在。[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51499660515/job/159154904709) 2052 项，317 跳过、3 失败：原错误 pin 及另一真实签名 pin 都返回拒绝，但正确签名 A 也无法启动，正向归档与已移动路径阶段测试未到预期节点。不能把全拒绝算作有效安全隔离，也不能据此判明失败是签名原语还是启动要求；仍禁止正式入口。标准作业最终 6/8。

## 12 月 24 日 本轮本地修订

- 工作台启动先获取原有独占服务租约，再将 schema 创建、旧批次 rowid 水位和中断任务恢复包在一次 SQLite 事务内。独立连接 `data_version` 见原实现 13 次提交，新实现 1 次；晚触发器拒绝和隔离进程退出，原实现残留 28 个 schema 项，新实现全部回滚。中断任务更新被拒时旧 running 状态和通知原样，下一次正常启动只产生一条失败通知。保留 SQLite FULL/DELETE、原超时和租约，不改 Windows 固定候选。隔离慢持久化对照仅在独立连接确认实际提交后人为延迟 0.85 秒，原 10 秒服务启动期限不变：旧版 13 次提交，10 秒超时后 11.076 秒退出；新版 1 次提交，0.856 秒实际 HTTP ready。原 Windows 实际超时原因仍未证实；Linux 相关回归 60 项中 58 通过、2 条件跳过，独立根验证 32 项通过，不视为 Windows 已修复。 合并前的全量验收还发现首个修订因缩进变化改写 SQLite 持久 schema 文本，导致 17 个恢复／备份相关回归失败；该修订未推送。最终事务外壳调用原 SQL 代码段，逐字保留原语句（含空白），不更改旧备份的 V1/V2/V3 校验。修正后相关冷备份与事务专项 38/38。
- 普通 Web 审批草稿及 Markdown 写入预览：按准确 POST 回执保存，晚到回执不清除新编辑，回执内容或摘要错、12 秒超时则保留表单并提示先读记录；创建确认后独立刷新列表，遗漏或错 ID 不抹去当前确认项。原文再次提交需要明确选择新建，仍不保证重载后的创建幂等；未自动批准、写文件或重发。真实私有 WebKitGTK 6/6，包括晚响应／列表失败、错误回执、暂时遗漏、超时和取消重复新建；Windows Edge 待正常 CI。
- Mac 实验桥默认入口改为无条件拒绝，即使传入构建常量亦不能启用。隔离合成路径增加独立 Security.framework 静态严格签名与 M/A 两次运行态身份核验；Portable 控制实际验证错身份不发目录能力、第二次身份拒绝不发正文，新签名原生正负控必须由 Mac runner 实际执行。即使下一次通过，也不证明 exec 前原子约束、socket 对端绑定或超时租约生命周期。普通产品仍取消接线。

## 12 月 24 日 86e7e62 后续托管复核

[`86e7e62`](https://github.com/timi233/dottttt/commit/86e7e62a77861cb24a82729c1e3fad270564d813) 标准托管作业 **6/8** 通过。Ubuntu 源码 [159137280840](https://github.com/timi233/dottttt/actions/runs/51494263698/job/159137280840) 1945 项中 116 跳过、0 失败，之前的恢复选择器断言已通过；Arch 源码 [159137280698](https://github.com/timi233/dottttt/actions/runs/51494263698/job/159137280698) 1945 项中 141 跳过、0 失败。Ubuntu [安装包](https://github.com/timi233/dottttt/actions/runs/51494263963/job/159137280474) 与 Arch [安装包](https://github.com/timi233/dottttt/actions/runs/51494263963/job/159137280979) 再次均有实际冻结程序的归档和单次模型回环两条 PASS 收据。[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51494263748/job/159137280239) 真实 Edge 32/32 通过，普通入口仍是 `workspace_not_proved`，不可代替 Win11 标准用户验收。[Mac 冻结应用](https://github.com/timi233/dottttt/actions/runs/51494263751/job/159137279950) 离线可见窗口通过，确认实验归档未安装。

**两个未通过的源码关卡：** [Windows](https://github.com/timi233/dottttt/actions/runs/51494263748/job/159137280537) 普通 2059 项，597 跳过、1 个服务初始化超时（`test_registered_feishu_job_uses_its_scoped_sources_without_remote_ids`，栈为 Workbench `_initialize_schema`）。固定首写候选另因旧哈希拒绝执行，不放松计时或重钉。[Mac](https://github.com/timi233/dottttt/actions/runs/51494263698/job/159137280260) 2044 项，315 跳过、1 失败。原生 APFS 写端 6/6、目录 custody 6/6、完整 handoff 6/7：错误 CDHash 的 `other-build` 对照未被拒绝，桥返回成功后测试主动失败。这是签名准入负控失效，不是 runner 容量或编译故障，也不能以其他 APFS 正例抵消。实验导出保持未安装、未开放、默认 pin 为空；在运行进程身份可独立证明、错误 pin 不送出目录权限或正文之前保持 NO-GO。另须证明 helper 超时后实际退出前不会释放工作区租约；超时结果本身不证明没有晚到的发布，不允许自动重试。任意路径读端、真实手机、签名分发以及真模型质量门槛仍未通过。

## 12 月 24 日 c7fdf55 后续托管复核

[`c7fdf55`](https://github.com/timi233/dottttt/commit/c7fdf556795c3ba36d7cbd18ae2449e59254342a) 的 [Windows 实际安装任务](https://github.com/timi233/dottttt/actions/runs/51489958319/job/159123062983) Edge 32/32 通过，包含原有 5 秒首次键盘发送和丢响应后按原 ID 找回一次两个回归。Windows Server 2025 托管环境仍非实际 Win11 标准用户；源码固定首写候选执行前旧哈希拒绝，未重钉。Ubuntu/Arch 原生安装包再次各通过归档和逐条模型两条实际冻结 ELF 收据；Arch 源码通过。Ubuntu 源码 [job 159123062611](https://github.com/timi233/dottttt/actions/runs/51489958331/job/159123062611) 1929 项中 1 个 Tk 恢复向导详情断言失败（仍显示初始选择提示），114 跳过，需按实际窗口证据定位。新 Mac [源码](https://github.com/timi233/dottttt/actions/runs/51489958331/job/159123062518) 及 [冻结 .app](https://github.com/timi233/dottttt/actions/runs/51489958359/job/159123062542) 均取消且无执行步骤/日志；GitHub job 注解明确报告托管 arm64 runner 未被分派和容量限制，不能计入原生通过，也不能归因为实测产品故障。此提交标准作业 4/8。

## 12 月 24 日 6722c70 后续托管复核

[`6722c70`](https://github.com/timi233/dottttt/commit/6722c700734eb67a6d074a39c835d963c7010a5a) 的标准托管作业 6/8 通过（Linux 四项及 Mac 两项）。原 Windows 首条键盘消息与挂起列表条件在同提交实际 Edge 中通过；但 [Windows 安装任务](https://github.com/timi233/dottttt/actions/runs/51279687519/job/158404041049) 32 项中的另一个用例 `test_lost_post_response_recovers_exact_persisted_turn_once` 未达 5 秒：请求已派发，唯一写事务仍在 SQLite COMMIT，尚无 POST 响应或状态 GET，页面无异常。不能判定其他进程持锁或认为回复已经保存；不改正式 5 秒验收条件、事务耐久性或重试保护。Windows 源码的固定首写候选仍执行前拒绝旧 hash，保留严格准入。

[macOS 原生源码](https://github.com/timi233/dottttt/actions/runs/51279687808/job/158404041296) 新增目录/能力核验 6/6、实际 APFS 写端 6/6、已持有 FD 子进程保留父 SQLite 锁 1/1 全部通过，仍不是普通用户目录选择器或任意路径读取的证明。未正式开启 Mac 存档入口。

## 12 月 23 日 130a470 后续托管复核

[`130a470`](https://github.com/timi233/dottttt/commit/130a47071a125d396ccbbe47cb8897d25331615d) 的标准托管作业 **6/8** 通过：Linux 四项和 Mac 两项。Ubuntu [job 158387037299](https://github.com/timi233/dottttt/actions/runs/51274519141/job/158387037299)、Arch [job 158387036778](https://github.com/timi233/dottttt/actions/runs/51274519141/job/158387036778) 再次各有归档和逐条模型两个已安装 ELF 精确 PASS 收据。[Mac 源码](https://github.com/timi233/dottttt/actions/runs/51274519092/job/158387037647) 独立目录/ACL/clone/关闭入口锁保护 8/8 实际通过；Mac 归档读写仍未开放。Windows [已安装任务](https://github.com/timi233/dottttt/actions/runs/51274519085/job/158387036154) 在使用同提交 Web 服务的真实 Edge 键盘回归中 31/32；首次文字发送在挂起列表刷新时未于 5 秒内显示确认正文。日志明确显示 UI 已启动独立创建及发送，页面异常为 0，最后仍在 SQLite 提交回复。不能据此宣称整个安装验收通过、定位具体外部锁持有者或认定列表刷新阻塞。保持原时限、原件核对和不重复发送条件。Windows [源码作业](https://github.com/timi233/dottttt/actions/runs/51274519085/job/158387036633) 的常规 2000 项测试通过，既有固定首写候选依然执行前拒绝旧哈希，不能替代 Win11 标准用户证据。新版本已针对普通离线首发合并事务，[真实 Linux WebKitGTK 慢盘对照](evidence/browser/OFFLINE_FIRST_TURN_COMMIT.md) 通过原 5 秒条件，仍待同提交 Windows Edge 作业。

## 12 月 23 日 874233d 后续托管复核

[`874233d`](https://github.com/timi233/dottttt/commit/874233d99ec889a915e8fa7d3f5e24210253abbc) 的八项标准托管作业 **7/8** 通过。Ubuntu [实际安装 `.deb`](https://github.com/timi233/dottttt/actions/runs/51268822244/job/158368414955) 和 Arch [实际安装 `.pkg.tar.zst`](https://github.com/timi233/dottttt/actions/runs/51268822244/job/158368415643) 均明确输出 `PASS: installed frozen archive controls` 及 `PASS: installed frozen one-shot controls`；实际重装后 ELF、受控 Xvfb、鼠标键盘、文件选择器、独立进程及 SQLite 数据核对通过；逐条模型使用合成回环 peer，不是真实模型问答正确率。

[macOS Apple silicon 源码](https://github.com/timi233/dottttt/actions/runs/51268822165/job/158368415182) 实际原生目录核验 5/5 及 APFS clone/ACL/关闭入口时 SQLite 锁保护 3/3 通过；还不是 Mac 存档 GUI、完整安全发布与读取协议或恢复验收，入口保持关闭。Mac 冻结 `.app` 的可见 Aqua 离线烟测通过。Windows 安装版通过；[源码](https://github.com/timi233/dottttt/actions/runs/51268822204/job/158368415637) 1981 项普通回归通过，固定首写候选依然因 `assistant_store.py` 哈希变化在执行前拒绝，不能作为真实 Win11 标准用户验收。未变更安全校验或启动特殊工作流。

## 12 月 23 日 bd555e4 后续托管复核

[`bd555e4`](https://github.com/timi233/dottttt/commit/bd555e489c766bce7f5a82a7db49ebeaf9890245) 的标准托管作业 **7/8** 通过：Ubuntu/Arch 源码和原生包、macOS 源码与冻结 `.app`、Windows 安装版。Windows [源码作业](https://github.com/timi233/dottttt/actions/runs/51264448469/job/158354054645) 的常规 1970 项回归（526 条平台条件跳过）通过；固定首写候选仍未启动，不能将此视为目标 Windows 普通用户工作区验收。Linux [普通纯文字聊天存档](evidence/desktop/ORDINARY_HISTORY_ARCHIVE.md) 源码及实际安装源码产品路径已验证；冻结包内新控件的点击与保存/读取行为仍需要独立的实际安装包测试。完整备份、真实模型和真实手机门槛不变。

## 12 月 23 日 da9a451 后续托管复核

[`da9a451`](https://github.com/timi233/dottttt/commit/da9a451839be1d779513a14d8a7bacf68caa3a47) 的标准托管作业 **7/8** 通过：macOS 源码与原生冻结 `.app`、Ubuntu/Arch 源码及原生包、Windows 安装版。Windows [源码作业](https://github.com/timi233/dottttt/actions/runs/51259217878/job/158337010515) 的常规 1939 项回归、真实 HTTP 和桌面启动步骤通过；固定首写候选仍因 `assistant_store.py` 新结构改变而拒绝启动，不能算作 Windows 标准用户工作区验收。没有改写校验、补跑特殊工作流或发布。Linux 已安装源码载荷逐条模型目标保存/清除的合成验收不是实际模型、真实手机或原生冻结包中该操作的证据。

## 12 月 23 日 8b2dbe9 后续托管复核

[`8b2dbe9`](https://github.com/timi233/dottttt/commit/8b2dbe9d77ba5b7ba8ec9c199da23e03eb588c42) 截至本轮已验证 **5/8**：Ubuntu/Arch 源码及两套原生包、Windows 安装版均通过；两个 macOS 作业仍排队。Ubuntu 备份计数错误已实际通过 20/20。Windows 源码 [固定首写候选检查](https://github.com/timi233/dottttt/actions/runs/51255893812/job/158326097723) 因 `assistant_store.py` 新 V3 结构改变而拒绝启动旧固定候选；常规源码回归没有断言失败，但不能将整个作业计为通过。现有 Windows 安装候选不含新增 Unix 单条模型入口。两个 Linux 原生包验证了归档模块及离线界面，而不是新增按钮的实际模型请求；私有 Linux 安装源码的独立逐条合成实测见对应验收，不能替真实模型或冻结包的按钮运行证据。

## 12 月 23 日 120a4af 后续托管复核

[`120a4af`](https://github.com/timi233/dottttt/commit/120a4af9ad116c1b84fb83326dbcb26f2976e317) 标准作业 **6/8** 通过（包括 Mac 源码、Apple silicon 原生包、Arch 源码、Ubuntu/Arch 原生包、Windows 安装版）。Ubuntu 源码作业的 [实际备份预览 20/20](https://github.com/timi233/dottttt/actions/runs/51250523679/job/158308532306) 无失败，但旧计数恰好要求 17，导致后续门槛报红；新版验收要求三个组的已知最低覆盖、全部发现的用例都通过且零跳过。Windows 源码 [固定候选基线检查](https://github.com/timi233/dottttt/actions/runs/51250523660/job/158308531104) 因 `server.py` 哈希变化而拒绝启动独立首写候选，不是该候选的 NTFS 产品通过或失败证据。没有盲目更新候选校验或把这个门槛计为通过。

新增的[普通 Unix 桌面逐条本机模型](evidence/desktop/ORDINARY_NATIVE_TEXT_ONCE.md)只允许显式确认当前文字。无真实模型的合成网络验收不改变此前真实模型盲测分数；Windows 标准用户数据保护、真实手机及发行授权门槛仍不通过。

## 12 月 23 日 7bd9561 同提交跨平台复核

[`7bd9561`](https://github.com/timi233/dottttt/commit/7bd95615ccce03783885b03e51c6ae6fe0d6b34b) 的标准托管作业 **7/8** 通过。[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/51245211889/job/158291028495) 的实际 Edge `test_keyboard_same_focus_after_unsent_and_failed_reply_read` 已通过；Windows 源码与 Ubuntu、Arch 的源码及原生安装包均通过。[Apple silicon 原生 `.app`](https://github.com/timi233/dottttt/actions/runs/51245211692/job/158291028407) 通过普通离线启动与同一会话重开等检查。macOS 源码作业未被托管 arm64 运行器分配，GitHub 记录容量/队列原因；无执行步骤，因此非产品测试失败，也不能算通过。没有改变工作流或重新运行。原生包仍未签名公证或发行，真实设备、真实模型及 Win11 普通用户的工作区门槛不变。

## 12 月 23 日离线附件核对版本后续验收

[`c4f23cf`](https://github.com/timi233/dottttt/commit/c4f23cfb90d27cea3cbb023416ff611c6bea8523) 的标准托管作业 **5/8** 通过：Windows 源码、Ubuntu 与 Arch 的源码及原生安装包；两项 macOS 作业执行前取消，未验。Windows 安装版作业中，构建、安装、清单及相关附件/模型/键盘步骤通过，但 [Edge 手机页面专项](https://github.com/timi233/dottttt/actions/runs/51240560147/job/158275699474) 的 33 项中 1 项失败，不能计为整个作业通过。新流程将过期发送许可的只读刷新提前至用户点击「继续提问」时；旧测试在此动作之后才开始统计，仍期待下一次发送前再刷新。后续验收分别核对该动作的唯一空 bootstrap，以及之后显式发送、同 ID 重试和读取的准确顺序与焦点；不降低撤权、重复发送或数据范围控制。修正后的 Linux 私有 WebKit 合成回放不能替代新版 Windows Edge 或真机通过证据。

## 12 月 23 日范围保护与跨平台后续验收

[`53ab27f`](https://github.com/timi233/dottttt/commit/53ab27f8301c870b115a6441e5fa3cd4308a1073) 的标准托管作业 **7/8** 通过：Windows 源码及安装版、Ubuntu 与 Arch 的源码及原生安装包，以及 Apple silicon 冻结 `.app`。macOS 源码作业在执行步骤前取消，未验证。Mac 冻结包验证真实 Aqua 启动、三次进程的同一离线会话与占用端口保护，不是普通混合附件模型或真机通信验收。[Mac 原生包日志](https://github.com/timi233/dottttt/actions/runs/51235600837/job/158259292210)、[Windows 安装版日志](https://github.com/timi233/dottttt/actions/runs/51235600889/job/158259291736)。

## 12 月 23 日普通桌面路径与独立盲测

开发提交 [`1c2b4c9`](https://github.com/timi233/dottttt/commit/1c2b4c96aefa380b1d20dc02d2256dfa80d444cb) 的标准托管作业 **6/8** 通过：Ubuntu 与 Arch 各源码和原生包、Windows 源码和已安装应用。两个 macOS 作业在排队后被取消，未执行步骤，不算通过也不能归因于产品代码。Windows 已安装应用的真实 Edge `test_first_turn_receipt_survives_failed_root_read` [本轮通过](https://github.com/timi233/dottttt/actions/runs/51229396484/job/158238691357)。

独立新的 18 题/54 份合成原件（纯 TXT、混合 TXT/DOCX/XLSX；中英文）盲测从普通 Linux 桌面入口走逐任务授权，经本机回环固定 Qwen3-4B Q4_K_M / llama.cpp b8250 GBNF。独立评分前固定问题及原件摘要；未公开题目或标准答案。实际仅发送 **5 题**，5 个完整 HTTP 200；第六题在授权和 POST 前因评测宿主重复同进程启动 Tk 的跨线程回收 SIGABRT 中止，未重试。不能据此确认普通独立进程启动也会崩溃。严格候选 **0/18**，实际用户可见 **0/18**（已发送两项都是 0/5；其余 13 题未发送并保留预定分母，不能说是模型答错）。三题被系统拦下，两题的实际可见引用来自原件却不满足问题范围。可解析 JSON、引用实际存在并不等于语义正确。该次授权已经用完，不再启动模型或下载；不提升默认模型，不宣称开放附件问答通过。后续验收应使用不同独立 OS 进程和外部监督清理，并采用新的独立测试题目，不以旧盲题作开发输入。

## 12 月 22 日同一提交的托管验收

[开发提交 `1b54e85`](https://github.com/timi233/dottttt/commit/1b54e851057924b448ae555fcc4b2c7cd0539c0f) 的四平台标准任务 **8/8** 通过。旧的一次性 Windows 候选作业按配置跳过，不计入通过数。以下证据只绑定该提交，不构成正式发行判定。

| 环境 | 已核实证据 |
| --- | --- |
| Windows 源码 | [源码与独立注册首写候选](https://github.com/timi233/dottttt/actions/runs/51002710463/job/157459421448)：全组 1688 项，431 个平台条件跳过，0 失败；另在独立可丢弃 NTFS 上确认空库、首个 DDL 拒绝、另一个明确准许的对照。 |
| Windows 安装 | [托管实际 EXE 与 Edge](https://github.com/timi233/dottttt/actions/runs/51002710463/job/157459422017) 通过；手机准备度仍为 `workspace_not_proved`，未创建配对、TLS 监听或新数据库。 |
| Ubuntu、Arch、macOS 源码 | [Ubuntu](https://github.com/timi233/dottttt/actions/runs/51002710617/job/157459421736) 1575 项、71 跳过；[Arch](https://github.com/timi233/dottttt/actions/runs/51002710617/job/157459422137) 1575 项、81 跳过；[macOS](https://github.com/timi233/dottttt/actions/runs/51002710617/job/157459422093) 1673 项、229 跳过，均 0 失败。 |
| 原生包 | [Ubuntu .deb](https://github.com/timi233/dottttt/actions/runs/51002710564/job/157459422081) 与 [Arch x86_64](https://github.com/timi233/dottttt/actions/runs/51002710564/job/157459422621) 首次安装及卸载后再装均核对全部包内资源，分别 402、439 个路径条目。 [macOS Apple silicon .app](https://github.com/timi233/dottttt/actions/runs/51002710470/job/157459421533) 验证可见 Aqua、Launch Services、三次进程、原会话三条消息及占用端口保护。 |

**独立交付闸门仍未通过。** Windows Server 2025 托管运行器及注册首写可选候选不是普通 Windows 11 非管理员的真实安装和持续工作区保管。Linux 用户目录安装恢复指定会话不是四平台完整恢复。Linux WebKitGTK 私有回环的配对、断线草稿与单次发送不是 iPhone 真机。真实本地模型开放附件问答最后留出分数仍为 2/18；确定性原文字段及数量合计测试不改变分数。未生成可正式分发的签名/公证包或授予发行许可。

## 12 月 21 日原生专项更新

- [Windows 备份读取 `3235cc7`](https://github.com/timi233/dottttt/actions/runs/50712153775/job/156484865108)是不同于复制的原生验收，结果为未验证；原日志只给出泛化失败，没有证据归因于某个句柄、SQLite 或共享权限。后续细分诊断不改变拒绝门槛，不重跑这个一次性作业。聊天提取仅在明确选择、验完结构的内存副本中保留准确会话 ID 和原消息顺序，未写出文件，也未接入恢复或普通安装。

- [Windows 备份原生验收 `0e25f6f`](https://github.com/timi233/dottttt/actions/runs/50708820777/job/156474416626)在真实 NTFS 的托管可丢弃配置通过。先确认回环服务的两条同名离线会话，再停止接收新请求、等待正在处理的请求结束，把主库只读复制到显式新目录；原库及租约的文件身份、权限、长度和字节不变。副本按原会话 ID 核对完整消息，独立的同名目标对照没有覆盖。未验证普通安装内可用、恢复、重启后工作区权限、Windows 11 普通用户或手机。
- 同一提交的标准作业 **6/8** 通过。[Windows 源码](https://github.com/timi233/dottttt/actions/runs/50708820711/job/156474416380)的关闭提示用例未看到提示，[Windows 安装版](https://github.com/timi233/dottttt/actions/runs/50708820711/job/156474416738)的浏览器回执丢失用例未显示原消息；这两项不能记为通过。手机页的同名会话切换提示及较早的凭据过期用例本轮实际浏览器通过，不代表真机续聊。

- [Windows 可选源码验收 `0fc73af`](https://github.com/timi233/dottttt/actions/runs/50699141664/job/156443717166)在托管 Windows 的真实 NTFS 配置中通过：在两段 SQLite 首次打开前核对文件身份与保护，保存一条离线合成会话，并在清理后核对原回执。这不是普通安装启用或连续持有穿过目录发布的证明。现有「返回助手」可保留同一个仍在运行的进程；[真正退出后的工作区接管](evidence/desktop/ORDINARY_RESTART_AUTHORITY_BOUNDARY.md)仍需独立身份依据。没有调整旧工作区权限或默认入口。
- [iOS 模拟器原生用例 `5d8a91b`](https://github.com/timi233/dottttt/actions/runs/50699783019/job/156445743652)已用预装环境成功构建、启动模拟器、进入指定 XCTest，并清理本次设备。原时限内无前台和可见标记，验收未通过；不能判断样例应用是否已启动，未测试 Safari、手机配对或续聊。
- [macOS 桌面源码 `5d8a91b`](https://github.com/timi233/dottttt/actions/runs/50699782924/job/156445858304)在键盘用例期间因 Tk 对象跨线程回收而中止；隔离复现发现更早的 Word、附件恢复及借用窗口测试会留下 Tk 对象。后续清理只修改测试，正式窗口、超时及通过条件不变，原生桌面结果须按新提交核对。

## 12 月 21 日 Windows 默认安装对照

[`3c19bdc` 的一次性托管验收](https://github.com/timi233/dottttt/actions/runs/50689272780/job/156412490161)通过：在可丢弃的 Windows Server 2025 当前用户配置中按默认路径安装；核对真实快捷方式的目标与空参数，再直接启动对应 EXE。首次启动创建一条合成会话，正常退出，第二次启动恢复同一个会话 ID，随后再次正常退出。两次退出后的本机端口均实际独占绑定成功。测试不等于点击开始菜单，也没有接触真实用户数据。

同一提交的 [Windows](https://github.com/timi233/dottttt/actions/runs/50689272666)、[三平台源码](https://github.com/timi233/dottttt/actions/runs/50689272720)、[macOS 原生应用](https://github.com/timi233/dottttt/actions/runs/50689272665)和 [Ubuntu、Arch 安装包](https://github.com/timi233/dottttt/actions/runs/50689272631)共 8 项通过。该验收明确没有证明 **Windows 11 普通用户安装、普通安装的私有工作区、iPhone 真机续聊或可发布性**。私有工作区的[创建及退出接桥](evidence/desktop/FRESH_ORDINARY_SHUTDOWN_HANDOFF.md)是单独的源码联测，未接入默认安装。

### 后续源码回归与验收边界

同一后续提交 `3c2c22f` 的托管任务 6/8 通过。Windows 安装版、macOS 原生应用和两款 Linux 安装包通过；[Windows 源码](https://github.com/timi233/dottttt/actions/runs/50692193633/job/156421788981)在测试服务绑定端口后的数据库初始化期间超时，[macOS 源码](https://github.com/timi233/dottttt/actions/runs/50692193700/job/156421789143)因 Tk 对象被其他线程回收而中止。后续只为 Windows 超时加脱敏定位，不增加时限或补跑；Tk 用例已用隔离真实 X11 复现并验证清理修正。新提交的原平台结果应单独核验，不能沿用这 6 项。

Windows 新工作区可选运行器仍不接入默认安装。隔离测试验证：管理服务尚未就绪时请求退出，不会开始任务和提醒。仍需 Windows 原生工作区证据。iOS 模拟器的诊断现在区分收到 HTTP 请求和写完响应；两者均不证明 Safari 界面或手机续聊。

## 12 月 20 日验收更新

| 开发提交 | 同提交的托管证据 | 未通过或未执行 |
| --- | --- | --- |
| [`9b9d5c0`](https://github.com/timi233/dottttt/commit/9b9d5c08c61edca830e409b1029f569ac0d025bf) | [Windows 源码与实际安装](https://github.com/timi233/dottttt/actions/runs/50638214924)、[三平台源码](https://github.com/timi233/dottttt/actions/runs/50638215002)、[macOS 原生 .app](https://github.com/timi233/dottttt/actions/runs/50638214869)和 [Ubuntu、Arch 原生包](https://github.com/timi233/dottttt/actions/runs/50638214867)共 8 项通过。 | 普通 Windows 安装内检查实际返回工作区未证明；没有 iPhone 真机、真实模型或公开安装包。 |
| [`4473be5`](https://github.com/timi233/dottttt/commit/4473be544cbfdb2e3dcc2e97125818dfcfedd3bd) | [Windows 源码与实际安装](https://github.com/timi233/dottttt/actions/runs/50594660640)及 [macOS、Ubuntu、Arch 源码](https://github.com/timi233/dottttt/actions/runs/50594660691)实际运行 5 项，均通过。Windows 隔离手机页 25/25、Edge 键盘续办 21/21。 | 该提交未触发 macOS、Ubuntu、Arch 原生打包；普通安装工作区仍未证明，未做 iPhone 真机续聊。 |
| [`fddb895`](https://github.com/timi233/dottttt/commit/fddb89537d4fe606b92d47bac15ce8eba6455b9c) | 8 项托管作业中 7 项通过，包括 [macOS 原生 .app](https://github.com/timi233/dottttt/actions/runs/50592600845)及 [Ubuntu、Arch 原生包](https://github.com/timi233/dottttt/actions/runs/50592600954)。[Windows 安装烟测](https://github.com/timi233/dottttt/actions/runs/50592600828/job/156109602274)中的主库保护和原生菜单步骤通过。 | Windows 安装作业整项未通过：隔离手机页第二条回复未在断言时限内显示，后续 Edge 等步骤跳过。该用例在 `4473be5` 重验通过，历史超时根因未确认。 |

[实际 Windows 安装版](https://github.com/timi233/dottttt/actions/runs/50594660640/job/156115905464)启动时发现主库缺失而相关文件仍在，会停下来提示，不建空库；恢复原库后重开同一条会话。普通 EXE 的原生菜单在首启与重启都能打开和关闭相应面板；窗口标题不代表工作区已证明。独立的本机检查仍为 `workspace_not_proved`，不配对、不开放手机监听。安装物未发布。

[最新已验的 Windows 普通安装版](https://github.com/timi233/dottttt/actions/runs/50638214924/job/156252181656)进一步用实际窗口执行「检查本机工作区」，再显式复制脱敏清单。不是只开窗，更不是正面的私有工作区证明。应分开记录三个门槛：

1. **现状检查**：在同一台 Windows 的已运行应用里，能否只读核对当前工作区与准确选中的既有会话。即使得到 `local_scope_only`，也只证明当前表面状态。
2. **首次写入及重启**：创建新工作区时必须先建立私有边界，并持续核对同一库直至写入和关闭；重启要有独立的同库证明。不能把临时预置的私有夹具、当前快照或更改旧目录权限当作证据。
3. **真机续聊**：仅在单独获准的设备上，同一条 Windows 会话与同名另一条会话分开，iPhone 只能续接正确的一条。核对重连和重启无重复发送。隔离 TLS 和假模型只用于回归，不代替真机与模型质量验收。

较早的四平台托管回归检查点是 [`7c45f9b`](https://github.com/timi233/dottttt/commit/7c45f9b343407d7693e34ae6e491f336175e07c9)。[Windows 回归和隔离安装](https://github.com/timi233/dottttt/actions/runs/49712867665)、[macOS Apple silicon 原生应用](https://github.com/timi233/dottttt/actions/runs/49712867905)、[Ubuntu 与 Arch 安装包](https://github.com/timi233/dottttt/actions/runs/49712867663)及 [macOS、Ubuntu、Arch 源码回归](https://github.com/timi233/dottttt/actions/runs/49712867756)全过。未发布安装包，未验收目标电脑、真实手机或通用附件模型。更早的分平台证据详见[托管记录](evidence/desktop/HOSTED_655D763.md)。

## 12 月 17 日托管安装记录

12 月 17 日的候选 [`b06b099`](evidence/desktop/HOSTED_B06B099.md)：同一提交的四平台源码及安装回归通过，记录与 [JSON 验收清单](evidence/desktop/HOSTED_B06B099.json)均绑定该提交与树。Windows 普通安装的手机检查仍未通过真机配对条件；这不是可下载、已签名或已通过目标设备验收的版本。

[开发提交 `7d93962`](https://github.com/timi233/dottttt/commit/7d93962c89642f6cb7de5f47c9649a8b0c0b2852) 的[当期托管记录](evidence/desktop/HOSTED_7D93962.json)绑定提交、树、运行和作业编号。Windows 用户级安装与 Edge 续办、macOS Apple silicon 的临时应用与原生 Aqua 窗口、Ubuntu 24.04 amd64 与 Arch x86_64 的原生包管理器安装分别通过。三平台 Linux/macOS 窗口回放证明两次启动复用原会话，并拒绝重复进程和占用端口。Windows 普通安装的手机检查仍返回 `workspace_not_proved`；隔离的协调和本地所有者夹具不能当作产品手机入口。

可离线检查该记录的一致性，不启动应用、不联网：
```sh
python -B evidence/desktop/hosted_install_evidence.py evidence/desktop/HOSTED_7D93962.json \
  --expected-commit 7d93962c89642f6cb7de5f47c9649a8b0c0b2852 \
  --expected-tree fbc980d315c4b7626c9840403140076ee52a984c
```

导出新记录时，先按完整提交查询 `push` 的运行，再从各作业原始检出日志核对 `git log -1 --format=%H`，不能只把请求过的提交号填回作业字段。相关安装步骤必须实际通过，跳过无效。Windows 的普通安装回归还须单独记录手机设置检查保持本地并正常关闭；缺项、跳过或失败时不能凭安装作业总览通过验收。这一步不验证真实手机配对。命令成功只代表该记录满足托管检查，不验证记录签名、可下载文件、目标机、真机或模型。即使四个平台全绿，`release_ready` 仍为 `false`。没有公开安装包，也不能把这个记录用于更新后的提交。

### Windows 安装版现状（12 月 17 日）

截至 2026 年 12 月 17 日 19:35（北京时间），[提交 `7d6b60d`](https://github.com/timi233/dottttt/commit/7d6b60d38d1242ff59b881e9882a4ddee3e9a541) 的 [Windows 隔离安装](https://github.com/timi233/dottttt/actions/runs/50039238265/job/154269889147)已验证原生窗口、Edge 续办、正常退出、重装恢复及卸载保留数据。普通安装版可打开「手机续聊设置检查」，这次检查到 `workspace_not_proved` 即停止，没有选择 TLS 文件、生成邀请、分配手机端口或新建数据库。测试专用 TLS 入口不属于普通安装版。

同一提交的[隔离 NTFS 工作区只读检查（6/6）](https://github.com/timi233/dottttt/actions/runs/50039238455/job/154256781528)和[隔离原生 Tk 新建、保存与退出（2/2）](https://github.com/timi233/dottttt/actions/runs/50039238455/job/154256782021)是源码证据。前者只核对当前内容，不能确认是上次的工作区；后者不是已安装的界面。普通安装版没有独立工作区入口，也不能配对真机。

20:02 核验更新：Windows 源码首轮有一个隔离 TLS 用例连接中断；[同提交复跑](https://github.com/timi233/dottttt/actions/runs/50039238265/job/154269885844)通过，运行 1,325 项、跳过 327 项，另通过本机端到端回归。[macOS Apple silicon 可见 Aqua 窗口](https://github.com/timi233/dottttt/actions/runs/50039238249/job/154269871305)和 Ubuntu 24.04 amd64、Arch Linux x86_64 的[原生包安装](https://github.com/timi233/dottttt/actions/runs/50039238357)也按同一提交核验。首轮 TLS 中断的具体原因未证实；这些是托管验收，不代表有可下载的安装包或已验证用户电脑与手机。

## 12 月 16 日验收快照

这是开发证据快照，不是发版判定。[c7d8d0](https://github.com/timi233/dottttt/commit/c7d8d0c5e384054447b92da798cc31efcbdeeefa) 是本快照已核实四组托管任务通过的同一提交，不能把它的结果沿用到后续候选。

| 平台 | c7d8d0 已核实 | 还没验证 |
|---|---|---|
| Windows x64 | [托管源码、原生 Tk 与 HTTP 回归](https://github.com/timi233/dottttt/actions/runs/49760513258/job/153293978335)；[临时 Inno 用户级安装](https://github.com/timi233/dottttt/actions/runs/49760513258/job/153293977610)覆盖窗口、Edge 交接、退出、重启和卸载恢复 | 签名可交付安装物及目标 Windows 普通用户现场；Windows 手机后端另列，不从安装测试推断 |
| macOS Apple silicon | [原生 arm64 .app](https://github.com/timi233/dottttt/actions/runs/49760513346/job/153293978775)复制到隔离 Applications，核对临时签封后以原生 Aqua 运行并恢复原会话 | 已签名、公证的发行物，真实 Finder/Gatekeeper 环境及目标 Mac；不涵盖 Intel Mac |
| Ubuntu 24.04 amd64 | [隔离容器内](https://github.com/timi233/dottttt/actions/runs/49760512942/job/153293977724)以发行版包管理器安装 .deb，再以普通用户打开实际 X11 窗口并复用会话 | 目标桌面由系统菜单启动、真实安装与回滚；未保留可供分发的签名包 |
| Arch Linux x86_64 | [隔离容器内](https://github.com/timi233/dottttt/actions/runs/49760512942/job/153293977931)以 pacman 安装 .pkg.tar.zst，再以普通用户打开实际 X11 窗口并复用会话；不是 ARM64 | 目标桌面由系统菜单启动、真实安装与回滚；未保留可供分发的签名包 |

同一提交还通过 [macOS、Ubuntu 和 Arch 源码运行回归](https://github.com/timi233/dottttt/actions/runs/49760513032)。没有可下载的正式安装物，也未用目标电脑或真实手机做本快照验收。

**另有 Linux 隔离证据：**

- `5d1808a`：隔离本地回归 1,172 项通过、19 项按环境跳过。另从同一源码构建 Linux 冻结可执行，真实 X11 首启点取消不建库，确认才建立私有工作区；从窗口正常退出后，无参数重开继续使用同一个数据库及会话，未迁移另一份合成旧库。普通启动仅开启本机助理回环监听，手机入口和模型均未开启。这不是本提交的原生 .deb、Arch 包、Windows EXE 或 macOS .app 验收。
- `c7d8d0`：隔离全量回归 1,182 项通过、19 项因环境跳过。Linux 私有回环的同一浏览器配对恢复 10/10；独立分进程的拒绝对照 6/6，以及明确开启后重新授权的正例 1/1。普通入口仍关闭。这些隔离结果不代表真实手机、目标网络或用户安装版已通过。

**独立交付门槛：**

- **Windows 自有手机后端**：普通桌面的[手机续聊检查](evidence/mobile/NATIVE_OWNER_INTEGRATION.md)不创建配对或监听；[独立 Windows 进程控制证据](evidence/mobile/WINDOWS_INHERITED_CONTROL_ACCEPTANCE.md)已在本快照的 Windows 源码任务通过；它验证的是独立测试子进程，不是已接到安装版的手机后端。仍需在获批目标 Windows 和真实手机上验证第一方 HTTPS 配对、指定原会话处理、回执、断线和撤权；不拿 Linux 回环试点替代。
- **开放式附件问答**：支持的原文字段核对与开放式答复分开。不能从附件证据核实时，显示「附件问答 · 未给出结论」和「尚不能核实」，可回看原文，不把未知当事实，也不把未核实当作已答对。[真实留出评测](evidence/local-model/QWEN_OPENQA_FROZEN_AGGREGATE.zh-CN.md)严格 2/18，证据缺失和冲突组均为 0/6；开放式附件问答仍未达标，未启用默认模型。
- **安装与恢复交接**：先锁定同一候选和实际待验安装物，保存独立的摘要；由验收人员在经授权的一次性目标配置中，从系统入口正常启动、退出、再开原工作区，并核对默认离线及无手机监听。普通用户不需要替验收人员排错，也不需要降低系统保护。签名和分发是后续决定，不由这些测试代替。

## 当场操作与通过判据

| 场景 | 当场操作 | 通过判据 |
|---|---|---|
| 会话跨端接力 | 用真实本地模型建立两个独立会话，写入不同的合成信息。桌面宿主在线时，用手机续聊已授权的原会话；停止宿主，再启动后从手机重新查看 | 在线时仍由电脑本机模型处理，按允许的历史续聊，不串线。宿主停机期间不报作已处理；重启后可恢复已有会话，同一请求不得自动重跑或越权继续。记录模型版本及实测入口 |
| 可控记忆 | 保存偏好、两端读取，再修改和删除，继续给同一个模型新的消息 | 下一轮只读最新有效偏好。移除后不再注入，不能将外部文本当授权 |
| 附件闭环 | 分三条消息投入同一真实测试任务，中途重启；重复其中一条回调，再补最后一份 | 只做一次，输出列出三份实际使用的文件；能打开真实交付物，内容和来源可对照 |
| 主动跟进 | 创建一项等待结果的任务，关闭客户端；让任务发生关键变化，再打开客户端。另测失败、重复事件和已读后重启 | 没达到条件不通知；达到后一次，能定位结果；失败不是完成，已读不会复活。定时提醒单独测试，不替代事件触发 |
| 审批与回执 | 对明确目标的一项本机动作先拒绝，再测试另一项批准、网络重试及重启 | 拒绝无副作用；只执行批准的对象和内容；重复请求不重复执行、不覆盖无关文件；有真实回执 |
| 自有消息入口 | 手机与目标电脑完成一次配对；手机发送多轮消息，由电脑本机模型处理；再断线重连、撤销及重复发送 | 手机与电脑显示同一会话；未配对设备和已撤销设备读写均拒绝；同一请求不会重复执行或写入。飞书不属于入口或发布依赖 |
| 四种主机运行和恢复 | 在 Windows、macOS、Ubuntu、Arch Linux 的隔离环境完成各自安装或启动、桌面＋Web、任务续办、退出及恢复 | 同一版本提供可复现安装/启动步骤；Windows 安装包不依赖全局 Python；端口冲突不接管别的服务；重启或重装后数据可恢复。CI 不代替最终目标机验收 |

证据记录应区分「合成协议」「隔离真实软件或模型」「用户授权目标机/渠道」三类，并注明提交号、配置范围、未通过的步骤。核心场景有一项未验证，就不能宣称整体验收完成。

[产品场景回放](ACCEPTANCE_REPLAY.md) 可先在临时工作区复跑对话和记忆、附件续收及审批交付，生成明确区分通过和未验证项的证据。它不替代自有入口的真机配对和四种主机的验收。

[真实本地模型证据](evidence/local-model/REAL_MODEL_EVIDENCE.md)另外核验内容，不把附件接收与模型答对等同。真模型通过流程与跨会话，但同组三附件六问未稳定答对并给出正确来源；因此附件内容质量仍未达标。
## 仍待验收的边界

- **Windows 文件变化**：托管安装与日常运行回归通过，但不能代替目标电脑。独立的[降权启动对照](https://github.com/timi233/dottttt/actions/runs/48474359448/job/148906154114)没能在相同受限令牌下执行固定 Python 语句，脚本的 NTFS 权限对照未开始。不能据此推断具体的 Windows 权限问题；文件变化监控保持关闭，不降低保护，也不把诊断当作发布通过凭据。
- **多附件事实及出处**：原文预览核对本机文件，不判断模型答复是否正确。过去逐题正例只被要求输出值，并非值与引用同时通过。[同模型真对照](evidence/local-model/MATCHED_GROUNDING_EVIDENCE.md)统一要求 `LABEL: VALUE | FILENAME`，两轮干净及合成嵌入样本中，批量与逐题的值和正确来源同时得分均为 0/6；逐题调用更多、耗时更长。暂不采用自动逐题重试，不追改旧分数或默认提示。这次新增的[离线评分器](evidence/local-model/grounding_score.py)验证计分规则，不验证模型。自测：`python -B -m unittest discover -s evidence/local-model -p test_grounding_score.py`。
- **自有消息入口与目标机**：真实手机配对、电脑执行、跨端续聊、撤销和重放保护要单独验。回环合成数据、托管系统和真机现场证据分开记录。

### 桌面与手机分别验收

- Windows 安装包必须用真实安装程序在隔离环境覆盖桌面、浏览器续办和卸载重装恢复。[目标机只读预检](evidence/desktop/README.md)用于技术人员核验安装物、冲突及数据保留，不能替代目标机实际验收；不要把此项交给用户排错。
- 手机布局先回归 320、390、430 CSS 像素：没有横向溢出，主要操作具备至少 44 像素的触控区域，从通知进入准确的附件任务、核对原文并返回对话。浏览器模拟不是实际手机接入。跨设备还须有[私有接入与撤销](evidence/mobile/PRIVATE_MOBILE_ACCEPTANCE.md)的端到端证据；仅独立请求策略通过不表示配对或远程网关已启用。
- 自有服务的配对、会话授权和请求去重按[跨设备验收](FIRST_PARTY_CHAT.md)核对；不需要、也不使用外部 IM 账号。
- 对话中新增的附件按钮只打开明确的工作台操作；不得从时间、文件名或全局通知推断一项附件工作归属某个会话。

补充：同样的 0.5B [格式约束](evidence/local-model/GRAMMAR_GROUNDING_EVIDENCE.md)与[无关示例](evidence/local-model/GRAMMAR_EXAMPLE_EVIDENCE.md)未改善事实和出处。1.5B [原题](evidence/local-model/MODEL_SIZE_GROUNDING_EVIDENCE.md)包含可识别的值与来源，但未遵守约定格式；[未见题](evidence/local-model/HELDOUT_GROUNDING_EVIDENCE.md)仍未达到联合门槛，不能据此启用新模型默认值。

会话中的关联卡片仅来自该会话的明确关联记录；从工作台选择任务，在当前会话确认后才保存，切换会话丢弃旧响应。不得把外部渠道任务改绑到任意本机会话。

移动端准备项：配对/撤销存储、只读最小化状态和手机状态页目前彼此独立，不连接现有服务，默认断开。真实配对仍须经过已授权的私网 HTTPS、许可资源映射、显式退出与真机验证。出处原句校验仅在离线回放中使用，证明字面来自已准入文件，不能证明该句支持答案，也不作为默认模型已达标的证据。

Windows 常规回归与安装包验证在同一提交并行，可分别完成但两者都须通过。另有仅回环的 HTTPS 合成证书测试，不能代替已获授权的私网入口和手机实测。

补充：[证据编号实验](evidence/local-model/EVIDENCE_ID_EXPERIMENT.md)在同一个隔离真实模型改为先选原件行、由程序填入值和出处。原有四组精确联合均为 6/6，新合成组三附件 5/6（漏答一项，缺失项回答无依据）。没有上线或通过开放附件问答，发布门槛不变。

### 最新证据边界

- [真实模型记忆测试](evidence/local-model/MEMORY_REAL_MODEL_EVIDENCE.md)：数据层 8/8 正确传递新增、编辑和删除；模型严格答题仅 2/8。删除的数据并未进入新请求，但模型仍可能把另一项偏好误答成已删除项，故不把该模型设为默认。
- [任务通知崩溃恢复](evidence/browser/PROACTIVE_CRASH_REOPEN.md)和[批准后回执丢失](evidence/browser/APPROVAL_LOST_RECEIPT.md)覆盖真实浏览器、本机服务重启和重复请求，不代表系统推送、外部渠道或目标设备通过。
- 手机三附件在隔离的回环 HTTPS 服务可完成一次入库、一次处理和一次结果；隔离入口已用真实 Chromium 操作三附件界面、撤权和重试；还可在单独授权后于同一会话核对一份有明确来源的结构化结果，默认入口及私网不开启。真机操作、目标机和开放式模型问答仍未验收。
- [三附件双语留出](evidence/local-model/THREE_FILE_BILINGUAL_HOLDOUT.md)：重复核对减少错误断言，但正确事实和出处仅 3/10，歧义 0/2；不改变默认模型或提示。
- [跨设备出站方案](evidence/mobile/OUTBOUND_PHONE_TRANSPORT_DECISION.md)仅是候选。无网络夹具验证短租约、单次领取、断线重试和撤权，尚未验证真实身份、转发服务或设备。
- [出站测试链路真模型回放](evidence/mobile/first_party_outbound_real_result.json)：仅隔离回环 HTTPS、单条合成消息；浏览器到同会话回信约 2.06 秒（不含启动），重复发送没有重复推理。不是手机网络、真实登录认证或通用问答验收。
- [隔离配对与同库回复的联合回放](evidence/mobile/OUTBOUND_ENROLLED_DURABLE_GATE.md)：隔离 Chromium 完成明确授权，桌面用独立证书领取；一次真模型回合在同一 SQLite 中保存和恢复。合成撤权测试不让迟到回复落盘，也不声称中止已开始的推理。未安装或部署真实手机／电脑接入。
- [Unix 桌面单命令入口](INSTALL_UNIX.md)：隔离 Debian X11 已实测关主窗口和 Ctrl+C 只停止本次启动的服务、重开复用指定数据库；macOS、Ubuntu、Arch 的此入口仍以各自托管结果为准，不等于目标机安装。
- [Qwen3-4B 固定质量对照](evidence/local-model/QWEN_PINNED_COMPARE.md)：已冻结附件和记忆请求并自测断点恢复、隔离前检，此处是评测方案；另见下文固定真实对照结果。
- [手机续聊的浏览器交互回放](evidence/mobile/OUTBOUND_ENROLLED_HUMAN_FLOW.md)：隔离 HTTPS 下，手机宽度实测邀请、短码、等待、获准会话名、发送和撤权；迟到回复和撤权前草稿不会重新出现。没有部署或连接真机。
- [重启续收与恢复](ACCEPTANCE_REPLAY.md)：之前登记或无法核对来源的任务不因模型设置变更自动发送。附件仍可离线核对；需模型的旧纯文本任务须重新提交。没有扩大新任务的模型授权。
- [隔离双轮续聊回放](evidence/mobile/OUTBOUND_ENROLLED_TWO_TURNS.md)：同一配对设备与会话串行完成两轮。第二轮只带上主人明确允许的第一轮用户原文；不会读取助手回复、其他会话、附件或全局记忆。此处用合成模型，不算真机、多轮真实模型或一般历史续聊验收。

- [Qwen3-4B 固定真实对照结果](evidence/local-model/QWEN_FIXED_QUALITY_RESULT.zh-CN.md)：附件明确事实与正确文件名 10/10，但缺失与歧义各 1/2，仍有两次错误肯定；记忆链路 8/8、严格回答 6/8。未改变默认模型、真机或交付门槛。

- 隔离安装的本地附件闭环见[可重跑证据](evidence/desktop/INSTALLED_LOCAL_ACCEPTANCE.md)。明确字段查找可给出原文出处，并区分缺失、同值重复和冲突；这不证明普通自然语言的模型答复可靠。
- [记忆明确字段模式](evidence/local-model/SAVED_PREFERENCE_FORMS.md)的另版产品格式实测为 8/8 应用答复；未修改冻结的 Qwen 基线计分。这只覆盖明确已保存字段的答复，不替代普通聊天的模型记忆验收。
- 手机断线后的查看操作在隔离 Chromium/TLS 中能查询同一条已接收消息，并在完成后查看原回复；不自动重发、授权不变。真实手机上的跨设备续聊仍未验收。

### 12 月 13 日开发候选

- **附件与记忆**：本机工作台可识别有限的中英文原文字段问句，逐行匹配带出处；任何一个文件不是纯字段行时，不把格式不支持误报成字段不存在。明确问本人一个已保存偏好可直接从当前记录核对。不替代开放问答、附件内容理解或普通聊天记忆的真实模型验收。
- **断线与回执**：手机在请求尚未发出时保留本页草稿；提交后回执不明仍只按原请求核对。Web 审批回执丢失时只读核对同一完整预览，区分待核对、已批准未确认写入、已写入和已拒绝。Web 与原生桌面收到通知已读回执后即移出旧条目，后续刷新失败或旧快照迟到也不复活；只读核对不会再次提交。结果仍可打开。本地浏览器和隔离桌面测试不等于真实手机、目标机或系统推送。
- **安装**：Unix 可用可信构建记录中的源码摘要锁定安装或更新；Windows 托管安装用例核对同一暂存包的测试前后摘要。不是签名或发布，也不能替代目标环境。

### 12 月 14 日交付核对

12 月 14 日核对的候选是 [`9d60655`](https://github.com/timi233/dottttt/commit/9d6065585d4f69cfa6d83c4d0b21c150df766948)。隔离完整回归 619 项通过、8 项按环境跳过。[Windows 托管回归及 EXE 安装验证](https://github.com/timi233/dottttt/actions/runs/49232161401)与 [macOS、Ubuntu、Arch x86_64 用户态](https://github.com/timi233/dottttt/actions/runs/49232161434)均通过；托管安装过程验证了三附件、四次启动、重复事件去重、导出内容一致，以及卸载后保留原资料。未发布安装包，Arch 容器也不等于目标设备验收。

- **附件与记忆**：桌面可在有限的中英文字段问法下按文件标出一致、缺失、空值和冲突，并给出原文出处。记忆的旧窗口编辑和删除会被拒绝，不覆盖更新的记录。这两项不替代真实模型对开放问答和普通聊天记忆的验收。
- **审批与提醒**：原生审批回执丢失时只读核对原批准对象，不重试执行；提醒能定位到原始消息，重启不重复。未将本地结果算作系统推送或外部事件接入。
- **手机续聊**：隔离 Chromium/TLS 回放通过；[Safari 模拟器探针](https://github.com/timi233/dottttt/actions/runs/49273895323)仅验证 iOS 26.2 模拟器成功启动。测试宿主的 Xcode 构建超时，未打开 Safari 或产品页面。这不是产品在 Safari 上通过或失败的证据。验收仍须在获批目标机与真实手机上完成配对、同一会话由本机模型执行、断线及撤权，并单独验证开放式附件答复能在证据缺失或相互矛盾时如实说明。

### 12 月 15 日开发候选

- **手机**：已确认送达后，若回复读取失败，手机仅能查询原回复，不会提示重发。已在隔离 Chromium 窄屏复验，并用独立桌面进程覆盖强制退进程、旧配对失效、重新授权后继续，以及撤权拒绝迟到回复。仍未做真机 Safari 或真实私网验证。出站客户端候选不挂默认入口，不包含真实接入配置。
- **附件**：桌面可离线查哪份原文提到指定词并展示来源，不把原文提及当作模型作答。此轮精确字段验证器仍独立；第二轮接入的是受控字段核验，不是通用模型答案校验。新的 [双语开放问答回放](evidence/desktop/ATTACHMENT_OPEN_REPLAY.md) 用故意错误的合成回复验证评分和界面边界；不能据此宣称真实模型质量通过。

### 12 月 15 日第二轮开发候选

- **附件核验接入工作台**：受支持的中英文单字段问题必须逐份核对完整批次。原件缺失、字段冲突、占位值或格式不支持时不发布共同值，也不绕到模型猜答；普通摘要仍明确标作未核验。隔离浏览器在重启前后核对原文和下载，未调用真实模型。这不是开放式问答验收。
- **电脑端明确授权**：Windows 与 Unix 启动逻辑支持由受信的本机调用方注入隔离适配器，默认不启用。桌面对明确设备及会话展示审批，撤销拦截未移交的回复。隔离 Linux/X11 用两个启动器与独立进程验证授权、重启和去重；不是 Windows 目标机或真手机验收。真实身份、转发和设备仍未连接。

### 12 月 15 日第三轮开发候选

[本轮四平台日志与安装摘要](evidence/desktop/HOSTED_655D763.md)：五个托管作业均检出同一提交。三附件离线实装通过；测试包未分发。

- **逐份附件核对**：桌面支持受控的中英文单字段逐份问法。分别列出已核对的值、原文行和出处，明确区分缺项、单文件内冲突、重复行和不支持的格式；不合并不同文件的值，不把模型草稿标成已核验。隔离浏览器与 LocalAPI 验证跨重启、三附件、同名文件和下载一致，不等于开放式问答通过。
- **桌面出站隔离适配器**：只允许显式注入的本机回环 mTLS，验证证书、会话和精确范围；默认不连接、不监听、不接受外部配置。在隔离环境验证连接、撤销、重启去重和超时，不代表真实设备配对或生产服务。查看授权状态不再竞争处理消息需要的锁；权限判断和撤销规则不变。

### 12 月 15 日第四轮托管核对

[开发提交 `4adc59c`](https://github.com/timi233/dottttt/commit/4adc59c43f84c1ea5103e779130e0bc35fd112f0) 的 [Windows 回归](https://github.com/timi233/dottttt/actions/runs/49497922743/job/152380671245)、[Windows 隔离实装](https://github.com/timi233/dottttt/actions/runs/49497922743/job/152380670659)、[macOS](https://github.com/timi233/dottttt/actions/runs/49497922827/job/152380667947)、[Ubuntu](https://github.com/timi233/dottttt/actions/runs/49497922827/job/152380667576) 和 [Arch x86_64 容器](https://github.com/timi233/dottttt/actions/runs/49497922827/job/152380667950)均通过。四组常规回归各发现 741 项，通过 / 跳过依次为 674 / 67、700 / 41、722 / 19、716 / 25。Windows 使用临时 EXE，未保留可下载的交付物；隔离授权驱动不代表安装后启用了手机入口。三附件离线交付保留证据；真机配对和目标机验收仍未完成。

[真实模型三附件留出汇总](evidence/local-model/QWEN_OPENQA_FROZEN_AGGREGATE.zh-CN.md)：单次隔离 Qwen3-4B 严格通过 2 / 18，缺失和冲突题各 0 / 6。没有传输截断；仅从能切出的不合规 JSON 前缀复核也没有新增通过题。字面上有引用并不等于引用支持结论。结果不能作为发布或启用模型的依据。

另一次独立合成盲测（2026-12-22，基线 `a766ea9`）：18 题、54 份虚构同名原件，经显式同意的真实本地评测通路发送 6 次。5 次获完整答复，第 6 次达到 90 秒期限，后 12 题未发送，均计入 18 题分母。模型候选严格 1/18（明示 1/6、缺证和冲突各 0/6），实际可见语义答复严格 0/18；这不是完整样本的模型准确率，也不能与前次不同题组直接比较。没有重试或默认模型变更。本轮新增可选结构约束、待核对模型建议展示与超时状态回执仅经隔离合成端到端核验，真实模型效果尚未复测，仍不通过开放问答和正式交付门槛。

[普通本机桌面附件建议](evidence/desktop/ORDINARY_ATTACHMENT_MODEL.zh-CN.md)：独立于评测窗口，已通过 Linux 私有工作区实际原生入口 + 合成回环服务的一次用户同意、三份同名原件、严格回包与可见来源建议、重启状态零重发。配置默认关闭，仅支持三份限定 TXT；Windows 普通入口尚未开通，手机只读重查不扩大原授权。真实模型尚未复测，不代表开放语义答案已通过。

普通产品扩展：1–8 份限定 TXT 均支持完整清单核对，实际普通 Linux 原生入口复验 1、3、8 份及超限拒绝，提问/总字节预算与单次授权边界不放宽。另有独立 [Word/Excel 位置适配器](evidence/desktop/OFFICE_SOURCE_ADAPTER.zh-CN.md) 已核对部分默认模板，未接入模型；[iOS 模拟器诊断及 Safari 拒绝访问验收计划](evidence/mobile/IOS_SAFARI_ACCEPTANCE_NEXT.md) 未执行 Xcode，不构成产品模拟器或真机通过。Windows 旧版工作台 seed 的 COMMIT 超时仍未证实锁持有者，只补充失败诊断，原测试期限、重试与数据策略不变。

2026-12-23 后续：[普通混合附件建议](evidence/desktop/ORDINARY_ATTACHMENT_MODEL.zh-CN.md) 接入已有 Word/Excel 严格位置适配器。真实 Linux 原生普通会话同批 TXT、两份同名 Word 与 Excel，核对每个原件 SHA-256、允许一次后仅发送指定本机服务的文字/位置，真实合成回包分别展示原段落、工作表/A1；关闭前后/同一会话重启不重发。隐藏文字、公式缓存、未知格式整批未发送；纯 TXT 原有请求字节保持兼容。未执行实际模型，GBNF 只核对请求中携带的语法；不是通用 Office 支持，也不是发版许可。

Windows 安装版反馈的独立网页缺陷：新消息已持久化、回复已收到，但后台会话列表 GET 失败会覆盖操作回执。已用实际 WebKitGTK/回环/SQLite 让真实已提交首条消息与列表 503 交错并复现；现在列表同步失败有独立可见状态，不覆盖已完成操作的回执，旧失败不能覆盖新恢复状态。两个真实浏览器用例通过；Windows 安装版仍须新 CI 复验，未宣称数据库 COMMIT 的潜在争用根因已修。

### 12 月 15 日本机 Excel 核对候选

- [本机 XLSX](evidence/office/XLSX_INTAKE_READINESS.md)：指定一个工作表、一列常量等于给定值，再列出匹配行的另一列。结果列出原工作簿 SHA-256 和两格的地址、原值。只处理本机明确投递的一份兼容工作簿，不计算公式，不编造缺项，不给混合文件批次输出部分答案。Markdown 和原件可分开下载并核对；不生成、修改或自动打开 Excel 文档，不用于手机、不发送给模型。
- [手机出站的本机会话锁定](evidence/mobile/OUTBOUND_WORKSPACE_SELECTION.md)：候选独立 HTTPS 启动需要明确选中的私有 SQLite 工作区和确切会话；换库、换文件或同名不同会话不能继承选择。仍无真机可用入口、实际认证和批准后的私网验收，不能当作手机交付。

候选 `9fe5928` 的 [Windows 实装与全量复跑](https://github.com/timi233/dottttt/actions/runs/49531860946)及 [macOS、Ubuntu、Arch x86_64 用户态](https://github.com/timi233/dottttt/actions/runs/49531860852)通过。首次 Windows 全量超过 12 分钟，在回归尚在推进时被中断；原提交只重跑该项后通过（836 项，75 项按环境跳过）。Windows 隔离安装验证不等于用户目标机验收，安装包仍未发布。

### 12 月 15 日同会话附件任务候选

- 在本机会话选中文件后，收齐再一次提交。登记固定当前会话、任务原文及有序的文件名和 SHA-256；重试只能复用原登记，按同一顺序接收，不新建重复任务。不同会话的同名记录不能互见；旧工作台入口不变。
- 原会话可以追踪该任务，工作台仍可打开原件、下载带出处的结果。普通聊天不把这些文件塞进模型上下文；支持的原文核对与开放式问答仍分开验收。仅凭会话中的任务关联，不授权手机读取或上传附件。

### 12 月 15 日关窗后的原附件续传

- 本机确认过但未收齐的任务可回到原会话续传。只重选并核对余下原件；原任务编号、收件顺序及文件摘要不变。没提交过的草稿不会恢复。另一窗口若已收件，过时页面先重新核对，不当成新任务提交。工作台只提示回原会话续传，不接管上传。
- [浏览器回放](evidence/browser/test_chat_attachment_resume_browser.py)核对跨进程及两标签页竞争；[安装回放](evidence/desktop/INSTALLED_LOCAL_ACCEPTANCE.md)覆盖已装原生客户端换进程补件。普通手机读取仍无该清单、文件名、摘要或原文授权；[隔离 HTTPS 回放](evidence/mobile/test_desktop_inline_resume_boundary_tls.py)不等于真机接入。

### macOS Apple silicon 应用候选

[应用构建说明](INSTALL_MACOS_BUNDLE.md)提供单独构建和核对自带 Python/Tk 的 macOS Apple silicon 应用候选。首次选择新建前不创建默认工作区，应用只开本机回环端口，不自动启用本机模型或手机服务。回环启动与重启测试、原生 Aqua 测试、真实目标机验收和发布签名是不同证据。没有发行安装包，不把直接运行可执行文件算作 Finder 或 Gatekeeper 验收。

### 原生桌面包装复验

- [macOS Apple silicon 实际托管](https://github.com/timi233/dottttt/actions/runs/49548635504/job/152556551459)针对提交 `14f7fd9` 构建并复制了原生 `.app`。核对 ad-hoc 封印和实际可执行文件摘要；两次真实 Aqua 窗口复用原会话，拒绝重复实例和端口冲突。没有运行用户目标机、核对 Finder 启动或签名公证发行。
- [Ubuntu 和 Arch x86_64 原生安装候选](INSTALL_LINUX_PACKAGES.md)输出各自格式、自带桌面运行时和只启动应用的菜单项。临时安装验证、已有数据隔离和正式分发分别记录；不会把 Linux 兼容包、Arch 容器或桌面图标等同目标机完整交付。

- 候选 `26ee9a9` 的 [Arch x86_64 原生打包验收](https://github.com/timi233/dottttt/actions/runs/49554148586/job/152576072830)通过：在断网的独立容器中用 `pacman -U` 安装，核对包数据库和已装可执行文件，再由普通用户经私有 X11 两次打开可见窗口。重启后还在原会话，重复启动和端口冲突不影响已启动的服务。没有发行，也没有在用户目标机安装。
- 同候选的 [Ubuntu 24.04 原生打包验收](https://github.com/timi233/dottttt/actions/runs/49554148586/job/152576073225)首跑未到安装阶段：构建镜像缺少 PyInstaller 需要的 CPython 3.12 共享库。Ubuntu 源码回归和隔离环境解包复验不能代替实装。

- 补齐构建镜像的共享库后，`2df9541` 的 [Ubuntu 24.04](https://github.com/timi233/dottttt/actions/runs/49558498780/job/152591431117)与 [Arch x86_64](https://github.com/timi233/dottttt/actions/runs/49558498780/job/152591431383)均通过原生包管理器隔离实装；两次普通用户可见窗口恢复同一会话，重复进程和端口冲突未接管服务。相同开发提交的 [Windows](https://github.com/timi233/dottttt/actions/runs/49558498952)也通过了回归和临时 Inno 实装。均不是用户目标机验收或签名发行。
- 本机配对控制与工作区生命周期绑定，已经退出的旧控制器不能读取、撤销重启后新工作区的配对。浏览器测试等待首个实际拒绝回执后再核对提示；仍未连通真机。

### 12 月 16 日同会话接力候选

- 协调层只接受已经确认的设备与会话范围，单次交接严格按 `poll → ready → publish`；先确认是否仍能交接，再取回复。内存组件不写会话记录、不自动开机运行。下面的独立服务候选仅显式使用回环 HTTPS；普通安装仍不会启动它。协调层会接触正在处理的正文，不是端到端加密。
- [适配器隔离验收](evidence/mobile/test_coordinator_adapter_contract.py)让实际桌面适配器、会话库和读写路径接上协调组件，替换套接字与模型输出。覆盖重开数据库后原会话校验、交接后回执丢失时查原回复且不重跑、交接前撤权不发出正文。不是实际 HTTPS 或手机证据。
- [真机验收前置检查](evidence/mobile/real_pairing_acceptance.py)只核对步骤和脱敏计数，不能从自报记录认定真机通过。真实验收仍须先明确受控服务、浏览器信任、独立手机身份、桌面注册与撤销。再以授权的目标桌面和授权手机跑一次合成会话，桌面用本地模型回复；真机掉线重连只能查看原回复、撤权之后不能再读或发。v2 记录还要分别观察手机实际发出的本轮请求次数（含自动重试）和接收端收到的受控重放次数，不能从最终只有一条回复倒推，也不能直接沿用旧计数。默认不开放账户、附件、历史或其它设备，不把这一关替换为安装验收。
- 桌面可精确核对「这三份附件里，哪些附件的『状态』是『通过』？」（用界面示例中的「」或中文双引号）。匹配、不匹配、无法判定分别列明；保留文件顺序、原文行和文件摘要。只覆盖兼容的纯文本字段，不把结果算作开放式模型问答通过。
- 小屏续聊中的长消息默认收起，可展开全文；读取回复失败时把「查看回复」留在消息附近，重连只查原回复，不重发、不缓存正文。已在隔离 Chromium 的 320、390、430 像素布局下验证，不是 iPhone 或系统软键盘实测。
- 已选工作区在接收、保存和交接回复时复核文件身份与私有权限。隔离双向 TLS 中，`READY` 后给数据库新增硬链接会终止交接，协调层收不到回复正文；不是对所有系统级文件更改的原子保证，也未在 Windows 真机复测 ACL。
- 桌面证书登记候选以独立 CA 和已登记的证书指纹核对 TLS 身份。隔离内存握手验证范围绑定、单次使用和持久撤销；不会发放真实证书、建立服务、认证手机或向某一设备授权发消息。


### 第一方独立服务：仅回环联调

- [独立进程回放](evidence/mobile/run_standalone_coordinator_acceptance.py)用真实 Chromium 手机页面、独立 HTTPS 协调进程、独立桌面服务进程及临时 SQLite 跑通配对和同会话回复。只用合成数据与合成模型，控制管道仅用于夹具的精确授权；这不是普通安装的配对引导或真实手机验收。浏览器首读被中断后，可以重新查询原回复，未重发、未再次处理，另一个会话未变化。
- [服务负向回归](test_mobile_coordinator_service.py)覆盖桌面证书撤销或旧回复已确认时，已在内存生成、尚未开始交接的回复不再出线。仅对单次非阻塞 TLS 交接作边界核验；已交给传输层的字节不能撤回，部分交接不重试、不报作送达。
- 服务仍默认关闭且仅绑定回环；待补正式的桌面与服务授权引导、真实凭据管理与独立信任。公网或局域网、真机、真实推理和上线部署须单独验收，不能用隔离回放替代。

### 本机人工审批试点

- [本机暂存与逐条审批回放](evidence/mobile/OUTBOUND_NATIVE_STAGING_ACCEPTANCE.md)先由已配对浏览器和独立登记的桌面建立范围。本机原生审批之前不能收发；生效后单条消息仍须核对完整原文、目标对话及两项权限。拒绝、内容或编号不符、过期和撤销均不能触发新的处理。
- 试点控制面仅在同一进程内交换不可由网络构造的对象。回放使用本机预选的合成请求编号和真实同源浏览器接口；不是普通手机编辑器的待审核入口，也不是两个独立进程之间的正式配对引导。真实手机、独立的手机意图凭据、真实模型和部署仍需分别验收。

- [普通手机编辑器发起待审请求](evidence/mobile/run_quarantined_operator_acceptance.py)在真实 Chromium 回环环境里使用页面生成的请求编号。人工确认前仅保留一条短期待审原文，桌面不会领取、调用模型或写入会话；确认原文后仅处理一次，复查和撤权都使用原请求。协调服务仍仅在显式隔离试点中启用，协调端与桌面授权控制仍同进程，未测试真机或独立生产部署。
- Unix 安装清单显式包含本机续聊代码依赖的协调器、收件箱和设备证明模块。纳入安装载荷不等于打开监听或自动配对，普通启动仍不启用试点。

### 本地试点的两条独立验收

- [显式本机操作入口](evidence/mobile/run_loopback_operator_entry_acceptance.py)用新建隔离工作区、已独立登记的桌面和操作方提供的 TLS 材料开启本地试点。普通安装不启用；每条仍须人工核对。可信撤权先停止该范围，清掉待审内容后再删除配对。此处协调和桌面授权控制仍同进程。
- [Linux 原生跨进程授权回放](evidence/mobile/OUTBOUND_NATIVE_STAGE_PROCESS_ACCEPTANCE.md)另证实桌面进程可在原生确认后，沿可信父进程传入的匿名通道激活已锁定范围；通道不传消息、操作编号或凭据。进程结束、拒绝、范围不符或迟到授权均不放行。它不授予任何单条消息，也不能替代生产控制面、真机或独立手机发送证明。
- [本机网页工作台](evidence/browser/test_docx_workbench_browser.py)另可对一批标准 Word 正文逐份查同一原文字段，回查物理段号、原文和原件校验值。不读取表格、修订、隐藏内容、宏、链接或不支持的结构，混合或不确定时不输出部分结论。没有使用模型。
- 本机试点的独立配对库允许正常的会话刷新与零等待设备复核并行。回归在人工批准后保持一笔独立配对写事务，验证本机只处理一次、原回复原样返回；不放松撤权或到期条件。

- [逐条授权跨进程回放](evidence/mobile/OUTBOUND_NATIVE_OPERATION_PROCESS_ACCEPTANCE.md)在 Linux 隔离环境使用独立协调器进程与真实原生桌面进程。手机大小的 Chromium 提出候选消息，本机人工确认原文后，另一个继承的匿名通道把精确许可交给桌面；桌面确认前不排队、不处理。重复不重跑，收不到确认与已确认撤销时不承诺送达，晚到结果不写入。另在桌面已安装许可后、有意在发送确认之前中断，协调器未入队、未执行。另验证桌面成功发出、协调器套接字收到的确认在状态机读取前被丢弃：实际超时，未入队、未执行。并非真实网络丢包或物理手机验收。
- 本机显式试点另提供可选原生逐条审核窗口，完整呈现原消息、确切设备和会话。发送及读取原回复必须分别勾选，关闭窗口、超时或改换范围默认拒绝。普通安装不会自动打开试点。
- Word 正文核对会完整扫描普通长说明段并保留物理段号。命中的原文段落本身过长会列明附件及段号并保留整批不输出，不拼接或截断原文。
- Word、Excel 的开放式提问会明确标记未给出结论，不伪装成已完成字段核对。保留原件回查和支持的查询示例；拒答不会触发模型或输出推断。

### Linux 独立启动：仅候选组件，未接入安装入口

- 密封启动描述符只核对原生侧独立批准的范围与对应两条匿名控制通道。独立子进程能验证内核封印、直接父进程、描述符角色与单次使用；此描述符不提供授权，不含私钥、消息或回复。
- 已经由可信调用方启动的目标进程可按 pidfd 精确回收。必须先确认子进程仍持有原始通道描述符，才移交所有权；实际操作撤销回执和进程退出是两个独立状态。退出或超时不报作撤销已确认。
- 子进程准备接口可核对应用实际拿到的本机工作区、已有会话和已绑定的回环后端；此接口不报告界面可见，不授予发送权，不启动模型。正式固定子入口、独立受保护配置、启动交接屏障和原生窗口就绪仍缺，普通启动和安装包继续默认关闭。

- [手机冷开找回原回复](evidence/mobile/test_coordinator_phone_browser.py)只在原配对设备、原会话和仍有效的授权里提示一条可领取的已完成回复。手动点击才读取，不重投，也不恢复原问题。撤权、换代、过期或已被另一页领取不会泄露旧内容。普通连续续聊在重新核对原授权后才可开空白新稿；单次人工审核不会顺延。尚未进行物理手机验收。

### 原生 Word 附件和独立设备授权候选

- 桌面会话的「＋附件」可以把多份普通正文 DOCX 一次提交到原会话，重启后仍可回查各份原件。网页版会话选择器和手机入口未开放 Word，开放式附件答复仍不达发布门槛。
- [联合撤权回放](evidence/mobile/OUTBOUND_ENROLLED_JOINED_EGRESS_RACE.md)组合精确手机握手请求、双方独立登记和同一配对会话检查，在 Linux 隔离网络上对真实 TLS 回包做合成验收。最终交付前撤销任一项可阻止回包；已成功交给 TLS 的字节不能撤回。测试只接到候选回复交付，尚未把配对、收件与桌面领取接入同一授权控制，不是生产入口或真机验收。

- 独立 Linux 回环配对试验仅可用已登记的同一手机凭据完成临时配对。发出的临时回执不代表数据库已提交或可聊天；提交失败、短写或断开不会创建有效会话，也不重发。尚无正式确认激活步骤，未接入普通手机端或真机。
- [安装态 Word 续传](evidence/desktop/installed_local_acceptance.py)另覆盖三件中一件已收时退出，重开只补传余下两件，并在再重启后回查三份原件。仅为隔离 Linux 安装证据。

- [独立 Linux 回环配对确认](evidence/mobile/OUTBOUND_ENROLLED_CONFIRM_WIRE_ACCEPTANCE.md)候选让同一登记手机凭据用新的连接确认同一次配对。确认回执丢失可核对原配对，不会再创建会话或延长有效期；撤权后不会发旧成功回执。手机控制器仅在模拟协议验证，未接真实页面；已确认的配对也不会被默认聊天入口使用。未验收实际手机或私网。

### 12 月 16 日独立配对后选定会话

- 环回候选可在当前配对确认后，由电脑端另行批准一条确实存在的会话。独立 TLS 验收中，断线重连只返回会话就绪状态；未经批准、撤回或重新配对不会继承旧许可。不读取历史、不提交消息、不调用模型。
- 当时，手机端检查组件只在用户明确操作后请求就绪状态，尚不接入普通安装版界面。仅验证云端隔离环回，未验证实际手机、外部网络或用户机器，不是发布候选。后续状态见[12 月 17 日 Windows 安装版现状](#windows-安装版现状12-月-17-日)。
- 已安装桌面版的附件选择按会话隔离，取消或切换会话后旧选择不会进入草稿；完整成功提交之前，退出仍需要重选未提交草稿。混合多文件中有损坏 Word 时，本次选择不导入，界面指出出错文件，保留原会话及此前草稿。

### 独立手机单条续聊：隔离云端试点

- 配对、分享指定会话、允许发送是三次不同选择。试点只允许一条手机新文字与该条回复，不读取旧对话、记忆或附件；已授权的旧编辑页碰到换会话后不会投到新会话。
- 隔离本机的真实 TLS 与固定合成回执验证了：发送回执丢失后能按原任务查看，不重发、不重复调用；回复写库碰到短时忙只补写同一结果，用户若在此时撤回就不写入也不向手机返回。
- 默认不开放该流程；未验证真实 Windows 与手机、正式信任部署或真实模型效果，不是可交付安装功能。
