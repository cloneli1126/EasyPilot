"""controlsd 侧的接线层：把每拍的现场压成一行 JSON，交给后台线程写盘 + 上传。

这里只做三件事，且都不在控制回路上做阻塞 IO：

1. `tick()` 由控制回路的每一拍调用 —— 只比较字典、往有界队列里丢，永不抛异常；
2. 后台守护线程从队列取，写 `epl_log.EplRecorder`，每 60 s 试一次上传；
3. 参数（`EplLogUploadNow`）可以让用户手动触发一次全量上传。

为什么值得记：出问题时能回答的是"那一刻 openpilot 想干什么、panda 放没放行、ACC/MADS 各自什么状态"。
`allowed=0` 而 `lat=1` 就是最典型的一条 —— UI 说在转向，车没动。
"""

import os
import queue
import threading
import time

try:
  from .epl_log import EplRecorder
  from .epl_upload import EplUploader, list_pending, pending_summary
except ImportError:              # 平铺进 selfdrive/controls/lib 之后的导入方式
  from epl_log import EplRecorder
  from epl_upload import EplUploader, list_pending, pending_summary

QUEUE_MAX = 4000
HEARTBEAT_IDLE_S = 5.0           # 状态没变化时也每 5 s 留一条，证明进程活着
UPLOAD_PERIOD_S = 60.0
BLOCKED_REPORT_S = 1.0           # "想横向但 panda 不放行"持续多久才值得记一条
FLUSH_ON_EXIT = True


def default_root() -> str:
  """设备上是 /data/media/0/easypilot；PC 上是 ~/.comma/media/0/easypilot。"""
  try:
    from openpilot.system.hardware import HARDWARE
    root = HARDWARE.log_root().rstrip("/")
    return os.path.join(os.path.dirname(root), "easypilot")
  except Exception:
    return "/data/media/0/easypilot"


class EplTelemetry:
  def __init__(self, params, cp=None, root: str = "", start_thread: bool = True) -> None:
    self.params = params
    self.enabled = _bool_param(params, "EplLogEnabled")
    self.root = root or default_root()
    url = (_str_param(params, "EplLogUploadUrl") or "").strip()
    token = (_str_param(params, "EplLogUploadToken") or "").strip()
    ca = (_str_param(params, "EplLogUploadCa") or "").strip()
    self.device = (_str_param(params, "DongleId") or "unpaired").strip()
    route = (_str_param(params, "CurrentRoute") or "").strip()

    self.recorder = EplRecorder(self.root, route=route)
    self.uploader = None
    if url:
      self.uploader = EplUploader(url, token, self.device, ca=ca)

    self._q: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
    self._stop = threading.Event()
    self._thread = None
    # 不启线程时（工具脚本、单元测试）同步落盘，行为与线上一致、只是没有异步缓冲
    self._inline = not start_thread
    self._last_snap = None
    self._last_hb = 0.0
    self._last_pump = 0.0
    self._blocked_since = None
    self._drops = 0
    self.last_error = ""

    if cp is not None:
      self.boot(cp)

    if start_thread and self.enabled:
      self._thread = threading.Thread(target=self._worker, name="epl_log", daemon=True)
      self._thread.start()

  # ------------------------------------------------------------ 对外接口

  def boot(self, cp, **extra) -> None:
    if not self.enabled:
      return
    self._put("boot", car=cp.carFingerprint, brand=getattr(cp, "brand", ""),
              radar_ok=not getattr(cp, "radarUnavailable", False),
              passive=getattr(cp, "passive", False), **extra)

  def event(self, kind: str, **fields) -> None:
    if self.enabled:
      self._put(kind, **fields)

  def tick(self, snap: dict, now: float = None) -> None:
    """一拍一次。只做比较 + 入队，任何异常都不许逃出去。"""
    if not self.enabled:
      return
    try:
      now = time.monotonic() if now is None else now
      changed = (self._last_snap is None or snap != self._last_snap)
      if changed or (now - self._last_hb) >= HEARTBEAT_IDLE_S:
        self._put("hb", **snap)
        self._last_snap = dict(snap)
        self._last_hb = now

      # 想给横向但 panda 不放行：这是最值得记的失败模式
      blocked = snap.get("lat", 0) == 1 and snap.get("allowed", 1) == 0
      if blocked and self._blocked_since is None:
        self._blocked_since = now
      elif not blocked:
        self._blocked_since = None
      elif now - self._blocked_since >= BLOCKED_REPORT_S:
        self._put("blocked", secs=round(now - self._blocked_since, 1), **snap)
        self._blocked_since = now    # 持续存在时每秒最多记一条
    except Exception as exc:      # noqa: BLE001 - 日志绝不允许影响控制
      self.last_error = repr(exc)

  def request_upload(self) -> None:
    """让后台线程立刻跑一轮上传（UI/工具调用）。"""
    try:
      self.params.put_bool("EplLogUploadNow", True)
    except Exception:
      pass

  def pending(self) -> dict:
    return pending_summary(self.root)

  def stop(self) -> None:
    self._stop.set()
    if self._thread is not None and self._thread.is_alive():
      self._thread.join(timeout=2.0)

  # ------------------------------------------------------------ 内部

  def _put(self, kind: str, **fields) -> None:
    if self._inline:
      try:
        self.recorder.log(kind, **fields)
      except Exception as exc:  # noqa: BLE001
        self.last_error = f"write: {exc!r}"
      return
    try:
      self._q.put_nowait((kind, fields, time.monotonic()))
    except queue.Full:
      self._drops += 1              # 拥塞时丢日志，不阻塞控制

  def _worker(self) -> None:
    while not self._stop.is_set():
      try:
        kind, fields, t = self._q.get(timeout=0.5)
      except queue.Empty:
        kind = ""
      if kind:
        try:
          self.recorder.log(kind, **fields)
        except Exception as exc:  # noqa: BLE001
          self.last_error = f"write: {exc!r}"
      self._maybe_pump()

    if FLUSH_ON_EXIT:
      try:
        while True:
          kind, fields, _ = self._q.get_nowait()
          self.recorder.log(kind, **fields)
      except Exception:
        pass
      try:
        self.recorder.close()
      except Exception:
        pass

  def _maybe_pump(self) -> None:
    if self.uploader is None:
      return
    now = time.monotonic()
    manual = False
    try:
      manual = bool(self.params.get_bool("EplLogUploadNow"))
      if manual:
        self.params.remove("EplLogUploadNow")
    except Exception:
      pass
    if not manual and (now - self._last_pump) < UPLOAD_PERIOD_S:
      return
    self._last_pump = now
    try:
      self.recorder.close()        # 先把当前文件封口，否则它永远排不进去
      limit = 50 if manual else 5
      self.uploader.pump(self.root, limit=limit)
    except Exception as exc:  # noqa: BLE001
      self.last_error = f"upload: {exc!r}"


def _bool_param(params, key: str) -> bool:
  try:
    return bool(params.get_bool(key))
  except Exception:
    return False


def _str_param(params, key: str):
  try:
    return params.get(key)
  except Exception:
    return None


def describe(params) -> str:
  """给工具/日志用的一行摘要（不启动任何线程）。"""
  url = (_str_param(params, "EplLogUploadUrl") or "").strip()
  return (f"enabled={_bool_param(params, 'EplLogEnabled')} "
          f"url={'set' if url else 'unset'} "
          f"pending={pending_summary(default_root())}")