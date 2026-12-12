#!/bin/sh
# 示例预检：只看本机磁盘。真实任务在这里收集 launchctl / systemctl / docker 状态。
# 约定：exit 0 = 正常（不调模型），exit 1 = 可疑（Flash 看一眼），exit 2 = 失败（诊断 + 复核）
usage=$(df -P / | awk 'NR==2 {gsub("%","",$5); print $5}')
echo "根分区占用 ${usage}%"
if [ "$usage" -ge 95 ]; then exit 2; fi
if [ "$usage" -ge 85 ]; then exit 1; fi
exit 0
