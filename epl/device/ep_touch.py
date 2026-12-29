#!/usr/bin/env python3
"""EasyPilot Link · 设备端触摸注入

在设备上造一块 uinput 虚拟触摸屏，把车机 App 发来的触摸事件写进去，
openpilot 的 Qt UI 就会真的被点到。分体版没有物理屏，这条路是唯一入口。

设备屏幕是 1080×1920 竖装、Qt 里 rotate=270。所以：
    面板 X = 1079 - (client_y 缩放)
    面板 Y =        (client_x 缩放)
客户端只发自己的本地坐标和 view 尺寸，旋转全在这里算 —— 换车机分辨率不用改协议。

报文 32 字节大端：
    1B type(2=触摸 0x7F=ping) | 1B action(0=down 1=up 2=move) | 8B ts
    | 4B x | 4B y | 2B w | 2B h | 2B + 4B + 4B 保留

用法：
    python3 ep_touch.py [--port 27184] [--rotate 270]

副作用：创建一个隐藏的 /dev/input/eventN，进程退出时销毁。
"""
import argparse
import fcntl
import hmac
import os
import socket
import struct
import sys
import threading
import time
from pathlib import Path

DEVICE_NAME = "EasyPilot Virtual Touchscreen"
EVENT_PATH_FILE = "/tmp/easypilot-touch-event"

EV_SYN, EV_KEY, EV_ABS, SYN_REPORT = 0, 1, 3, 0
BTN_TOOL_FINGER, BTN_TOUCH = 0x145, 0x14A
INPUT_PROP_DIRECT = 0x01
ABS_X, ABS_Y = 0x00, 0x01
ABS_MT_SLOT, ABS_MT_TOUCH_MAJOR, ABS_MT_TOUCH_MINOR = 0x2F, 0x30, 0x31
ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x35, 0x36, 0x39
INPUT_EVENT = struct.Struct("@llHHi")

PANEL_W = 1079
PANEL_H = 1919

WRITE_LOCK = threading.Lock()


def ioc(direction, kind, number, size):
    return (direction << 30) | (ord(kind) << 8) | number | (size << 16)


UI_DEV_CREATE = ioc(0, "U", 1, 0)
UI_DEV_DESTROY = ioc(0, "U", 2, 0)
UI_SET_EVBIT = ioc(1, "U", 100, 4)
UI_SET_KEYBIT = ioc(1, "U", 101, 4)
UI_SET_ABSBIT = ioc(1, "U", 103, 4)
UI_SET_PROPBIT = ioc(1, "U", 110, 4)


def read_exact(sock, size):
    chunks = []
    while size:
        chunk = sock.recv(size)
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def create_touchscreen():
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    for ev in (EV_SYN, EV_KEY, EV_ABS):
        fcntl.ioctl(fd, UI_SET_EVBIT, ev)
    for key in (BTN_TOUCH, BTN_TOOL_FINGER):
        fcntl.ioctl(fd, UI_SET_KEYBIT, key)
    for axis in (ABS_X, ABS_Y, ABS_MT_SLOT, ABS_MT_TOUCH_MAJOR, ABS_MT_TOUCH_MINOR,
                 ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID):
        fcntl.ioctl(fd, UI_SET_ABSBIT, axis)
    try:
        fcntl.ioctl(fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT)
    except OSError:
        pass

    absmax = [0] * 64
    absmin = [0] * 64
    absfuzz = [0] * 64
    absflat = [0] * 64
    absmax[ABS_X] = absmax[ABS_MT_POSITION_X] = PANEL_W
    absmax[ABS_Y] = absmax[ABS_MT_POSITION_Y] = PANEL_H
    absmax[ABS_MT_TOUCH_MAJOR] = 255
    absmax[ABS_MT_TOUCH_MINOR] = 255
    absmax[ABS_MT_TRACKING_ID] = 65535
    descriptor = struct.pack(
        "80sHHHHi" + "i" * 256,
        DEVICE_NAME.encode(), 0x06, 0x18D1, 0xC202, 1, 0,
        *(absmax + absmin + absfuzz + absflat))
    os.write(fd, descriptor)
    fcntl.ioctl(fd, UI_DEV_CREATE)
    return fd


