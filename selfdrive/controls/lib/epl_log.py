"""EasyPilot 功能日志的写入端 —— 纯 Python，不依赖 openpilot / cereal。

为什么单独写一套而不是复用 loggerd 的 rlog：rlog 是 capnp 二进制、要整条工具链才能读，
而这里要记的是"为什么车没动"这种稀疏事件（MADS 状态跃迁、变道请求、panda 是否放行）。
一条 JSON 一行，`grep` 就能看，`jq` 能算，也不需要服务器实现 comma 的上传协议。

文件生命周期：

    <root>/<route>--<utc stamp>--<seq>.jsonl          正在写
    <root>/<route>--<utc stamp>--<seq>.ready.jsonl    已封口，等上传
    （上传成功后由上传端删除）

`ready` 后缀是唯一的交接点：写端只负责封口，上传端只碰封口文件，两边不会抢同一个句柄。
"""

import json
import os
import time

READY_SUFFIX = ".ready.jsonl"
"""已封口、可上传的后缀。写端独占 `*.jsonl`，上传端独占 `*.ready.jsonl`。"""

DEFAULT_ROTATE_BYTES = 2 * 1024 * 1024
DEFAULT_ROTATE_SECONDS = 600.0


def _utc_stamp(t: float) -> str:
  return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))


def _safe(name: str) -> str:
  """Route 名里可能有 `|` 和 `--`，全部压成 `_`，避免出现两个 `--` 分隔歧义。"""
  out = []
  for ch in name:
    out.append(ch if ch.isalnum() or ch in "._-" else "_")
  return "".join(out)


class EplRecorder:
  """按行写 JSON 事件；写满或写久自动封口换新文件。

  `now_fn` 与 `wall_fn` 可注入，方便测试不睡真实时间。
  """

  def __init__(self, root: str, route: str = "", rotate_bytes: int = DEFAULT_ROTATE_BYTES,
               rotate_seconds: float = DEFAULT_ROTATE_SECONDS, now_fn=time.monotonic,
               wall_fn=time.time) -> None:
    self.root = root
    self.route = route or "noroute"
    self.rotate_bytes = rotate_bytes
    self.rotate_seconds = rotate_seconds
    self._now = now_fn
    self._wall = wall_fn
    self._fh = None
    self._path = ""
    self._bytes = 0
    self._opened_wall = 0.0
    self._seq = 0

  # ---------------------------------------------------------------- 路径

  def next_path(self) -> str:
    stamp = _utc_stamp(self._wall())
    base = _safe(self.route)
    while True:
      name = f"{base}--{stamp}--{self._seq:02d}.jsonl"
      path = os.path.join(self.root, name)
      if not os.path.exists(path) and not os.path.exists(path[:-len(".jsonl")] + READY_SUFFIX):
        return path
      self._seq += 1

  @property
  def path(self) -> str:
    return self._path

  # ---------------------------------------------------------------- 写

  def _open(self) -> None:
    os.makedirs(self.root, exist_ok=True)
    self._path = self.next_path()
    self._fh = open(self._path, "a", encoding="utf-8", newline="\n")
    self._bytes = 0
    self._opened_wall = self._wall()

  def log(self, kind: str, **fields) -> None:
    """写一条事件。字段顺序不影响解析，但 `t` / `k` 永远在前两个。"""
    if self._fh is None:
      self._open()
    assert self._fh is not None
    line = json.dumps({"t": round(self._now(), 3), "k": kind, **fields}, ensure_ascii=False,
                      separators=(",", ":"))
    self._fh.write(line + "\n")
    self._fh.flush()
    self._bytes += len(line) + 1
    if self._bytes >= self.rotate_bytes or (self._wall() - self._opened_wall) >= self.rotate_seconds:
      self.rotate()

  def rotate(self) -> str:
    """封口当前文件并换成可上传的名字，返回封口后的路径（没有文件时返回空串）。"""
    if self._fh is None:
      return ""
    self._fh.close()
    self._fh = None
    src, dst = self._path, self._path[:-len(".jsonl")] + READY_SUFFIX
    try:
      os.replace(src, dst)
    except OSError:
      return ""
    self._path = ""
    self._seq += 1
    return dst

  def close(self) -> str:
    return self.rotate()
