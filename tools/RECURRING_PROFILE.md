# 本机周期提醒 · 独立开发资料夹（v1）

这是可运行的 POSIX 开发入口，不是聊天中的重复日期预览。它只在本机登记提醒，不执行其他任务，也不会发送系统推送、手机消息或网络请求。普通桌面、Web 和手机服务不会导入这个模块、读取此库或自动启动扫描。**不支持在原工作区里启用。**

从源码根目录运行（Python 3.11+，原生窗口需 Tk，时区来自已安装的 IANA 数据）：

```sh
python3 tools/recurring_profile.py ./cycle-dev init
python3 tools/recurring_profile.py ./cycle-dev window
```

新建独立目录时请放在自己控制的父目录，不用正式资料目录，也不要从他人接收资料库。已有同名目录、其他数据库、符号链接资料夹（包括父路径）、上级目录跳转、权限不私有或版本不匹配时，程序拒绝打开或覆盖。使用真实目录路径（如 macOS 的 /private/tmp 而非链接 /tmp）。开库前核查现存 SQLite journal/WAL/SHM 是否为本用户独占普通单链接文件；v1 只接受回滚日志模式，不使用 WAL/SHM。
开发资料未加密；以上是开发版路径/元数据预检，不证明抵御同用户、特权进程、恶意库、ACL 或目录竞态，不是 Windows 权限保管验收。普通助理备份不包含此目录，也不要使用其他工具并发编辑此库。

在窗口中输入提醒内容、每天或每周几、**明确的时区**（例如 `Asia/Shanghai`）、当地时间（如 `09:30`），点「保存并启用规则」。**还须点「启动本窗口扫描」**才开始登记。到期结果在「已登记通知」，选中规则后可停用或恢复。关窗口或关电脑不会继续运行；也不会替你安装开机服务。

也可以显式运行前台扫描进程（与窗口共用同一独立库，并发扫描不会重复登记）：

```sh
python3 tools/recurring_profile.py ./cycle-dev add '整理本周计划' --time 09:30 --zone Asia/Shanghai --weekday Mon
python3 tools/recurring_profile.py ./cycle-dev run
# 另一终端：
python3 tools/recurring_profile.py ./cycle-dev notices
python3 tools/recurring_profile.py ./cycle-dev rules
```

省略 `--weekday` 表示每天。新建规则会打印 ID，可用 `stop ID` / `resume ID` 操作单条规则。前台进程用 Ctrl+C 停止；`run --once` 只扫描一次即退出。两者均不会注册系统服务。

如果异常退出后存在自己的合法 SQLite 热回滚日志，普通规则/通知列表不做写入式恢复，可能提示无法读库。这时可明确运行不登记新提醒的检查与恢复命令（或明确启动扫描，让 SQLite 在扫描前恢复）：

```sh
python3 tools/recurring_profile.py ./cycle-dev recover
```

不会自动修复权限、删除未知日志或切换数据库模式；快照原件始终只读。

**何时补发：**每个运行中的扫描端约每 5 秒检查一次。中断若干天后，每条启用规则仅补登记最近一个已到期的有效时段，不堆积历史任务。登记同时保留实际登记时刻与原定时刻。不会补发规则创建之前或停用期间的时段。夏令时跳过的本地时间不补发；时钟回拨出现重复时间时取第一次，不发两次。没有已安装的指定时区数据时不猜测，也不自动下载。变更规则可先停用，再新建。

**独立快照与恢复：**

```sh
python3 tools/recurring_profile.py ./cycle-dev snapshot ./cycle-snapshot
python3 tools/recurring_profile.py ./cycle-snapshot restore ./cycle-restored
```

两个目标目录都必须是新目录。快照使用 SQLite 一致性备份，不能作为活动资料夹打开。恢复保留已登记通知和去重日期，**所有规则默认停用**；核对后手动恢复所需规则，防止原资料夹和还原副本同时提醒。两份独立活动资料夹之间不做跨库去重。

**未覆盖：**正式聊天通知、正式普通工作区升级/备份、系统通知、开机驻留、Windows 权限保管、安装包以及真机跨端投递。本入口不能作为以上门槛通过的依据。
