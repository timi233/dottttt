# 飞书只收不发：专用真实账号试点

**状态：待授权、未连接。** 此清单针对 Personal Agent `dfa7fbb` 的 `feishu_pilot.py`。试点验证飞书手机或桌面客户端 → 专用机器人私聊 → 本机工作台一条可核对的结果通知。不是飞书内对话、不是消息回发、不是手机浏览器远程连接，也不验证模型事实。平常个人账号、群聊、现有 CLI 和工作数据库均不参加。

### 1. 明确允许再开，并记下回退责任

- 用户与租户管理员分别明确批准专用测试租户/自建应用、两条**租户**权限、1 位获准收件人及其唯一机器人私聊、运行电脑/时间、合成资料、保留和撤销。另一个专用测试账号只在其本人及管理员也已授权、而且确有必要时参与负例，不能接入任何现有工作账号。
- 管理员开启机器人能力，应用可用范围默认仅获准试点账号，确认内部联系人/外部联系人隔离，不入群。用官方 SDK 出站长连接处理 `im.message.receive_v1`，无公网回调，不需开启局域网监听。以发布给专用测试范围的**已生效版本**为准，不用只保存的草稿充当授权。
- 在任何启动前通过管理员授权的可信企业记录或隔离 SDK 引导取得**同一个应用命名空间**的 `cli_…`、tenant key、允许的 `ou_…` 和该用户的 `oc_…`，不要把其他应用的 Open ID 复制过来。如果管理员无法安全确认绑定，先停，另行做专用应用内受控登记；生产桥接不从首次消息自动学习、不用通配路由。实际值、令牌和密钥只在本地受控路径处理，不进仓库或日志。
- 只开已同意的专用工作目录和本机数据库。授权机器如不能直连官方服务、需要代理或替代 CA，就停；不为试点移除设备现有安全配置。

