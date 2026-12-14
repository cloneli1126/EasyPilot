#!/usr/bin/env python3
"""EasyPilot Link · 设备端视频代理

把 scrcpy-server 的抽象 UNIX socket（\\0scrcpy）转成一条 TCP 长连接，
车机侧 App 连上 27183 端口、先报 16 字节令牌、随后收到 H.264 裸流。

帧格式沿用 scrcpy 原生包：

    12 字节头  u64 pts_and_flags(BE) + u32 size(BE)
    bit63=config(SPS/PPS)  bit62=keyframe  低 62 位=pts(us)

只做三件事：鉴权、转发、按帧龄丢包。码率自适应留给客户端反馈，第一版不做。

用法：
    python3 ep_proxy.py [--port 27183] [--token EASYPILOT-LINK01]

环境：设备上 scrcpy-server 需先由 ep_stream.sh 启动并监听 \\0scrcpy。
"""
import argparse
import hmac
import socket
import struct
import sys
import threading
import time

SCRCPY_SOCKET = b"\0scrcpy"
PKT_CONFIG = 1 << 63
PKT_KEYFRAME = 1 << 62
PTS_MASK = PKT_KEYFRAME - 1
MAX_FRAME_AGE_US = 300_000      # 超过这个年纪的帧直接扔，别让画面越拖越迟
KEYFRAME_WAIT_US = 200_000      # 丢过帧之后，最多等这么久的关键帧


def read_exact(sock, size):
    chunks = []
    while size:
        chunk = sock.recv(size)
        if not chunk:
            return None
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def connect_scrcpy(timeout=5.0):
    deadline = time.monotonic() + timeout
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(SCRCPY_SOCKET)
            return s
        except OSError:
            s.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def bridge(client, token):
    client.settimeout(3)
    supplied = read_exact(client, len(token))
    client.settimeout(None)
    if supplied is None or not hmac.compare_digest(supplied, token):
        print("auth failed", flush=True)
        client.close()
        return

    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 64 * 1024)
    print("client authenticated", flush=True)

    remote = None
    waiting_keyframe_since = 0
    frames = 0
    started = time.monotonic()

    try:
        while True:
            if remote is None:
                remote = connect_scrcpy()
            header = read_exact(remote, 12)
            if header is None:
                remote.close()
                remote = None
                continue
            pts_and_flags, size = struct.unpack(">QI", header)
            if size <= 0 or size > 4 * 1024 * 1024:
                break
            payload = read_exact(remote, size)
            if payload is None:
                break

            is_config = bool(pts_and_flags & PKT_CONFIG)
            is_key = bool(pts_and_flags & PKT_KEYFRAME)
            if not is_config:
                pts = pts_and_flags & PTS_MASK
                now_us = time.monotonic_ns() // 1000
                age_us = now_us - pts
                if age_us > MAX_FRAME_AGE_US:
                    if not waiting_keyframe_since:
                        waiting_keyframe_since = now_us
                    continue
                if waiting_keyframe_since:
                    if is_key:
                        waiting_keyframe_since = 0
                    elif now_us - waiting_keyframe_since < KEYFRAME_WAIT_US:
                        continue
                    else:
                        waiting_keyframe_since = 0
                frames += 1
                if frames % 120 == 0:
                    elapsed = max(0.001, time.monotonic() - started)
                    print(f"{frames / elapsed:.0f} fps  age={age_us / 1000:.0f}ms",
                          flush=True)

            client.sendall(header)
            client.sendall(payload)
    except OSError:
        pass
    finally:
        client.close()
        if remote is not None:
            remote.close()
        print("client disconnected", flush=True)


def main():
    ap = argparse.ArgumentParser(description="EasyPilot Link 设备端视频代理")
    ap.add_argument("--port", type=int, default=27183)
    ap.add_argument("--token", default="EASYPILOT-LINK01",
                    help="必须正好 16 字节，与客户端常量一致")
    args = ap.parse_args()

    token = args.token.encode()
    if len(token) != 16:
        print("token must be exactly 16 bytes", file=sys.stderr)
        return 2

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", args.port))
    listener.listen(2)
    print(f"video proxy on :{args.port} (token {args.token})", flush=True)

    while True:
        client, addr = listener.accept()
        print(f"connect from {addr[0]}", flush=True)
        threading.Thread(target=bridge, args=(client, token), daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
