# 聊天内 Word 原件续传：浏览器验收入口

在仓库根目录，使用已有 Playwright 和已安装 Chromium/Chrome/Edge 的临时隔离环境。仅放通环回，不使用个人浏览器资料；不要下载浏览器、运行模型或触发 CI。将 `CHROME` 指向已知可信的**原生可执行文件**，而不是 `/usr/bin/chromium` 一类可能没有真实二进制的启动脚本。例如：

```sh
CHROME=/绝对路径/chromium python -B -m evidence.browser.run_inline_word_browser
```

```powershell
$env:CHROME = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
python -B -m evidence.browser.run_inline_word_browser
```

入口只加载 `InlineAttachmentComposer.test_word_and_text_stay_in_chat_and_resume_the_original_last_word`。成功必须看到该用例 `ok`、`Ran 1 test`、没有跳过，并以 0 退出。未设置 `CHROME`、路径不存在、不是所需可执行文件或指向包装脚本时，在导入 Playwright 之前以 2 退出。缺 Playwright、用例缺失、跳过或预期失败、浏览器启动失败或断言失败均不算通过。文件预检只拒绝明显错误，不验证浏览器发布者或兼容性。

本用例使用合成的同名 Word、文本、同名 Word 三份文件：验证拒绝不支持的格式、留在聊天中比较、断开最后一份上传、刷新后拒绝同名但不同内容的文件、仅补正确原件，以及逐项核对三份原文件摘要与单一任务。它不验证安装包、Windows 普通用户环境或真手机。在 `c4585ca` 的 Windows 安装作业 `156690126244` 日志中只看到了对应的工作台 Word 通过证据，没有本用例的执行记录。现有工作流的 Word 工作台用例和 `test_web_chat_docx.py` 也都不能代替这个聊天页面的浏览器验收。
