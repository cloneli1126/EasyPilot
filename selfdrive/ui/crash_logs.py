"""错误日志读取：/var/crash 列表 + 最新文件摘要，给设置页弹窗用。纯逻辑，不依赖 UI。

对应 docs/28 C3-D10「错误日志（查看）」：
  * 采集器已收 /var/crash 与 CarParams，这里补设备端 UI 查看入口
  * 只读目录列表与最新文件开头若干行，不修改/不删除任何文件
  * 目录不存在或没有权限时返回友好文案，不抛异常
"""

from __future__ import annotations

import html
import os

CRASH_DIR = "/var/crash"
MAX_FILES = 5
MAX_EXCERPT_LINES = 12
MAX_EXCERPT_CHARS = 600
MAX_READ_BYTES = 8192


def list_crash_logs(crash_dir: str = CRASH_DIR, limit: int = MAX_FILES) -> list[tuple[str, int, float]]:
  """返回 [(文件名, 字节数, mtime)]，按 mtime 新到旧；最多 limit 条。"""
  try:
    entries = []
    with os.scandir(crash_dir) as it:
      for entry in it:
        try:
          if not entry.is_file():
            continue
          st = entry.stat()
        except OSError:
          continue
        entries.append((entry.name, int(st.st_size), float(st.st_mtime)))
  except OSError:
    return []
  entries.sort(key=lambda item: item[2], reverse=True)
  try:
    n = max(0, int(limit))
  except (TypeError, ValueError):
    n = MAX_FILES
  return entries[:n]


def crash_log_count(crash_dir: str = CRASH_DIR) -> int:
  return len(list_crash_logs(crash_dir, limit=1000))


def _read_excerpt(path: str) -> str:
  try:
    with open(path, "rb") as f:
      raw = f.read(MAX_READ_BYTES)
  except OSError:
    return ""
  text = raw.decode("utf-8", "replace").replace("\x00", "")
  lines = [line.rstrip() for line in text.splitlines() if line.strip()]
  excerpt = "\n".join(lines[:MAX_EXCERPT_LINES])
  return excerpt[:MAX_EXCERPT_CHARS]


def crash_log_summary(crash_dir: str = CRASH_DIR, limit: int = MAX_FILES) -> str:
  """纯文本摘要：文件数量/列表 + 最新文件开头（最多 12 行）。"""
  if not os.path.isdir(crash_dir):
    return f"未找到错误日志目录：{crash_dir}"
  logs = list_crash_logs(crash_dir, limit=limit)
  if not logs:
    return f"无错误日志（{crash_dir}）"
  lines = [f"错误日志 {len(logs)} 个（{crash_dir}）："]
  for name, size, _mtime in logs:
    lines.append(f"- {name} ({size / 1024.0:.1f} KB)")
  latest_path = os.path.join(crash_dir, logs[0][0])
  excerpt = _read_excerpt(latest_path)
  if excerpt:
    lines.append("")
    lines.append(f"最新文件 {logs[0][0]} 摘要：")
    lines.extend(excerpt.splitlines()[:MAX_EXCERPT_LINES])
  return "\n".join(lines)


def crash_log_dialog_html(crash_dir: str = CRASH_DIR, limit: int = MAX_FILES) -> str:
  """给 ConfirmDialog(rich=True) 用的 HTML。"""
  summary = crash_log_summary(crash_dir, limit=limit)
  body = "<br>".join(html.escape(line) for line in summary.splitlines())
  return f"<b>错误日志</b><br><br>{body}"
