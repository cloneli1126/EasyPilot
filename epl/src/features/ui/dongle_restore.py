"""DongleId 恢复输入的纯校验逻辑（不 import openpilot，便于单测）。

DongleId 由设备首次联网注册时由 comma 后端 `v2/pilotauth/` 生成并持久化在
Params（/data/params/d/DongleId）。正常换分支部署不会改它；只有 params 被清空、
注册失败被写成 UnregisteredDevice 等异常情况才需要手工恢复。
"""

from __future__ import annotations

import re

MIN_LEN = 6
MAX_LEN = 64
_RESERVED = {"unknown", "unpaired", "unregistereddevice", "n/a", "none"}
_VALID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def normalize_dongle_id(raw: str) -> str:
  """校验并返回可写入 Params 的 DongleId；非法输入抛 ValueError（中文文案可直接展示）。"""
  value = (raw or "").strip()
  if not value:
    raise ValueError("请输入旧设备生成的 Dongle ID")
  if len(value) < MIN_LEN or len(value) > MAX_LEN:
    raise ValueError(f"Dongle ID 长度应为 {MIN_LEN}-{MAX_LEN} 位")
  if value.lower() in _RESERVED:
    raise ValueError("该值不是有效的 Dongle ID")
  if not _VALID.match(value):
    raise ValueError("Dongle ID 只能包含字母、数字和 ._-，且以字母或数字开头")
  return value


def current_dongle_id(current: str | bytes | None) -> str:
  if isinstance(current, (bytes, bytearray)):
    current = current.decode("utf-8", "ignore")
  return (current or "").strip()


def format_current(current: str | bytes | None) -> str:
  value = current_dongle_id(current)
  return value if value else "未设置"
