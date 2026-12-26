# Linux 桌面：取回备份中的一段聊天

此工具只读检查你指定的单文件冷备份，不会寻找备份或自动启动助手。备份需为当前用户的私有目录，里面只有一个当前用户拥有的私有普通文件 `assistant.sqlite`。不要从正在使用的工作区操作，也不要删除锁或日志来凑成单文件。工具能验证格式和选择的一致性，不能证明备份由谁制作。读取原件前先核对普通文件的所有者、权限、大小和同一 inode，再使用 Linux 的 O_PATH 与 /proc/self/fd 读取该 inode；缺少任一能力或文件被换位时停止，不退回直接按路径打开，也不新建目标。

若已安装含此功能的 Linux 桌面包，请使用[安装包的固定命令](../INSTALL_LINUX_PACKAGES.md#备份和卸载)。如果已经用用户目录安装器安装，请优先使用[安装后的固定入口](INSTALL_SOURCE.md#linux从已安装的入口取回一段聊天)。也可以直接在核对过的源码目录运行，按实际绝对路径替换示例：

```sh
python3 linux_recover_chat.py --backup "/home/me/private-backups/snapshot/assistant.sqlite" --new-workspace "/home/me/private-workspaces/recovered-weekend"
```

目标父目录必须已存在、归自己所有且私有，目标必须不存在。目标名称使用 `recovered-` 后接 1 至 40 个小写字母、数字或连字符，首字符不能是连字符。确认查看备份后，先显示最近录入的 16 段会话。可点「更早一页」或「较新一页」查找旧聊天；每页重新核对同一份备份和目标，不会沿用上一页的选择。选中后核对原始 ID、消息数和完整标题，再明确确认写入新目标。默认不选择，翻页或取消都不写入。成功后如需继续聊天，可从源码运行：

```sh
python3 unix_launcher.py --db "/home/me/private-workspaces/recovered-weekend/assistant.sqlite"
```

新库只保留所选会话的原 ID、标题、消息序号、时间和正文，不恢复附件、任务、批准、记忆、提醒、模型配置、配对或凭据。先用应用内置模式和挑选的行重建内存数据库，再写入私有暂存目录，用 Linux 的不覆盖重命名发布，并再次核验。文件系统或运行库不支持时拒绝，不降级为可覆盖目录的重命名。失败时保留原件和可能的暂存或目标，不要直接启动未确认的副本。要求 Python 3.11+、可用的 Tk 图形桌面和本地 Linux 文件系统。这不是完整工作区恢复，也不是 macOS/Windows 或发行安装包的默认入口。
