# 飞书单人附件收件适配器

**目前只做了离线验收，包括官方 SDK 的事件契约和模拟文件下载。** 未连接飞书/Lark 账号、注册应用、公开回调、读取真实聊天或发送消息。长连接模块默认禁用，不随 Workbench 自动启动。

## 已验证的收件流程

1. 在已授权的**专用机器人私聊**里发 `/collect 3 整理这三份材料`（或 `收集 3 份：整理这三份材料`），明确声明文件数（1–32）。
2. 同一私聊可以连续发送三条普通文件消息；回复某条收集指令也可明确绑定原批。每个机器人身份只允许一个待收齐的批次。
3. 已认证的消息进入本机持久日记。下载由独立 worker 做，复投同一消息不会新增文件。缺件不提交；暂时下载失败的原消息可明确重试。三份全部就绪后，现有 Inbox 写入一条待处理记录，附每份文件的 SHA-256。
4. 对旧批的明确回复不会混入新批。没有回复关系时，以同一私聊的当前收集指令和消息创建时间绑定；迟到的、落在当前批开始时间以前的消息不会补进新批。如果客户端的上传时间恰好不明或跨两批，请明确回复相应收集指令，不靠猜测。
5. 只收 UTF-8 的 `.txt`、`.md`、`.csv`、`.tsv`、`.json`、`.log`，单份最多 256 KiB。路径、链接、群聊、其他发送者、合并转发和图片等不在此试点范围。尚无取消/换档功能；已经预留的失败件必须重试**原消息**，不能悄悄把另一份文件填进原来的位置。

## 模块边界

```python
from feishu_intake import FeishuIntake, OwnerRoute

# 这些不是凭据。必须从管理员已授权的专用试点确认后配置；
# 不允许从一条首次收到的消息自动学习“主人”。
route = OwnerRoute("cli_fixture", "tenant_fixture", "oc_fixture", "ou_fixture")
with FeishuIntake("isolated.sqlite", route, fetch_file=bounds_checked_downloader) as bridge:
    # 仅限已通过官方 SDK 长连接认证的 v2.0 事件，否则不准调用。
    bridge.stage_authenticated(verified_event_as_dict)
    # 然后让本机单独 worker 从 SQLite 读取，新事件无需在 SDK 回调里等待下载。
    bridge.drain(limit=8)
    jobs = bridge.queued_jobs()
```

- `stage_authenticated` 做结构、身份白名单与重复检查并提交 SQLite；它**不验证 HTTP 签名，也不会联网**。这个方法的名字说明调用前提，不是认证能力。禁止把它直接暴露为匿名 HTTP webhook。只在专用、已验证的官方 SDK 进程中调用；如果回调失败，不要提前确认成功。
- SQLite 日记、Inbox、同一数据库旁的独占桥接锁确保同一路由的重试与重启不会重复排队；原始 SDK 包和密钥不写数据库。保留开批指令、必要资源标识、文件内容和回执，使用私人目录保护该数据库。不向线上转发模型、用户会话或飞书附件。
- `fetch_file(resource, max_bytes)` 必须按请求中固定的 `message_id`、`file_key` 获取该条已获准消息的 `type=file` 资源；不跟随消息正文中的 URL。可选传输模块对请求和整次下载设限，超限时停止读取，不把文件完整载入。返回原始 `bytes`；暂时取不到可返回 `None` 或抛 `ResourceUnavailable`。可在专用 worker 对原件调用 `retry_files(limit=8)`，它不重跑成功件。下方可选的 `feishu_live.py` 已实现限时下载；它不在失败后无限重试。
- `queued_jobs()` 仅返回当前配置路由的 Inbox 待处理记录，并附精确的 `scope`。本机 processor 可用 `inbox.read_bytes(scope, batch_id, event_id)` 逐份取回。这个独立传输进程只写入本机 Inbox。受信任的本机集成代码可用 `workbench.register_feishu_jobs(bridge)` 将已收齐任务接到同一数据库的处理结果及通知；无 HTTP 注册、自动发现或飞书回发。请勿把“写进本机 Inbox”当成“消息端到端”。

## 真实连接必须另行授权并验收

