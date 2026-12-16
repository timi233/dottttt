# Linux 桌面首启与手机权限：隔离演练

这是源码验收，不是普通安装后的手机功能。须有私有 Linux 网络命名空间
（仅回环；保留父命名空间 ID 在 DOT_TEST_PARENT_NETNS）、单独的已认证
X11/Xvfb 验收显示（DISPLAY、XAUTHORITY 与已有 frozen Unix 验收同要求）、
本机 Tcl/Tk、openssl、xwininfo、xprop、lsof、libX11、libXtst。
脚本不搜索或接收真实工作区、私钥、手机、网络地址或模型。不得在公共显示、
现有桌面工作区或一般网络命名空间使用。已有的验收环境可执行：

    python3 -B -m evidence.mobile.run_native_enrolled_launcher_rehearsal --private-synthetic-rehearsal

证据顺序：

1. 原 unix_frozen_entry.py 两次真进程首启，无替换 Tk、启动器或权限方法。
   X11 点击取消，文件不存在；再点击创建并打开，显示真实主窗口，
   只监听自己的 127.0.0.1，模型关闭，创建的工作区无手机表。
   仅用原本机接口建一个空的合成会话，正常退出，保留原文件。
2. 独立演练用原启动器的 _OwnedService 打开同一 SQLite 和会话编号，
   用项目现有 native enrolled pilot 显示同款窗口。先尝试真实共享按钮，
   未配对时窗口不授权。临时隔离证书仅进入本次 TLS 上下文；演练直接执行
   enrolled owner 的邀请码/六位码核对。真实合成手机 mTLS CLAIM/REDEEM
   此时只有 provisional 租约，另一次 CONFIRM 才产生配对。
3. 在真实桌面窗口点击连接状态共享；手机只有当前会话编号和到期时间。
   点击 stock Tk 单条发送许可对话框中的否/是。只核对真实 mTLS readiness：
   否时不开放、是时仅显式单条许可，撤回 SEND 后 BOOT 仍有效，撤回 BOOT
   后两个权限都收回、配对仍有效。停机后单独的手机数据库无关联设备或许可行。
4. 没有请求 SEND、没有手机消息或附件、没有模型服务或调用、没有增添聊天历史；
   只观察准备状态，与真正出回执/手机接续不是一回事。临时工作区、测试源证书
   和 SQLite 全部由同一演练上下文清除，不安装 CA 或改变系统信任。

**尚未接线：** 默认的「手机与设备」仅支持旧 OwnerMobilePairing 类型，
不能给它塞入对象来伪造 enrolled 版本的本机配对。因此本演练直接驱动隔离
enrolled 的本地机主动作，而不是声称默认窗口可配对。BOOT/SEND 真实
桌面控件在原组件上运行，但打开方式仍为可信演练装配。未验证普通安装入口
能启用手机、打包二进制、真实 iPhone、Windows、远程可达或发布上线。
