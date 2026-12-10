# 飞书 SDK 正向离线验收

这是独立 CI 检查，不是飞书接入或部署。它用[飞书官方 Python SDK](https://github.com/larksuite/oapi-sdk-python) 的 [PyPI 1.9.0 发布版](https://pypi.org/project/lark-oapi/1.9.0/) 解析合成的 v2 事件，核对指定身份及私聊范围，验证重复投递、三份合成附件并入一条本机任务、SQLite 重启后的原始合成字节及任务去重。HTTPX 的资源请求只在进程内模拟，现有 SDK 契约用例也必须真的执行，不得跳过。SDK 的真正认证、长连接启动、网络文件下载、账号注册和发信均没有执行。

## 固定环境和分阶段网络边界

- GitHub 标准托管 `ubuntu-24.04`、Linux x86_64、CPython **3.12.16**。仅本测试安装 飞书验证所需发布包：`lark-oapi==1.9.0`、`httpx==0.29.0` 和 `requirements-feishu-ci.txt` 中列出的 12 个精确版本。所有 14 个公开 wheels 都有 SHA-256；这个锁文件**不是**面向其他架构、Python 版本或实际业务进程的安装要求。
- 准备步骤允许访问标准 GitHub Actions 工具和公共 PyPI，下载安装仅用哈希锁定的 wheel，没有任意代码安装或用户账号操作。测试步骤清空环境，仅保留指定临时 HOME、TMPDIR、解释器库路径和隔离校验标记；没有环境注入的飞书凭据。现有测试中的字符串全是固定合成样本。
- 测试步骤启动在**新的 Linux 网络命名空间**，只有无路由的 loopback；进程身份仍是普通 runner 用户，权限和 capabilities 不向进程传递。GitHub [标准 Linux runner](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#administrative-privileges) 的免密码 `sudo` 仅用于 `unshare --net`，再用 `setpriv` 立即降权、禁新权限。需要系统自带的 `unshare`、`setpriv`、`libseccomp.so.2`（通常由 Ubuntu 的 `libseccomp2` 提供），**不自动安装**；缺依赖、无权限、命名空间未生效均使作业失败，不回退到联网执行。
- 在导入 SDK 和目标测试前，CI 核对命名空间、路由、实际 UID/capabilities、无继承套接字；再按内核系统调用策略禁 socket 创建、connect、bind、listen 和 accept，仅为 asyncio 留匿名 Unix socketpair，不允许访问系统代理套接字。Python audit hook 额外阻断/记录 DNS 或连接尝试，SDK 即使吞掉异常，作业仍失败。真实 SDK 启动和 bootstrap 另外设为不许调用。锁定的 urllib3 可能在导入时查询一次 IPv6 能力；这一处已知探针仍由内核拒绝 socket 创建，不能进入 bind、连接或 DNS。
- 锁文件的平台、准确版本或轮子改变时，重新审阅并用发布者的公开 PyPI wheel 核对全部哈希，按下面命令再做正向验收。这个测试使用锁定 SDK 的内部事件派发方法，升级 SDK 后若契约变动，应改测试/集成，不能改成跳过。

## 从仓库根目录重现（只用合成数据）

假设当前 `python` 是 CPython 3.12.16，且系统提供上述 Linux 隔离功能。允许非特权 user/net namespace 的隔离开发机可用以下命令；不允许时请只用托管 CI 的降权配置，不在有网络的普通进程里运行验收。

```bash
set -euo pipefail
w="$(mktemp -d)"
python -m venv "$w/venv"
p="$w/venv/bin/python"
"$p" -I -m pip --isolated --disable-pip-version-check download \
  --index-url https://pypi.org/simple --only-binary=:all: --require-hashes \
  -r requirements-feishu-ci.txt --dest "$w/wheels"
"$p" -I -m pip --isolated --disable-pip-version-check install \
  --no-index --find-links "$w/wheels" --only-binary=:all: --require-hashes \
  -r requirements-feishu-ci.txt
"$p" -I -m pip --isolated --disable-pip-version-check check
mkdir -m 700 "$w/home"
outside="$(readlink /proc/self/ns/net)"
python_lib="$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR") or "")')"
unshare --user --map-current-user --net --fork -- \
  setpriv --no-new-privs -- \
  env -i PATH=/usr/bin:/bin HOME="$w/home" TMPDIR="$w/home" \
    LD_LIBRARY_PATH="$python_lib" SEALED_FEISHU_OUTSIDE_NET_NS="$outside" \
  "$p" -I -B tools/feishu_sdk_offline.py
```

预期最后一行含 `real SDK, zero skips, zero network attempts`。不能以本检查代替真实租户批准、可用权限、飞书重投/延迟或真实长连接试点。
