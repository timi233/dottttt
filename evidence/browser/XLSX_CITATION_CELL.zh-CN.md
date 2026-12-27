# 从已完成的 Excel 任务核对一个原值

在本机助理的原会话打开「原件与导出（新标签页）」。如果这项任务是**一份 .xlsx 的精确筛选**，且结果实际引用了单元格，就可以在「结果中的单元格」选一个地址，按「核对原单元格」。面板只显示该地址的常量原值，不打开 Excel、不下载原件、不显示整表、不计算公式，也不模拟单元格格式。

筛选时由程序留存任务 ID、原件位置、SHA-256、工作表名和结果实际引用的地址。点按钮才按同一任务重新读取有界的本机原件、验证 SHA-256、重新执行原筛选，并核对完整引用地址列表。按钮不从展示文字或导出的报告猜引用；未命中、整批拒答、只保留文字的旧结果和引用不符的单元格均没有这项核对。旧结果仍可以用原来的「下载原始表格」。手机附件入口、外部渠道、原表下载和 Word/TXT 原件查看不变。

使用已有 Python Playwright 和 Chromium（不下载），合成文件加本机环回。下例从已有会话的任务入口在两个实际服务进程内核对同一原值、拒绝不吻合的返回坐标，确认按核对不会下载表格；验证原始下载字节一致。

```sh
python3 -m unittest -v test_xlsx_query test_xlsx_sources test_xlsx_intake
CHROME=/path/to/existing/chromium python3 -m unittest -v evidence.browser.test_xlsx_citation_cell_browser
```
