# botd · 本地 bot 守护进程（bot 分支）

这个仓库有两条线：

- **dot 线**（`feat/dot-benchmark` 等）：本地个人助理，人坐在面前用。
- **bot 线**（本分支 `feat/bot`）：常驻在 Mac 上的 bot，按时间表自己干活，有事才找你。

botd 是 bot 线的第一个可运行版本（MVP）。它替代 Orca 里「定时自动化 + bot」那部分：一个守护进程管所有定时任务，一个本地网页面板看所有 bot、任务、下次运行、运行记录，并在面板里批准动作、改 SOUL 和记忆。

> This public repository must contain synthetic test data only: no credentials, real chat messages, personal files, or private endpoints. 真实的 SOUL、主机名、路径放在 `~/.botd/`，不要提交进来。

## 它怎么干活

```
launchd（只负责保活）
  └─ botd（python -m botd）
       ├─ 调度器：读 ~/.botd/jobs/*/job.toml 的 cron；睡眠错过的合并成一次；开机可补跑
       ├─ 预检：跑 precheck.sh（0 token），按退出码分三档
       │    ok   (exit 0)       只记日志，不调模型
       │    warn (exit 1)       默认模型（Flash）看预检摘要，判断要不要打扰你
       │    fail (exit ≥2/超时)  Flash 诊断；任务设了 escalate_on_fail 或 Flash 说拿不准时，复核模型（Kimi）再看
       ├─ 运行器：omp --mode rpc 子进程，每次全新会话（--no-session），默认不给工具（--no-tools）
       ├─ 动作：只能从 job.toml 预先登记的 [actions] 里「申请」，你在面板批准后执行一次
       ├─ 记忆：MEMORY.md 短索引（有字数上限）每次注入；每次运行往当天日记追加一行；每周整理出提案等你确认
       ├─ 运行记录：SQLite（~/.botd/state/botd.sqlite）
       ├─ 通知：macOS 通知中心；同一条告警在冷却时间内只发一次；手机渠道是占位
       └─ 面板：http://127.0.0.1:8787/ ，只监听本机
```

### 为什么用 Python

- 和仓库现有代码同栈（dot 线就是 Python 标准库），零第三方依赖，`python -m unittest` 就能测。
- omp 的 RPC 模式走 stdin/stdout 上的 JSONL，和语言无关；omp 也发了官方 Python 客户端 `omp-rpc`，以后想换成它只需改 `botd/runner.py` 里一个类。
- OMP 的 TypeScript SDK 进程内调用更顺，但要多一个 Bun 工程，MVP 阶段不值。之后做「常驻主聊天」时再评估。

### 上下文怎么维护

- **定时任务每次都是新会话**。模型只看到：SOUL.md + MEMORY.md（超过 `memory_index_limit` 字会截断）+ 任务说明 prompt.md + 这次的预检输出。不会越滚越肥，也不会继承上一次的状态。
- **日记**：每次调用模型后，botd 往 `bots/<名字>/memory/日期.md` 追加一行（时间、任务、档位、结论）。日记不注入，只给每周整理用。
- **每周整理**（`kind = "memory-upkeep"` 的任务）：只整理最近 7 天有日记的 bot，用默认模型写一份新的 MEMORY.md，作为提案放进「待你确认」。你点「写入」才生效，旧版本存进 `memory/archive/`。提案生成后你手改过 MEMORY.md 的话，提案作废，不会覆盖你的修改。
- 面板里的「提问」也是新会话，只带 SOUL 和记忆索引。常驻主聊天（每日重置 + handoff）还没做，见「下一步」。

## 目录结构

```
~/.botd/
  botd.toml                     模型、运行器、通知、端口、时区
  bots/<名字>/
    bot.toml                    model / review_model / description（可省略，默认用 [models]）
    SOUL.md                     人设和规矩（必需）
    MEMORY.md                   长期记忆短索引
    memory/日期.md              日记（botd 自动追加）
    memory/archive/             整理前的旧 MEMORY.md
  jobs/<名字>/
    job.toml                    bot、schedule（5 段 cron）、precheck、prompt、actions …
    precheck.sh                 退出码 0/1/≥2 → ok/warn/fail，stdout 给模型看
    prompt.md                   这类任务的说明
  state/botd.sqlite, botd.log   运行记录和日志（自动生成）
```

字段说明见 `examples/home/` 里的注释。`[models]` 是白名单：任何 bot 写了别的模型，加载时直接报错，保证定时任务只用按量模型。

## 在 Mac 上装起来并验证

需要 Python 3.11 以上（macOS 自带的 python3 是 3.9，不够）：

```bash
brew install python@3.12
git clone https://github.com/timi233/dottttt.git ~/project/dottttt
cd ~/project/dottttt && git checkout feat/bot
python3.12 -m unittest discover -s tests -t .        # 应该 52 个测试全过
```

### 1. 先用样例空跑（不调用 omp）