| 飞书授权 / 官方接口 | 实际使用 |
|---|---|
| 订阅事件 `im.message.receive_v1`；`im:message.p2p_msg:readonly`。参见[官方消息 FAQ](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/guide/faq)、[长连接配置](https://open.feishu.cn/document/server-docs/event-subscription-guide/event-subscription-configure-/request-url-configuration-case)。 | `feishu_live._receiver` 用已认证 SDK 接收 v2.0 事件；`normalize_authenticated` 同时要求应用、租户、唯一私聊、发送者 Open ID，且 `sender_type=user`、`chat_type=p2p`。单聊权限不是资源下载权限。 |
| `im:message:readonly`。参见[官方消息 API 与权限对照中的 Obtain resource files in messages](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1)。 | `ResourceFetcher._fetch` 使用应用 tenant token，固定 `GET /open-apis/im/v1/messages/:message_id/resources/:file_key?type=file`，只抓已接受事件的资源。这是覆盖单聊与群聊的**读权限**，不能假称凭据本身只能读这一条私聊；权限需明确批准，另用应用可用范围、运行时身份/路径限制来约束实际使用。不采用全读写 `im:message`，不申请发信、群事件、历史单独授权；程序也不调用群/历史 API。 |
| [自建应用取 tenant token](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)；无个人 OAuth 授权。 | `ResourceFetcher._app_token` 使用 app ID/secret 发到固定官方 HTTPS 主机 `POST /open-apis/auth/v3/tenant_access_token/internal`；token 只在内存。下载不跟随重定向、总限时 8 秒；仅识别允许的 UTF-8 文本，单件不超过 256 KiB。 |

以上为 **Feishu** 公开接口的最小组合，2026-12-10 核对。真实运行前在专用应用控制台再次确认；不因 Forbidden 给应用加发送/群/历史范围。若管理员不批准较宽的只读资源权限，可分别报告“仅事件接收可以验，真实附件试点未获批”，不能以个人 token 或复用现有高权限应用替代。

### 2. 由操作员验收，不让用户代为排错

1. 只在获批的独立环境按 [FEISHU_SETUP.md](../../FEISHU_SETUP.md) 固定依赖并用受控机制注入 `DOT_FEISHU_PLATFORM=feishu`、`DOT_FEISHU_APP_ID`、`DOT_FEISHU_TENANT_KEY`、`DOT_FEISHU_CHAT_ID`、`DOT_FEISHU_OWNER_OPEN_ID`、`DOT_FEISHU_APP_SECRET`。先用 `python -B feishu_pilot.py --check-config`；应明确无网络/SDK/数据库 I/O。获批时才在这一进程注入 `DOT_FEISHU_ENABLE=1`，以 `python -B feishu_pilot.py --run --db <独立私有数据库> --port 0` 运行。试点目录在 POSIX 由本人拥有并设 0700，Windows 用当前专用账户私有目录；不复用、覆盖或同步现有数据。只访问终端打印的 `127.0.0.1` 页面。
2. 在允许的真实私聊发 `/collect 3 核对三份合成附件，不外发`。 **一条附件消息一个文件**，按顺序发送 `fixtures/dispatch.txt`、`fixtures/stock.csv`；用“文件”，不要发图片、链接或转发包。等待这两件资源成功，再干净停止进程。运行以下本地核对命令，可见两份已收，结果和通知仍为零（未收齐不会出现在工作台）。不要为了观察中间状态手改数据库。

   ```text
   python -B evidence/feishu-pilot/verify_counts.py <已停止的专用数据库> partial
   ```

3. 用原授权和同一数据库重启。发 `fixtures/approval.md` 作为第三条文件消息，可引用开批消息。查本机助理应只出现**一条**结果通知，并直达已完成的同一任务；核对三个文件原文，下载 Markdown 后比对三份文件名与 SHA-256；离线节选不当作模型回答。干净停止后对同一数据库跑 `verify_counts.py <库> complete`：应得到 3 份、1 条未读通知，无别的任务或文件。
4. 若企业控制台支持并批准真实重投，要求平台重投某一**既有**文件事件；按[官方事件日志说明](https://open.feishu.cn/document/tools-and-resources/open-api-log-query)核对该投递确系同一事件/消息，并记录成功与用时。重传同名文件是新消息，不能冒充重投；没有官方可用路径就记录真实重投未观察到，不能凭模拟标绿。标记原有通知已读并再重启；没有新通知，原任务和同三份附件仍在。停止后核对 `verify_counts.py <库> after-read`，存储仍只有一条 `dismissed` 通知。若某下载失败，仅用明确批准的 `--retry-one-file` 重试同一已入队原消息一次；不能加权限、另发旧文件或关闭文件校验来制造绿灯。
5. 负例：只在另行授权的第二个**合成测试账号**上做同样的指令。按默认严格可用范围，第二人看不到机器人或平台不投递，记录“平台挡住”，不能谎称 SDK 实测收到了它。若经批准特意验证应用层，在专用试点窗口让平台送达第二账号自己的不同私聊，禁止发送个人文件；应无资源请求、无新增文件/任务/通知，不采集其他消息。能否官方触发源应用/租户不一致、群聊、旧批迟到消息由本方离线契约覆盖；没在真实控制台观测到的分别标记，不扩大权限来追求覆盖。
6. 证据只保留时间、版本、是否真实 SDK 连接、正例连续投递/收件计数、每次事件处理时长（官方日志可见时，核对是否 <3 秒）、跨重启结果、同事件重投与异人受到哪层阻断、结果摘要/通知计数。使用本地工作台和只读核对；程序主动关闭 SDK 线日志，终端回环链接不代表连接成功。证据中不记录真账号或回调 ID、正文、密钥，不为了证明收件而导出事件包。收齐且本机验收通过，才可标明“真实飞书只收件试点”；另分列未验证的真实重投、回发、模型事实或手机远程 UI。

### 3. 停用和清理

在授权窗口结束时 Ctrl+C，检查本次进程退出且该回环端口不再响应，移除这一个进程的环境变量及凭据引用。租户管理员仅对**这一个专用试点应用**撤销事件订阅、限制/撤销可用范围并轮换或撤销专用密钥，不能改其他应用。在批准的保留范围内保存合成统计；之后清理专用数据库、sidecar、测试帐号中合成消息等只按明确同意的范围执行。保留期间不把试点库接回业务库。收到非合成内容、身份不匹配、需增权或观测异常，立即停止并交还管理员处理，不继续尝试。

附件样例确定值（不涉及真实资料）：

| 文件 | 字节 | SHA-256 |
|---|---:|---|
| dispatch.txt | 41 | `ac378f406fb88fa23bd4268783097c3a5dd7b0d97da1fe799e7cf5aeb50e017d` |
| stock.csv | 21 | `a733fef6d89cd96989cc672d10c45270984d52289c4a7d9e2d24c442e0f260a2` |
| approval.md | 47 | `8873b4857ddd2ae3bc6df011f8f76871b3f385e7f73c06d9afab1c38639c06ee` |

验证脚本只读已停的专用 SQLite（拒绝未结 WAL/journal）；比较固定合成字节、持久事件与批次计数、结果及通知，不存在任何网络调用。它不能证明飞书给过权限或已经真实投递。[已验证的独立 SDK 断网证据](../../FEISHU_OFFLINE_CI.md) 与本试点严格区分。

验证工具的离线自测（在仓库根目录执行，不启动消息 SDK 或网络）：

```console
python -B -m unittest discover -s evidence/feishu-pilot -p test_verify_counts.py -v
```

用真实本机收件和任务代码处理合成样例，覆盖跨重启去重、非白名单拒绝、完成和已读、正文被替换与错误摘要的拒绝。
