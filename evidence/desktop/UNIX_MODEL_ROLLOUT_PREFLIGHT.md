# Unix 本机模型：接入前核对

这不是已接入 Unix 桌面的功能，也不是 Windows 安装验收。当前 `unix_launcher.py` 的单终端入口仍固定离线。以下证据以树 `625a294d2243ba4ad1d42a70ee1c06e109c772a0` 为准。

## 可复用与不得直连的部分

- 可复用模型名/数字端口校验、待保存预览、显式二次确认，以及仅从指定本机端口读取 `GET /v1/models` 的模型目录测试。勾选、解析、保存与本机目录 GET 是不同动作。列表包含名称不等于推理可用。已有跨平台模型测试覆盖通用的保存、重开、拒绝、资料无效仍离线、按钮与只读目录探测；不在这里复制这些测试。
- Windows 设置按目录保存，启动器也只打开同目录固定的 `assistant.sqlite`。Unix 显式 `--db` 可给出同目录不同文件名；直接传 `LocalModelPreferences(db.parent)` 会把两个库绑到同一设置。实测两个独立初始化的同目录数据库共享设置，第三个库在另一目录保持无设置；**这不是当前离线 Unix 入口的行为**。现有 Windows 的固定目录布局本身没有这两个名称间的切换。
- 不应把保存值直接传给 Unix 的共享 `serve(model=…)`。服务在可用前构造 Workbench，Workbench 的后台线程会认领旧的已排队任务；没有记录这些任务是在什么模型选择下进入队列。给当前 Worker 通用模型后，即使没有新操作，它也能用该模型处理之前离线提交的文件。
- 在隔离 Debian 上执行**未改动的 Windows 启动器源码**（仅用不触发动作的观察函数代替绘制 GUI；真实服务、数据库、排队流程照常运行）。开启下一次启动的测试设置后，旧离线批次从 `queued` 进入 `running`（在模拟调用中单独用只读 SQLite 连接核对），收到 **一次** 模拟调用后以 `local-model` 完成；观测到合成文件正文到达调用边界。对照组同一排队流程在离线模式下完成且未调用模拟模型。DUT 没有访问真实模型、网络服务、用户数据或设备。此结论是共享后端与 Windows **源码路径**的可复现表现，不是对物理 Windows/NTFS、安装包或真实模型的结论。

## 下一道验收门

1. 保持没有保存流转授权时默认离线。读取和写入设置只绑定本次已启动且锁在本机的确切数据库，不由浏览器/环境变量输入其他空间，不跟随链接寻找设置文件。至少覆盖同目录 A/B、路径别名、同名文件被替换、另一目录、锁被占用；同名文件被替换不能沿用旧配置。不要静默把 Windows 目录配置或别处的旧配置当作 Unix 新配置。
2. 先打通“检查格式 → 用户点一下才查本机模型列表 → 单独明确同意保存 → 退出本次程序再手动打开”的生命周期。Unix 文案应说关主窗口（Windows 的「本机服务」菜单在这里不存在）；关闭时取消/作废探测结果。保存不能做 GET 或推理；重启只加载待用配置，不探测模型、不更改历史会话。固定端口重合和动态分配端口撞上模型地址都需拒绝挂载或明确回到离线。
3. 把本机模型的明确启用与当前操作者的任务授权分开。旧队列缺少任务级模型入场凭据：有文件且离线流程可完成的照常完成；不能离线完成的明确要求重提，不得送旧文件。已有明确同意的操作应保留原授权与处理状态，但不能从现有队列、相同别名/端口或模型目录响应反推授权。首个安全产品切片可仅让新的、主动提交的聊天使用已同意的模型，Workbench 维持离线；扩展到文件时，为本次明确选择模型处理的任务保存对应模型/工作区/操作范围，测试创建至入队、历史/新任务跨重启、撤销或变更配置、收到/丢失回执。读取列表与纯重启必须 0 次推理，新且明确同意的任务最多 1 次真实模型调用，以后的重试不得接到别的模型。

## 离线复跑

这是修复前的对照脚本。当前版本已另测启动时不让旧附件进入模型；不要用此脚本推断修复后的行为。将包含此证据的仓库作为当前目录，从已核对的修复前提交归档出一份临时源码。Linux 下只在一次性的用户/网络命名空间运行（仅启用 `lo`），不需要模型、浏览器或系统配置变更：

```sh
export DOT_PREFLIGHT_SCRIPT="$PWD/evidence/desktop/unix_model_rollout_preflight.py"
legacy=$(mktemp -d)
trap 'rm -rf -- "$legacy"' EXIT
git archive --format=tar 3f8b5d36ccff0d23386d81ccad96c5988965316a | tar -xf - -C "$legacy"
cd "$legacy"
export DOT_PREFLIGHT_PARENT_NETWORK="$(readlink /proc/self/ns/net)"
unshare --user --map-root-user --net python3 -B - <<'PY'
import fcntl, os, runpy, socket, struct
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    spec = struct.pack("16sH14x", b"lo", 0)
    flags = struct.unpack("16sH14x", fcntl.ioctl(sock.fileno(), 0x8913, spec))[1]
    fcntl.ioctl(sock.fileno(), 0x8914, struct.pack("16sH14x", b"lo", flags | 1))
runpy.run_path(os.environ["DOT_PREFLIGHT_SCRIPT"], run_name="__main__")
PY
```

如防护策略禁用命名空间，不要把脚本切到日常配置或模型；这时只运行已有的不联网单元测试。