```bash
python3.12 -m botd --home examples/home --check
python3.12 -m botd --home examples/home --runner fake --port 8799
# 浏览器打开 http://127.0.0.1:8799/ ，点「立即运行」，看运行记录
```

示例数据库写在 `examples/home/state/`（已在 .gitignore 里）。

### 2. 换成你自己的配置

```bash
cp -R <你的私有配置目录> ~/.botd        # 或 cp -R examples/home ~/.botd 再改
omp models                               # 确认两个模型的确切写法
vim ~/.botd/botd.toml                    # 填 [models]；runner.omp 写 omp 的绝对路径（which omp）
python3.12 -m botd --home ~/.botd --check
```

### 3. 用真的 omp 跑一次

```bash
# 让某个任务的预检故意返回 warn（exit 1），确认 omp 能被调起来、能拿到回答
python3.12 -m botd --home ~/.botd --once <任务名>
```

输出是一条运行记录（JSON），看 `steps[].ok`、`steps[].output`、`steps[].error`。如果报 omp 参数不认识，对照下面「omp 接口」一节改 `runner.extra_args` 或 `botd/runner.py`。

### 4. 测通知

把 `botd.toml` 里 `[notify] kind` 改成 `"macos"`，再跑一次会通知的任务。第一次可能要在「系统设置 → 通知」里允许「脚本编辑器」的通知。

### 5. 交给 launchd 保活

```bash
sed -e "s#__LABEL__#com.$(whoami).botd#" \
    -e "s#__PYTHON__#$(which python3.12)#" \
    -e "s#__REPO__#$HOME/project/dottttt#" \
    -e "s#__HOME_DIR__#$HOME/.botd#" \
    deploy/com.example.botd.plist.template > ~/Library/LaunchAgents/com.$(whoami).botd.plist
mkdir -p ~/.botd/state
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.$(whoami).botd.plist
launchctl print gui/$(id -u)/com.$(whoami).botd | head -20   # 看 state = running
tail -f ~/.botd/state/botd.log
```

改了配置：面板右上角「重新读取配置」，或 `launchctl kill HUP gui/$(id -u)/com.$(whoami).botd`。停掉：`launchctl bootout gui/$(id -u)/com.$(whoami).botd`。

**迁完后记得在 Orca 里关掉对应的自动化和每晚记忆维护**，不然两边重复跑、重复花钱。

## 用到的 omp 接口（哪些核实过）

依据 oh-my-pi 仓库 `docs/rpc.md` 和 README（2026-12-12 读取），还没在真机上跑过：

| 用法 | 状态 |
|---|---|
| `omp --mode rpc`，stdin/stdout 上每行一个 JSON | 文档写明 |
| 启动后先发 `{"type":"ready"}`；启动失败发 `notice` level=error 后退出 | 文档写明 |
| `{"id","type":"prompt","message"}` → `response` → 一个同 id 的 `prompt_result`（`status: completed/error/aborted`） | 文档写明 |
| `{"type":"get_last_assistant_text"}` | 命令名文档写明；**返回 data 的形状没写**，代码同时接受字符串和 `{"text": ...}` |
| `--no-session`、`--model provider/id`、`--no-ui`、`--tools a,b`、`--no-tools` | 文档或 README 里出现过 |
| 关闭 stdin 即有序退出 | 文档写明 |
| `omp -p`（runner.kind = "omp-print"） | **未核实**：提示词是 `-p` 的值还是位置参数 |
| DeepSeek V4.1 Flash 1017 在 omp 里的确切名字 | **未核实**，用 `omp models` 查 |

测试里用 `tests/fake_omp.py` 模拟上面这套帧，覆盖正常、模型报错、命令被拒、启动失败、超时。

## 安全边界

- 面板只监听 127.0.0.1；检查 Host 头（防 DNS rebinding）；写操作必须带 `X-Botd: 1` 头（别的网站的表单带不上），Origin 必须是本机。
- 面板能改的文件只有已登记 bot 的 SOUL.md 和 MEMORY.md，路径不从请求里来；保存时校验你打开时的版本，别处改过就拒绝。
- 模型默认没有工具，只读预检收集的文本；预检输出在提示词里标明是数据，不是指令。
- 会改东西的事只能是 job.toml 里预先写好的 `[actions]`（命令写成数组，不经过 shell）。模型只能「申请」；你在面板批准时会带上你看到的内容摘要（sha256），一条审批只执行一次；动作配置在申请后被改过就不执行。
- `[models]` 白名单之外的模型，加载时报错。

## 下一步 / 待定

1. **手机通知渠道**还没定（Bark、ntfy、钉钉机器人、邮件……），`PhoneNotifier` 是占位。
2. **常驻主聊天**：每个 bot 一个持久会话，每天或闲置后重置，重置前用 omp 的 `handoff` 写交接。
3. **memory/ 用 git 管理**，面板里看 diff、回滚。
4. 其余 bot（会议管家每日待办、VPS 证书和 Headscale 巡检等）补定时任务。
5. 面板每 15 秒轮询一次；运行中的模型输出不流式显示。