def publish_event_path():
    for _ in range(50):
        for path in Path("/sys/class/input").glob("event*/device/name"):
            try:
                if path.read_text().strip() == DEVICE_NAME:
                    event = f"/dev/input/{path.parents[1].name}"
                    tmp = EVENT_PATH_FILE + ".new"
                    with open(tmp, "w", encoding="ascii") as f:
                        f.write(event + "\n")
                    os.replace(tmp, EVENT_PATH_FILE)
                    return event
            except OSError:
                pass
        time.sleep(0.1)
    raise RuntimeError("虚拟触摸屏没有出现在 /sys/class/input")


def write_frame(fd, events):
    payload = b"".join(INPUT_EVENT.pack(0, 0, t, c, v) for t, c, v in events)
    with WRITE_LOCK:
        os.write(fd, payload)


def scale(value, source_max, target_max):
    if source_max <= 0:
        return 0
    return max(0, min(target_max, round(value * target_max / source_max)))


def release_touch(fd):
    write_frame(fd, [
        (EV_ABS, ABS_MT_SLOT, 0),
        (EV_ABS, ABS_MT_TRACKING_ID, -1),
        (EV_KEY, BTN_TOUCH, 0),
        (EV_KEY, BTN_TOOL_FINGER, 0),
        (EV_SYN, SYN_REPORT, 0),
    ])


def handle_client(client, fd, token):
    client.settimeout(3)
    supplied = read_exact(client, len(token))
    client.settimeout(None)
    if supplied is None or not hmac.compare_digest(supplied, token):
        print("touch auth failed", flush=True)
        return
    print("touch client authenticated", flush=True)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    tracking_id = 100
    touching = False
    try:
        while True:
            msg = read_exact(client, 32)
            if msg is None:
                break
            msg_type, action, _ts, x, y, w, h, _a, _b, _c = struct.unpack(
                ">BBQIIHHHII", msg)
            if msg_type == 0x7F:
                client.sendall(struct.pack(">Q", time.monotonic_ns() // 1000))
                continue
            if msg_type != 2 or w < 2 or h < 2:
                continue

            panel_x = PANEL_W - scale(y, h - 1, PANEL_W)
            panel_y = scale(x, w - 1, PANEL_H)

            events = [(EV_ABS, ABS_MT_SLOT, 0)]
            if action == 0:
                tracking_id = (tracking_id + 1) & 0xFFFF
                events += [
                    (EV_ABS, ABS_MT_TRACKING_ID, tracking_id),
                    (EV_ABS, ABS_MT_TOUCH_MAJOR, 20),
                    (EV_ABS, ABS_MT_TOUCH_MINOR, 16),
                    (EV_KEY, BTN_TOOL_FINGER, 1),
                    (EV_KEY, BTN_TOUCH, 1),
                ]
                touching = True
            if action in (0, 2):
                events += [
                    (EV_ABS, ABS_MT_POSITION_X, panel_x),
                    (EV_ABS, ABS_MT_POSITION_Y, panel_y),
                    (EV_ABS, ABS_X, panel_x),
                    (EV_ABS, ABS_Y, panel_y),
                ]
            elif action in (1, 3):
                release_touch(fd)
                touching = False
                continue
            events.append((EV_SYN, SYN_REPORT, 0))
            write_frame(fd, events)
    finally:
        if touching:
            release_touch(fd)


def main():
    ap = argparse.ArgumentParser(description="EasyPilot Link 设备端触摸注入")
    ap.add_argument("--port", type=int, default=27184)
    ap.add_argument("--token", default="EASYPILOT-LINK01")
    args = ap.parse_args()

    token = args.token.encode()
    if len(token) != 16:
        print("token must be exactly 16 bytes", file=sys.stderr)
        return 2

    fd = create_touchscreen()
    listener = None
    try:
        event = publish_event_path()
        print(f"virtual touchscreen ready: {event}", flush=True)
        print(f"把 Qt 指过去：QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS={event}:rotate=270",
              flush=True)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("0.0.0.0", args.port))
        listener.listen(2)
        print(f"touch server on :{args.port}", flush=True)
        while True:
            client, _ = listener.accept()
            try:
                handle_client(client, fd, token)
            except (OSError, struct.error):
                pass
            finally:
                client.close()
    except KeyboardInterrupt:
        pass
    finally:
        if listener is not None:
            listener.close()
        try:
            os.unlink(EVENT_PATH_FILE)
        except FileNotFoundError:
            pass
        fcntl.ioctl(fd, UI_DEV_DESTROY)
        os.close(fd)


if __name__ == "__main__":
    sys.exit(main())
