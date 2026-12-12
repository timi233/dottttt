#!/bin/sh
# 示例：读一个状态文件。真实任务通过 ssh 去远端读，见 README「把预检接到真机器」。
state_file="${DEMO_UPDATE_STATE:-/tmp/botd-demo-update-state}"
if [ ! -f "$state_file" ]; then
  echo "找不到更新状态文件 $state_file"
  exit 1
fi
cat "$state_file"
grep -q '^result=ok' "$state_file" && exit 0
grep -q '^result=reboot-needed' "$state_file" && exit 1
exit 2