- 先由用户和租户管理员核准：专用企业自建应用、允许的测试私聊、测试账号、文件范围、保留方式和是否允许在飞书回复。不要复用个人 CLI 授权或群机器人；只用合成测试文件。应用密钥不得写仓库、聊天或日志。
- 按[官方长连接文档](https://open.feishu.cn/document/ukTMukTMukTM/uYDNxYjL2QTM24iN0EjN/event-subscription-configure-)启用专用应用的 WebSocket 事件订阅，选 `im.message.receive_v1`，核对[官方 v2 事件模型](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/im/v1/model/p2_im_message_receive_v1.py)和[消息字段](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/im/v1/model/event_message.py)。长连接需要出站网络，无需公网回调；官方要求在 3 秒内处理事件，需实测持久入队速度并在回调之后下载。保持单桥接实例，关闭 SDK 的明文事件调试日志。
- 仅收件所需操作与权限（下列是待批准的清单，不是权限申请）：
  - [接收消息事件](https://open.feishu.cn/document/server-docs/im-v1/message/events/receive.md)：在专用自建应用启用机器人，通过 SDK WebSocket 订阅 `im.message.receive_v1`；计划只选机器人单聊权限 `im:message.p2p_msg:readonly`。发送者使用 app-scoped open ID，不用通讯录 user ID，不要加通讯录、群消息或发送权限。
  - [取消息中的资源文件](https://open.feishu.cn/document/server-docs/im-v1/message/get-2.md)：使用 tenant token，对已接受的消息 ID 和文件 key 调 `GET /open-apis/im/v1/messages/:message_id/resources/:file_key?type=file`。选择官方列出的只读权限 `im:message:readonly`，不是 `im:resource`，也不是可读写的 `im:message`。这个授权比“仅下载一条消息的文件”更宽；应用只按上述原消息取文件，不调用聊天历史接口。若管理员不能批准这个读取范围，则不要启动文件试点。
  - [获得企业自建应用 tenant token](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal.md)：使用获批的 App ID 与专用 App Secret，不另设消息发送权限。密钥只在已批准的实际启动时注入。
- 验收要用受控真实连接证明：一条开批指令、三个真实私聊文件事件、一次重启/投递复放、一条待办、一次有文件来源的本机结果；跨人/群/应用或过期消息应拒绝。除非另有明确授权，不向消息平台自动回发。仅当这一真实路径跑通才可标明已接入。

## 可选长连接进程：仅在真实试点获批后启用

`feishu_live.py` 只使用官方 Python SDK 的长连接和 `im.message.receive_v1` 入口。收到事件后先核对应用、租户、发送者 open ID 和唯一私聊 ID，再把合格事件入队；不监听 HTTP 端口，不读历史，不收群消息，不登录个人账号，也不发送消息。回调只做本机持久化；独立线程读取待处理记录、下载和提交附件。

仅在专用试点机的独立 Python 环境安装 [lark-oapi](https://pypi.org/project/lark-oapi/1.9.0/) 与 HTTPX；离线兼容验收使用 `lark-oapi==1.9.0`、`httpx==0.29.0`。普通本机工作台不需要此依赖。按系统的密钥注入方式仅给这个进程设置环境变量，不要把密钥写到命令行、shell 历史、配置文件或版本库。

| 环境变量 | 用途 |
| --- | --- |
| `DOT_FEISHU_PLATFORM` | `feishu`（默认）或 `lark`；两者的官方 HTTPS 主机固定，不接受自定义 URL。 |
| `DOT_FEISHU_APP_ID` | 已授权的自建应用 `cli_…`。 |
| `DOT_FEISHU_TENANT_KEY` | 该应用所在租户的 key。 |
| `DOT_FEISHU_CHAT_ID` | 唯一获准的机器人私聊 `oc_…`。 |
| `DOT_FEISHU_OWNER_OPEN_ID` | 该应用命名空间内、获准人员的 `ou_…`。 |
| `DOT_FEISHU_APP_SECRET` | 从管理员批准的密钥机制注入。只用于官方服务；程序不打印，不写数据库。 |
| `DOT_FEISHU_ENABLE` | 默认为关闭。仅 `1` 且显式传 `--run` 才可连接。 |

1. 先运行 `python feishu_live.py --check-config`。只检查配置格式、说明密钥是否已提供；不读取数据库、不加载 SDK、不联网，不代表权限或连接验证成功。
2. 确认试点机器和路径后，操作员才可设 `DOT_FEISHU_ENABLE=1`，运行 `python feishu_live.py --run --db /path/to/private-workspace.sqlite3`。使用 Workbench 对应的私有本机数据库，存放目录只向操作员开放，不用共享或同步目录。SDK 的连接初始化需要可信且直连的出站环境；进程不接受代理、替代 CA 或 TLS 记录文件的环境设置。
3. 处理和错误只保留本机必要记录，不输出事件内容。HTTP 文件下载仅访问相应 Open API 主机的自建应用 [tenant token 端点](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)和消息附件资源端点，不跟随重定向，不接受压缩传输；获取 token 和附件总时限 8 秒，单个文件上限 256 KiB。token 仅在内存缓存。
4. 停止用 Ctrl+C；收件队列仍保存在本机。暂不可取的附件不会自动反复下载。需要时，操作员停止当前进程后加 `--retry-one-file` 重启，额外尝试一条仍待取的原消息。停止后取消启用变量；需要撤销服务访问时，由管理员取消订阅并更换专用密钥。

## 内置离线路由预检

这是可以在**不安装 SDK、无密钥、无账号连接**时执行的检查。用用户和管理员分别确认的唯一租户、应用、人员及专用机器人私聊填写独立计划，再与进程的环境变量比较。不要从环境自动生成计划来“自证”，不要把首条消息当作授权；真实计划仅在私有本机保存，不入库、不贴聊天。以下全部为合成示例：

```json
{"version":1,"platform":"feishu","app_id":"cli_fixture","tenant_key":"tenant_fixture","owner_open_id":"ou_fixture","chat_id":"oc_fixture","delivery":"sdk-websocket","chat_type":"p2p","events":["im.message.receive_v1"],"scopes":["im:message.p2p_msg:readonly","im:message:readonly"]}
```

按上方表格设置对应的五个非密钥路由值；飞书平台默认 `feishu`，国际版应显式选 `lark`。执行 `python feishu_pilot.py --preflight < private-reviewed-plan.json`。检查匹配后只显示事件、权限与文件批次边界，不显示任何路由值。重复、额外和遗漏字段、多余权限或跨私聊都拒绝。成功也不代表已授权、已配置控制台、私聊身份属实或文件可下载；管理员仍需现场核对专用应用实际开放范围并明确批准。若运营环境无法接受这两个权限，不要转用范围更大的权限来试。不要向输入添加 App Secret、token 或密钥文件名。

## 单命令本机试点

在专用账号、专用私聊和机器另行获批后，优先用 `feishu_pilot.py` 的只收不发试点。先做上面的独立计划预检。`--check-config` 只检查字段格式，不核对计划。真实启动时，操作员须在专用进程设 `DOT_FEISHU_ENABLE=1`，注入获批的应用密钥，并用 `python feishu_pilot.py --run --require-route-plan --db /path/to/private-workspace.sqlite3 --port 8767 < private-reviewed-plan.json` 对这一次实际使用的设置再次核对；不符则不打开服务。为了兼容旧接入，单独使用 `--run` 不会核对计划；不作为本操作流程的验收。选择一个未占用的回环端口，不要抢占现有服务或复用其数据库；结束用 Ctrl+C。

试点会在同一进程中显示回环地址，把专用私聊的三份文本附件接到本地结果，完成后产出一次本机通知。默认只做离线附件核对，不使用模型推理、不向飞书回复。合成 SDK 与模仿的附件服务已验证入口、重启、回环通知与端口冲突；真实账号的权限和投递未验证。

## 重现离线验收

```console
python -m unittest test_feishu_intake test_feishu_live test_feishu_bridge test_feishu_pilot test_feishu_route_preflight -v
```

用合成 Feishu 2.0 包与临时 SQLite 运行；不产生真实外部动作。测试覆盖三文件分发、重启、重试、身份与时间隔离、提交中断恢复、下载与回调分离，并用现有 Inbox 按摘要读取原始合成字节。

若安装了可选依赖，测试还会调用真实 SDK 的离线事件解析/派发接口并模拟 HTTP 流，连接和认证的对外调用始终不执行。模拟覆盖延迟、限量、固定路由、拒绝重定向和重复投递；真实租户权限、3 秒持续入队和中断交付仍是试点验收项。
