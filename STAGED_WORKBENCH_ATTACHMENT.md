# 三份附件：仅测试宿主可以启用的原件核对视图

不是普通工作台的开放问答开关。安装程序和生产启动流程均不导入这个模块。没有新 HTTP 端点、模型客户端、下载、存盘草稿或手机权限；普通聊天任务仍按原规则不发布未经核实的附件答案。

测试宿主用同一个 Workbench 和第一方聊天创建的任务：原会话发送一次，三份 TXT 共享任务回执。开发者必须独立从**自己编写的合成材料**固定演练题及有序文件名/原字节指纹，不得从待核验数据库或候选回复倒推许可。不要传入个人资料或真实提供方。宿主还必须提供真正的当前本地所有者选择和不复用的选择/配置世代；这里只校验传入的连续性，不认证操作者，不信任来自远端请求的身份。

* 精确字段模式 `Fixture.from_authored_txt(field, originals)`：题目须等于 `question_for(field)`。只有整个队列都支持同一个字面字段值时才返回该值及每份原文、行号、字节范围。不是自然语义裁判。
* 证据模式 `Fixture.for_source_excerpts(question, originals)`：接受预先固定的自然问法，只返回逐字核验的原文摘录和来源位置；不判断其与问题的语义关联，不能把空摘录解释为不存在。掺入确定答案、总结或额外字段，整份扣留。

`StagedWorkbench(wb, enabled=True, fixture=..., selection=..., fake_provider=...)` 只供可信同步测试宿主显式构造。调用 `begin()` 不读正文；仅由本地用户明确同意后调用 `allow_once(ticket)`。一次授权涵盖一次候选处理的源读取和一次答复后的原件复核，均限同一已封存的三件原件。执行 `run(ticket)` 返回本次只读核对结果或 None；不二次派发，不写数据库。在途撤销、换会话/配置、三件原件换序或漂移、旧请求、错误引用均不能返回候选正文。宿主显示之前应仍持有该选择；本轮测试的输出边界是只读调用返回，不是安装版图形用户界面。

试验：在包含授权控制和证据校验两个配套模块的同一源码目录中，运行 `python3 -BS -m unittest -v test_staged_workbench_attachment`。使用隔离环境、仅回环 HTTP、临时数据库和注入的假回调。该组测试不使用模型，不改变既有盲测结果，也不能说明真实模型或普通用户端可用。

**原会话卡片的异步交付（仅限可信的进程内演练宿主）。** 在真正选中这批已完成的原会话附件时，可信演练宿主可从非发行模块 `staged_workbench_attachment` 显式调用 `open_private_attachment_review(window, stage)`；普通原生窗口没有暴露这个入口，运行包也不包含演练适配器。复用原有的一次许可弹窗和结果卡，不增加普通启动菜单或 HTTP 端点。一次点击授予同一票：后台只提交无正文的句柄；UI 线程同时核对选择、原件清单、未撤销的同次许可和验证完成以来的数据库版本，然后立即用原生纯文本卡片显示。回执只消费一次；关闭/切换、数据库写入或过期选择一律丢弃。未获取许可不读取正文；显示结果不增加第三次正文读取。普通独立桌面客户端仍没有把本机聊天服务与此私有宿主相连的受信通道，不能把进程内演练、真实模型能力或普通安装版可用互相替代。

### Ordinary Unix window: offline QA host

The ordinary launcher now accepts an explicitly injected, same-process Linux QA
owner. No command-line flag, preferences switch, HTTP route, or environment
variable turns this feature on. A normal launch without that owner still shows
the original offline attachment result. This is not a real-model release.

The QA supervisor must first open its own network-namespace descriptor and
enter a distinct network namespace with only loopback. The owner then creates
a fresh private workspace and seals the exact field and ordered names/digests
of three synthetic UTF-8 text originals; it will not adopt an existing user
database. The real first-party GUI registers the files. The host accepts only
the current window, service, database, conversation, task, and card generation.
One explicit native consent lets one injected in-process transport process this
batch and lets the host reread the originals once for exact line validation.
Same filenames never collapse physical slots. The host stores source locators,
not a model transcript; a new window needs fresh read-only consent to display
the saved source positions. Ordinary chat and export stay unchanged.

The functional witness in
`evidence/desktop/test_owned_attachment_independent_review.py` uses real Tk,
SQLite and one test-owned loopback HTTP peer. It also withdraws a live request
after the response arrives but before the queued callback is released. The test
supervisor, not application settings or an environment flag, supplies the
pre-isolation descriptor. This proves the scoped data path, not ordinary end
user activation, process reboot recovery, semantic quality, or support on other OSes.
