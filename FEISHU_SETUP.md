# 飞书单人附件收件适配器

**目前只做了离线适配与合成事件验收。** 没有连接飞书账号、安装 SDK、注册应用、公开回调、读取聊天或发送消息。此模块不是成品验收，也不自动启动。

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
- `fetch_file(resource, max_bytes)` 必须按请求中固定的 `message_id`、`file_key` 获取该条已获准消息的 `type=file` 资源；不跟随消息正文中的 URL。调用方设置连接与读取超时，并在流读取至 `max_bytes+1` 时停止，避免超限内容载入。返回原始 `bytes`；暂时取不到可返回 `None` 或抛 `ResourceUnavailable`。可在专用 worker 对原件调用 `retry_files(limit=8)`，它不重跑成功件。SDK 下载器和失败分类尚未接入。
- `queued_jobs()` 仅返回当前配置路由的 Inbox 待处理记录，并附精确的 `scope`。本机 processor 可用 `inbox.read_bytes(scope, batch_id, event_id)` 逐份取回。显式创建受控接收器后，受信任的本机集成代码可用 `workbench.register_feishu_jobs(bridge)` 将同一数据库的已收齐任务接入正常处理和通知。仅 Python 内部入口，无 HTTP 注册、自动发现或飞书回发。通过合成消息到本机结果的测试，不等于真实消息端到端。

## 真实连接必须另行授权并验收

- 先由用户和租户管理员核准：专用企业自建应用、允许的测试私聊、测试账号、文件范围、保留方式和是否允许在飞书回复。不要复用个人 CLI 授权或群机器人；只用合成测试文件。应用密钥不得写仓库、聊天或日志。
- 按[官方长连接文档](https://open.feishu.cn/document/ukTMukTMukTM/uYDNxYjL2QTM24iN0EjN/event-subscription-configure-)启用专用应用的 WebSocket 事件订阅，选 `im.message.receive_v1`，核对[官方 v2 事件模型](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/im/v1/model/p2_im_message_receive_v1.py)和[消息字段](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/im/v1/model/event_message.py)。长连接需要出站网络，无需公网回调；官方要求在 3 秒内处理事件，需实测持久入队速度并在回调之后下载。保持单桥接实例，关闭 SDK 的明文事件调试日志。
- 收私聊时，按管理员界面和[官方消息 FAQ](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/guide/faq)采用可用的最小私聊读取权限，例如官方列出的 `im:message.p2p_msg:readonly`；下载资源需另核当前接口权限。文件下载接口见[官方 API 列表](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1)及[官方 SDK 请求模型](https://github.com/larksuite/oapi-sdk-python/blob/v2_main/lark_oapi/api/im/v1/model/get_message_resource_request.py)。不申请全量群聊或历史记录权限，也不添加发信权限来验收仅收件流程。
- 验收要用受控真实连接证明：一条开批指令、三个真实私聊文件事件、一次重启/投递复放、一条待办、一次有文件来源的本机结果；跨人/群/应用或过期消息应拒绝。除非另有明确授权，不向消息平台自动回发。仅当这一真实路径跑通才可标明已接入。

## 重现离线验收

```console
python -m unittest test_feishu_intake -v
```

用合成 Feishu 2.0 包与临时 SQLite 运行；不产生真实外部动作。测试覆盖三文件分发、重启、重试、身份与时间隔离、提交中断恢复、下载与回调分离，并用现有 Inbox 按摘要读取原始合成字节。
