#!/system/bin/sh
# EasyPilot Link · 启动设备端投屏（scrcpy-server 侧）
#
# 用法：ep_stream.sh [fps] [bitrate] [max_size]
#   默认 20 1000000 960 —— 分体版屏幕不大，960 宽已经够看，码率低才好走 Wi-Fi
#
# 前置：同目录下有 scrcpy-server（scrcpy v3.x 的 server 二进制，任意来源均可）
set -eu

BASE=${BASE:-/data/local/tmp/easypilot-link}
FPS=${1:-20}
BITRATE=${2:-1000000}
MAXSIZE=${3:-960}

SERVER="$BASE/scrcpy-server"
[ -s "$SERVER" ] || { echo "缺 scrcpy-server: $SERVER" >&2; exit 1; }

case "$FPS" in 10|15|20|24|30) ;; *) FPS=20 ;; esac
case "$MAXSIZE" in 720|960|1280|1920) ;; *) MAXSIZE=960 ;; esac

pkill -f 'com.genymobile.scrcpy.Server' 2>/dev/null || true
sleep 0.2

# tunnel_forward=true 让 server 监听抽象 socket \0scrcpy，ep_proxy.py 去接
# control=false：触摸不走 scrcpy 的控制通道，我们自己的 uinput 更直接
nohup env -i \
  ANDROID_ROOT=/system ANDROID_DATA=/data \
  PATH=/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin \
  LD_PRELOAD=libsigchain.so \
  CLASSPATH="$SERVER" \
  /system/bin/app_process / com.genymobile.scrcpy.Server 3.2 \
  tunnel_forward=true audio=false control=false \
  stay_awake=true power_on=true \
  video_codec=h264 video_bit_rate="$BITRATE" max_size="$MAXSIZE" max_fps="$FPS" \
  video_codec_options=i-frame-interval=1 \
  send_device_meta=false send_dummy_byte=false send_codec_meta=false \
  send_frame_meta=true cleanup=false \
  </dev/null >/tmp/easypilot_stream.log 2>&1 &

sleep 1
if grep -qi "error\|exception" /tmp/easypilot_stream.log 2>/dev/null; then
  echo "scrcpy-server 起不来，日志：" >&2
  cat /tmp/easypilot_stream.log >&2
  exit 1
fi
echo "scrcpy-server: ${FPS}fps ${BITRATE}bps max=${MAXSIZE}"
