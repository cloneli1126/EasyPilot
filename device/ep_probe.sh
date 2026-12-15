#!/bin/sh
# EasyPilot Link · 设备显示栈与编码能力探测
#
# 目的：在写取帧/编码之前，先把"画面到底在哪一层、能不能硬编"搞清楚。
# 只读，不改任何东西。
#
# 用法（设备上，root）：
#   sh ep_probe.sh            # 人读
#   sh ep_probe.sh --json     # 机器读（一行一个 key=value）
#
# 重点看三行：
#   DISPLAY_STACK=  ui/qt_eglfs | surfaceflinger | wayland | unknown
#   FRAME_SOURCE=   drm_framebuffer | egl_window | wayland_surface | none
#   ENCODERS=       m2m / v4l2 数量，0 就只能软件编

JSON=0
[ "${1:-}" = "--json" ] && JSON=1

emit() {
  if [ "$JSON" = "1" ]; then
    printf '%s=%s\n' "$1" "$2"
  else
    printf '%-18s %s\n' "$1" "$2"
  fi
}

echo "=== EasyPilot Link 设备探测 ($(date '+%F %T')) ==="

# ---------------------------------------------------------------- 硬件 / 系统
MODEL=$(cat /proc/device-tree/model 2>/dev/null | tr -d '\000')
emit MODEL "${MODEL:-unknown}"
emit KERNEL "$(uname -r)"
emit ARCH "$(uname -m)"
emit CPUS "$(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo 2>/dev/null || echo '?')"
emit LOAD "$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)"
TEMP=$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || true)
[ -n "$TEMP" ] && emit TEMP "$((TEMP / 1000))C"

# ---------------------------------------------------------------- 显示栈
emit SF_PID "$(pgrep -f surfaceflinger 2>/dev/null | head -1 || echo none)"
emit WESTON "$(pgrep -f weston 2>/dev/null | head -1 || echo none)"
emit XORG "$(pgrep -f 'Xorg|Xwayland' 2>/dev/null | head -1 || echo none)"

# busybox 的 ps 没有 -eo 格式，用最朴素的输出再筛
UI_LINE=$(ps 2>/dev/null | grep -E '(^| )_?ui( |$)|selfdrive/ui' | grep -v grep | head -1)
emit UI_PROC "${UI_LINE:-none}"

# Qt 平台插件决定取帧点：eglfs 走 DRM，wayland 走合成器，android 走 SurfaceFlinger
if [ -n "$UI_LINE" ]; then
  UI_PID=$(echo "$UI_LINE" | awk '{print $1}')
  if [ -r "/proc/$UI_PID/environ" ]; then
    QT_PLAT=$(tr '\000' '\n' < "/proc/$UI_PID/environ" 2>/dev/null \
              | sed -n 's/^QT_QPA_PLATFORM=//p')
    emit QT_PLATFORM "${QT_PLAT:-<unset: 默认 eglfs>}"
    TOUCH_ENV=$(tr '\000' '\n' < "/proc/$UI_PID/environ" 2>/dev/null \
              | sed -n 's/^QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=//p')
    emit QT_TOUCH "${TOUCH_ENV:-<unset>}"
  fi
  # UI 打开的 DRM/Wayland/EGL 句柄能直接告诉我们画面在哪
  FDS=$(ls -l "/proc/$UI_PID/fd" 2>/dev/null \
        | grep -oE '/dev/dri/[a-zA-Z0-9]+|/dev/fb[0-9]+|/run/user/[0-9]+/wayland-[0-9]+' \
        | sort -u | tr '\n' ' ')
  emit UI_FDS "${FDS:-none}"
fi

if [ -n "$SF_PID" ] && [ "$SF_PID" != "none" ]; then
  emit DISPLAY_STACK "surfaceflinger(Android 层有合成器)"
else
  if echo "$UI_LINE" | grep -q . ; then
    emit DISPLAY_STACK "ui/qt_eglfs(直接 DRM,不经 SurfaceFlinger)"
  else
    emit DISPLAY_STACK "unknown"
  fi
fi

