#!/system/bin/sh
# EasyPilot Link · 设备端一键部署
#
# 用法（设备上，root）：
#   sh /data/local/tmp/easypilot-link/ep_install.sh            # 检查并启动
#   sh /data/local/tmp/easypilot-link/ep_install.sh --patch-boot  # 顺带把 Qt 触摸指过来
#
# 它会：
#   1. 检查 /dev/uinput、python3、scrcpy-server
#   2. 起 ep_touch.py（虚拟触摸屏 + 27184 端口）
#   3. 起 ep_stream.sh + ep_proxy.py（抓屏 + 27183 端口）
#   4. --patch-boot：往 openpilot 的启动脚本里注入 QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS
set -eu

BASE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

# Windows 上编辑过的脚本会带 CRLF，shell 会因此报 "\r: not found"。先自愈。
CR=$(printf '\r')
if grep -q "$CR" "$0" 2>/dev/null; then
  for f in "$BASE"/*.sh "$BASE"/*.py; do
    [ -f "$f" ] && sed -i "s/$CR//g" "$f" 2>/dev/null || true
  done
  echo "（已把 CRLF 转成 LF）"
fi

PATCH_BOOT=0
[ "${1:-}" = "--patch-boot" ] && PATCH_BOOT=1

PY=$(command -v python3 || true)
[ -n "$PY" ] || { echo "找不到 python3（AGNOS 自带 /usr/bin/python3）" >&2; exit 1; }

[ -e /dev/uinput ] || { echo "没有 /dev/uinput，内核没开 uinput，触摸注入不可用" >&2; exit 1; }
[ -s "$BASE/scrcpy-server" ] || {
  echo "缺 $BASE/scrcpy-server —— 从 scrcpy release 取 scrcpy-server-v3.x 改名放这里" >&2
  echo "（也可以先只跑触摸：$PY $BASE/ep_touch.py）" >&2
}

echo "== 停掉旧进程"
pkill -f 'ep_proxy.py' 2>/dev/null || true
pkill -f 'ep_touch.py' 2>/dev/null || true
sleep 0.5

echo "== 启动虚拟触摸屏"
nohup "$PY" "$BASE/ep_touch.py" </dev/null >/tmp/easypilot_touch.log 2>&1 &
sleep 1.5
TOUCH_EVENT=$(cat /tmp/easypilot-touch-event 2>/dev/null || true)
if [ -z "$TOUCH_EVENT" ]; then
  echo "触摸屏没起来，日志：" >&2
  cat /tmp/easypilot_touch.log >&2
  exit 1
fi
echo "   虚拟触摸屏：$TOUCH_EVENT"
echo "   Qt 需要：QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=$TOUCH_EVENT:rotate=270"

if [ -s "$BASE/scrcpy-server" ]; then
  echo "== 启动抓屏"
  sh "$BASE/ep_stream.sh"
  echo "== 启动视频代理"
  nohup "$PY" "$BASE/ep_proxy.py" </dev/null >/tmp/easypilot_proxy.log 2>&1 &
  sleep 1
  echo "   视频端口 27183 / 触摸端口 27184"
fi

if [ "$PATCH_BOOT" = "1" ]; then
  echo "== 注入 Qt 触摸环境变量到 openpilot 启动脚本"
  FOUND=0
  for CAND in /data/data/com.termux/files/continue.sh /data/openpilot/launch_chffrplus.sh; do
    [ -f "$CAND" ] || continue
    if grep -q 'easypilot-link' "$CAND" 2>/dev/null; then
      echo "   $CAND 已经打过补丁"
      FOUND=1
      continue
    fi
    cp "$CAND" "$CAND.easypilot-backup"
    # 在第二行插入 export，保证在 openpilot 进程拉起来之前生效
    awk -v ev="$TOUCH_EVENT" 'NR==1{print; print "export QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=" ev ":rotate=270 # easypilot-link"; next} {print}' \
      "$CAND.easypilot-backup" > "$CAND.new"
    chmod 700 "$CAND.new"
    mv -f "$CAND.new" "$CAND"
    echo "   已补丁 $CAND（备份在 $CAND.easypilot-backup）"
    FOUND=1
  done
  if [ "$FOUND" = "0" ]; then
    echo "   没找到 openpilot 启动脚本，手动在启动前 export："
    echo "   export QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=$TOUCH_EVENT:rotate=270"
  fi
  echo "   注意：改完要重启 openpilot（tmux kill-session -t comma 后重新拉起）才生效"
fi

echo "== 完成"
echo "   车机 App 填：$(hostname -I 2>/dev/null | awk '{print $1}' || echo '<本机IP>')"