# 取帧源判定
if [ -n "$UI_LINE" ] && echo "$FDS" | grep -q '/dev/dri'; then
  emit FRAME_SOURCE "drm(dri 句柄在 UI 进程里)"
elif [ -n "$UI_LINE" ] && echo "$FDS" | grep -q 'wayland-'; then
  emit FRAME_SOURCE "wayland_surface"
elif [ -n "$SF_PID" ] && [ "$SF_PID" != "none" ]; then
  emit FRAME_SOURCE "surfaceflinger"
else
  emit FRAME_SOURCE "none(需实测)"
fi

# DRM 输出与 framebuffer 能力（kmsgrab 路线是否可用）
emit DRM_CARDS "$(ls /dev/dri 2>/dev/null | tr '\n' ' ')"
for CONN in /sys/class/drm/card*-*; do
  [ -e "$CONN/status" ] || continue
  ST=$(cat "$CONN/status" 2>/dev/null)
  [ "$ST" = "connected" ] || continue
  MODE=$(head -1 "$CONN/modes" 2>/dev/null)
  emit DRM_MODE "$(basename "$CONN") $MODE"
done
emit FB_SYS "$(ls /sys/class/graphics 2>/dev/null | tr '\n' ' ')"

# ---------------------------------------------------------------- 编码器
VIDS=""
ENC=0
for V in /sys/class/video4linux/video*; do
  [ -e "$V/name" ] || continue
  N=$(cat "$V/name" 2>/dev/null)
  VIDS="$VIDS $(basename "$V"):$N"
  case "$N" in
    *enc*|*venus*|*v4l2*encoder*) ENC=$((ENC + 1)) ;;
  esac
done
emit VIDEO_NODES "${VIDS:- none}"
emit ENCODERS "$ENC"
if command -v v4l2-ctl >/dev/null 2>&1; then
  emit V4L2_CTL "yes"
else
  emit V4L2_CTL "no(只能靠 /dev/video* 名字判断)"
fi

# ---------------------------------------------------------------- 网络
WIFI_IF=$(ls /sys/class/net 2>/dev/null | grep -E '^wl' | head -1)
if [ -n "$WIFI_IF" ]; then
  IP=$(ip -4 addr show "$WIFI_IF" 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p')
  emit WIFI_IF "$WIFI_IF"
  emit WIFI_IP "${IP:-none}"
  if command -v iw >/dev/null 2>&1; then
    emit WIFI_LINK "$(iw dev "$WIFI_IF" link 2>/dev/null | tr '\n' ';' | head -c 200)"
  fi
fi
ETH_IF=$(ls /sys/class/net 2>/dev/null | grep -E '^eth' | head -1)
[ -n "$ETH_IF" ] && emit ETH_IP "$(ip -4 addr show "$ETH_IF" 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p')"

# ---------------------------------------------------------------- 运行时
emit PYTHON "$(command -v python3 || echo none)"
emit PY_VER "$(python3 -c 'import sys;print("%d.%d.%d"%sys.version_info[:3])' 2>/dev/null || echo none)"
emit UINPUT "$([ -e /dev/uinput ] && echo yes || echo no)"
emit SCRCPY_SERVER "$(ls /data/local/tmp/easypilot-link/scrcpy-server 2>/dev/null || echo none)"
emit TMUX "$(tmux ls 2>/dev/null | tr '\n' ';' || echo none)"

echo "=== 探测结束 ==="
if [ "$JSON" = "0" ]; then
  cat <<'HINT'

怎么看结果：
  DISPLAY_STACK=ui/qt_eglfs   → 画面不在 Android 层，scrcpy 抓不到，要在 UI 进程内或 DRM 取帧
  DISPLAY_STACK=surfaceflinger → scrcpy 可用，但延迟仍有 TCP/VLC 的成本
  FRAME_SOURCE=drm             → 可以走 kmsgrab 式零拷贝取帧，延迟最低
  ENCODERS=0                   → 没有 v4l2 编码节点，只能软件编（延迟会上去）

把这段输出发回来，我据此定取帧点和编码器。
HINT
fi
