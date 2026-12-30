"""EasyPilot 行程统计守护进程（manager 进程名 epl_tripd，always_run）。

开机由 manager 自启（不依赖外部 systemd/rc.local / install_kaiquna.sh）：
  * 20 Hz 读 cereal，统计本机行程；
  * 行程结束原子落盘 lifetime/pending/history，并上传开去哪；
  * 独立线程每 30 s 发设备心跳，失败保留状态并下一轮重试；
  * 每 60 s 扫描 pending_*.json 补传，重启后继续；
  * 每秒写 report.json 给本机「行程」设置页展示。

只上报心跳和行程，不请求在线人数 / 排行榜，不处理远程命令。
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import sys
import threading
import time

try:
  from .epl_trip import (
    AVG_KEYS, COUNT_KEYS, DEFAULT_ANON_KEY, DEFAULT_BASE, HEARTBEAT_INTERVAL_S,
    MAX_DT, MIN_ACCUM_SPEED, MIN_TRIP_END_SPEED, MOVING_SPEED_MS, PERF_INTERVAL_S,
    RETRY_INTERVAL_S, TRIP_TOP_FIELDS, CloudClient, TripCollector, TripStore,
    build_report, cloud_error_text, default_upload_status, heartbeat_ok,
    new_lifetime, now_s, read_json, report_ok,
  )
except ImportError:  # 平铺进 selfdrive/controls/lib 后的导入方式
  from epl_trip import (
    AVG_KEYS, COUNT_KEYS, DEFAULT_ANON_KEY, DEFAULT_BASE, HEARTBEAT_INTERVAL_S,
    MAX_DT, MIN_ACCUM_SPEED, MIN_TRIP_END_SPEED, MOVING_SPEED_MS, PERF_INTERVAL_S,
    RETRY_INTERVAL_S, TRIP_TOP_FIELDS, CloudClient, TripCollector, TripStore,
    build_report, cloud_error_text, default_upload_status, heartbeat_ok,
    new_lifetime, now_s, read_json, report_ok,
  )

LOOP_INTERVAL_S = 0.05
REPORT_INTERVAL_S = 1.0

# 兼容旧名（测试/排查时会引用）
HEARTBEAT_INTERVAL = HEARTBEAT_INTERVAL_S
RETRY_INTERVAL = RETRY_INTERVAL_S
PERF_INTERVAL = PERF_INTERVAL_S
LOOP_INTERVAL = LOOP_INTERVAL_S


def _log(msg: str) -> None:
  try:
    print("epl_tripd: " + str(msg), flush=True)
  except Exception:
    pass


# ---------------------------------------------------------------------------
# 设备身份（绝不降级 unknown，避免多台车串数据）
# ---------------------------------------------------------------------------
def resolve_device_id(device_id_override: str = "") -> str:
  candidates = [
    device_id_override,
    os.environ.get("EPL_TRIP_DEVICE_ID", ""),
    os.environ.get("DONGLE_ID", ""),
  ]
  for c in candidates:
    did = (c or "").strip()
    if did and did != "unknown":
      return did
  try:
    from openpilot.common.params import Params
    p = Params()
    try:
      v = p.get("DongleId")
    except TypeError:
      v = p.get("DongleId", encoding="utf-8")
    if isinstance(v, (bytes, bytearray)):
      v = v.decode("utf-8", "ignore")
    did = str(v or "").strip()
    if did and did != "unknown":
      return did
  except Exception:
    pass
  for path in ("/data/params/d/DongleId", "/data/params/d/DongleId.txt"):
    try:
      with open(path, encoding="utf-8", errors="ignore") as f:
        did = f.read().strip()
      if did and did != "unknown":
        return did
    except Exception:
      continue
  return ""


def get_dongle_id(device_id_override: str = "") -> str:
  did = resolve_device_id(device_id_override)
  if not did:
    raise RuntimeError("DongleId 取不到：拒绝以 unknown 启动")
  return did


# ---------------------------------------------------------------------------
# 性能采样（CPU 使用率 / 内存占用 / CPU 温度）
# ---------------------------------------------------------------------------
class PerfMonitor(threading.Thread):
  def __init__(self, interval: float = PERF_INTERVAL_S, clock=time.time):
    super().__init__(daemon=True, name="epl-trip-perf")
    self.interval = float(interval)
    self._clock = clock
    self.history = []  # [(t, cpu_usage, mem_usage, cpu_temp_c)]
    self.lock = threading.Lock()
    self._prev_cpu = None
    self._stop_event = threading.Event()

  def _cpu_usage(self):
    try:
      with open("/proc/stat", encoding="utf-8") as f:
        parts = [float(x) for x in f.readline().split()[1:]]
      idle, total = parts[3], sum(parts)
      if self._prev_cpu:
        pi, pt = self._prev_cpu
        dt = total - pt
        if dt > 0:
          return round(100.0 * (1.0 - (idle - pi) / dt), 1)
      self._prev_cpu = (idle, total)
      return 0.0
    except Exception:
      return 0.0

  def _mem_usage(self):
    try:
      info = {}
      with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
          k, v = line.split(":", 1)
          info[k] = float(v.strip().split()[0])
      total = info.get("MemTotal", 0)
      avail = info.get("MemAvailable", info.get("MemFree", 0))
      if total > 0:
        return round(100.0 * (total - avail) / total, 1)
    except Exception:
      pass
    return 0.0

  def _cpu_temp(self):
    """按传感器 type 找 CPU 温度；排除 soc/battery，仅接受 20~120°C。"""
    temps = []
    try:
      root = "/sys/class/thermal"
      for name in os.listdir(root):
        if not name.startswith("thermal_zone"):
          continue
        try:
          with open(os.path.join(root, name, "type"), encoding="utf-8") as f:
            typ = f.read().strip().lower()
          if not any(k in typ for k in ("cpu", "tsens", "pm8994", "silver", "gold")):
            continue
          with open(os.path.join(root, name, "temp"), encoding="utf-8") as f:
            val = float(f.read().strip())
          t = val / 1000.0 if abs(val) > 1000 else val
          if 20.0 < t < 120.0:
            temps.append(t)
        except Exception:
          continue
    except Exception:
      pass
    return round(max(temps), 1) if temps else 0.0

  def sample_once(self):
    s = (self._clock(), self._cpu_usage(), self._mem_usage(), self._cpu_temp())
    with self.lock:
      self.history.append(s)
      if len(self.history) > 5000:
        self.history = self.history[-2500:]
    return s

  def run(self):
    while not self._stop_event.is_set():
      try:
        self.sample_once()
      except Exception:
        pass
      if self._stop_event.wait(self.interval):
        break

  def stop(self):
    self._stop_event.set()

  def since(self, t0: float):
    with self.lock:
      return [s for s in self.history if s[0] >= t0]

  def latest(self):
    with self.lock:
      if self.history:
        _, u, m, t = self.history[-1]
        return u, m, t
    return 0.0, 0.0, 0.0


# ---------------------------------------------------------------------------
# cereal 数据源
# ---------------------------------------------------------------------------
class CerealSource:
  REQUIRED = ["carState"]
  OPTIONAL = [
    "controlsState", "modelV2", "radarState", "deviceState",
    "longitudinalPlan", "selfdriveState", "carEvents", "onroadEvents",
  ]

  def __init__(self):
    from cereal.messaging import SubMaster
    try:
      from cereal.services import SERVICE_LIST
      names = set(SERVICE_LIST.keys()) if hasattr(SERVICE_LIST, "keys") else set(SERVICE_LIST)
    except Exception:
      names = None
    svc = list(self.REQUIRED)
    for n in self.OPTIONAL:
      if names is None or n in names:
        svc.append(n)
    self.sm = SubMaster(svc)
    self.services = svc
    self._last_t = time.monotonic()

  @staticmethod
  def _get(sm, service: str, field: str, default=None):
    try:
      if service not in sm.valid or not sm.valid[service]:
        return default
      return getattr(sm[service], field)
    except Exception:
      return default

  def _first(self, pairs, default=None):
    for svc, field in pairs:
      v = self._get(self.sm, svc, field, None)
      if v is not None:
        return v
    return default

  @staticmethod
  def normalize_gear(v) -> str:
    s = str(v or "unknown").lower()
    if "park" in s:
      return "park"
    if "drive" in s:
      return "drive"
    if "reverse" in s:
      return "reverse"
    if "neutral" in s:
      return "neutral"
    return "unknown"

  @staticmethod
  def _event_names(events) -> list:
    out = []
    try:
      for e in events:
        v = getattr(e, "name", e)
        s = str(v or "")
        if "." in s:
          s = s.rsplit(".", 1)[-1]
        if s:
          out.append(s)
    except Exception:
      pass
    return out

  def _lead(self, v_ego: float):
    try:
      if "radarState" in self.services and self.sm.valid["radarState"]:
        one = self.sm["radarState"].leadOne
        if getattr(one, "status", False):
          return {
            "dRel": float(one.dRel),
            "vRel": float(one.vRel),
            "aLeadK": float(getattr(one, "aLeadK", 0.0)),
          }
    except Exception:
      pass
    # 部分车型雷达无 leadOne（或未上电），回退模型 lead（leadsV3 绝对速度）
    try:
      if "modelV2" in self.services and self.sm.valid["modelV2"]:
        leads = getattr(self.sm["modelV2"], "leadsV3", None)
        if leads is not None and len(leads) > 0:
          l0 = leads[0]
          prob = float(getattr(l0, "prob", 0.0))
          xs = getattr(l0, "x", None)
          if prob > 0.5 and xs is not None and len(xs) > 0 and float(xs[0]) > 0.0:
            vs = getattr(l0, "v", None)
            acc = getattr(l0, "a", None)
            v_lead = float(vs[0]) if vs is not None and len(vs) > 0 else v_ego
            a_lead = float(acc[0]) if acc is not None and len(acc) > 0 else 0.0
            return {
              "dRel": float(xs[0]),
              "vRel": v_lead - v_ego,
              "aLeadK": a_lead,
            }
    except Exception:
      pass
    return None

  def read(self) -> dict:
    self.sm.update(0)
    t = time.monotonic()
    dt = min(max(t - self._last_t, 0.0), MAX_DT)
    self._last_t = t

    v = float(self._first([("carState", "vEgo"), ("selfdriveState", "vEgo")], 0.0) or 0.0)
    gear = self.normalize_gear(self._first(
      [("carState", "gearShifter"), ("selfdriveState", "gearShifter")], "unknown"))
    active = bool(self._first(
      [("selfdriveState", "active"), ("controlsState", "active"),
       ("selfdriveState", "enabled")], False))
    started = bool(self._first([("deviceState", "started")], True))

    events = []
    for svc in ("onroadEvents", "carEvents"):
      try:
        if svc in self.services and self.sm.valid[svc]:
          events.extend(self._event_names(self.sm[svc]))
      except Exception:
        pass

    fcw = bool(self._first([("longitudinalPlan", "fcw")], False))
    left_blink = bool(self._get(self.sm, "carState", "leftBlinker", False) or False)
    right_blink = bool(self._get(self.sm, "carState", "rightBlinker", False) or False)
    dev_temp = 0.0
    try:
      temps = self._get(self.sm, "deviceState", "cpuTempC", None)
      if temps and len(temps):
        dev_temp = float(temps[0])
    except Exception:
      pass

    return {
      "t": t, "dt": dt, "gear": gear, "vEgo": v, "op_active": active,
      "started": started, "events": events, "lead": self._lead(v), "fcw": fcw,
      "leftBlinker": left_blink, "rightBlinker": right_blink,
      "device_temp": dev_temp,
    }


# ---------------------------------------------------------------------------
# 上传状态 / 上传线程 / 心跳线程
# ---------------------------------------------------------------------------
class UploadState:
  def __init__(self):
    self._lock = threading.Lock()
    self._state = default_upload_status()

  def set_heartbeat(self, ok: bool, message: str = "", ts: int | None = None):
    with self._lock:
      self._state["last_heartbeat_attempt"] = int(ts if ts is not None else now_s())
      self._state["heartbeat_ok"] = bool(ok)
      if ok:
        self._state["last_heartbeat"] = self._state["last_heartbeat_attempt"]
        self._state["heartbeat_message"] = ""
      else:
        self._state["heartbeat_message"] = message or "心跳失败"

  def set_upload(self, ok: bool, error: str = "", ts: int | None = None):
    with self._lock:
      t = int(ts if ts is not None else now_s())
      self._state["last_upload_ok"] = bool(ok)
      if ok:
        self._state["last_upload_time"] = t
        self._state["last_upload_error"] = ""
      else:
        self._state["last_upload_error"] = error or "上传失败"

  def set_pending(self, count: int):
    with self._lock:
      self._state["pending_count"] = max(0, int(count))

  def set_disabled_reason(self, message: str):
    with self._lock:
      self._state["heartbeat_ok"] = False
      self._state["heartbeat_message"] = message

  def snapshot(self) -> dict:
    with self._lock:
      return dict(self._state)


class HeartbeatWorker(threading.Thread):
  def __init__(self, cloud: CloudClient, device_id: str, state: UploadState,
               gear_fn=None, interval: float = HEARTBEAT_INTERVAL_S,
               stop_event: threading.Event | None = None, log_fn=_log, clock=now_s):
    super().__init__(daemon=True, name="epl-trip-heartbeat")
    self.cloud = cloud
    self.device_id = device_id
    self.state = state
    self.gear_fn = gear_fn or (lambda: "unknown")
    self.interval = float(interval)
    self._stop_event = stop_event or threading.Event()
    self._log = log_fn
    self._clock = clock
    self._last_ok = None
    self._last_msg = ""

  def beat_once(self) -> bool:
    try:
      gear = str(self.gear_fn() or "unknown")
    except Exception:
      gear = "unknown"
    status, resp = self.cloud.heartbeat(self.device_id, gear)
    ok = heartbeat_ok(status, resp)
    if ok:
      self.state.set_heartbeat(True, "", int(self._clock()))
      if self._last_ok is not True:
        self._log("心跳已恢复 gear=%s" % gear)
      self._last_ok = True
      self._last_msg = ""
      return True
    msg = cloud_error_text(status, resp)
    self.state.set_heartbeat(False, msg, int(self._clock()))
    if self._last_ok is not False or msg != self._last_msg:
      self._log("心跳失败：%s（%s）" % (msg, gear))
    self._last_ok = False
    self._last_msg = msg
    return False

  def run(self):
    while not self._stop_event.is_set():
      try:
        self.beat_once()
      except Exception as e:  # noqa: BLE001
        self.state.set_heartbeat(False, "心跳异常：%s" % e, int(self._clock()))
      if self._stop_event.wait(self.interval):
        break


class TripUploader(threading.Thread):
  def __init__(self, cloud: CloudClient, store: TripStore, state: UploadState,
               stop_event: threading.Event | None = None, log_fn=_log, clock=now_s):
    super().__init__(daemon=True, name="epl-trip-uploader")
    self.cloud = cloud
    self.store = store
    self.state = state
    self._stop_event = stop_event or threading.Event()
    self._log = log_fn
    self._clock = clock
    self.q = queue.Queue()
    self._lock = threading.Lock()
    self._queued = set()
    self.sent_ok = 0
    self.sent_fail = 0

  def submit(self, trip_id: str, payload: dict | None = None) -> bool:
    tid = str(trip_id or "")
    if not tid:
      return False
    with self._lock:
      if tid in self._queued:
        return False
      self._queued.add(tid)
    self.q.put((tid, payload))
    return True

  def _report(self, trip_id: str, payload: dict | None):
    path = self.store.pending_path(trip_id)
    if payload is None:
      payload = read_json(path, None)
      if not isinstance(payload, dict) or not payload.get("trip_id"):
        self.store.move_bad(path, "invalid pending")
        self.state.set_upload(False, "待上传文件损坏", int(self._clock()))
        return
    status, resp = self.cloud.report_trip(payload)
    if report_ok(status, resp):
      self.store.delete_pending(trip_id)
      self.sent_ok += 1
      self.state.set_upload(True, "", int(self._clock()))
      self._log("行程上报成功 trip_id=%s" % trip_id)
    else:
      self.sent_fail += 1
      err = cloud_error_text(status, resp)
      self.state.set_upload(False, err, int(self._clock()))
      self._log("行程上报失败 trip_id=%s：%s（保留 pending）" % (trip_id, err))
    try:
      self.state.set_pending(self.store.pending_count())
    except Exception:
      pass

  def retry_pending(self) -> int:
    n = 0
    for payload in self.store.scan_pending():
      if self.submit(payload.get("trip_id", ""), payload):
        n += 1
    if n:
      self._log("补传扫描：入队 %d 条 pending" % n)
    return n

  def run(self):
    while not self._stop_event.is_set() or not self.q.empty():
      try:
        trip_id, payload = self.q.get(timeout=0.2)
      except queue.Empty:
        if self._stop_event.is_set():
          break
        continue
      try:
        self._report(trip_id, payload)
      except Exception as e:  # noqa: BLE001
        self.sent_fail += 1
        self.state.set_upload(False, "上报异常：%s" % e, int(self._clock()))
      finally:
        with self._lock:
          self._queued.discard(trip_id)
        try:
          self.q.task_done()
        except Exception:
          pass


# ---------------------------------------------------------------------------
# 守护主循环
# ---------------------------------------------------------------------------
class TripDaemon:
  def __init__(self, device_id: str, store: TripStore, source, perf,
               cloud: CloudClient, stop_event: threading.Event | None = None,
               heartbeat_interval: float = HEARTBEAT_INTERVAL_S,
               retry_interval: float = RETRY_INTERVAL_S,
               report_interval: float = REPORT_INTERVAL_S,
               loop_interval: float = LOOP_INTERVAL_S,
               log_fn=_log, start_threads: bool = True):
    self.device_id = device_id
    self.store = store
    self.source = source
    self.perf = perf
    self.cloud = cloud
    self.stop_event = stop_event or threading.Event()
    self.heartbeat_interval = float(heartbeat_interval)
    self.retry_interval = float(retry_interval)
    self.report_interval = float(report_interval)
    self.loop_interval = float(loop_interval)
    self._log = log_fn
    self.start_threads = start_threads

    self.store.ensure_dirs()
    self.state = UploadState()
    self.collector = TripCollector(device_id, perf=perf)
    self.collector.set_lifetime(self.store.load_lifetime(device_id))
    self.history = self.store.reconcile_history_from_pending()
    self.state.set_pending(self.store.pending_count())

    self.uploader = TripUploader(cloud, self.store, self.state,
                                 stop_event=self.stop_event, log_fn=log_fn)
    self.heartbeat = HeartbeatWorker(
      cloud, device_id, self.state, gear_fn=lambda: self.collector.gear,
      interval=self.heartbeat_interval, stop_event=self.stop_event, log_fn=log_fn)

    self._next_report = 0.0
    self._next_retry = 0.0
    self._threads_started = False

  def _start(self):
    if self._threads_started:
      return
    self._threads_started = True
    if self.perf is not None:
      try:
        if hasattr(self.perf, "start") and not getattr(self.perf, "is_alive", lambda: False)():
          self.perf.start()
      except Exception:
        pass
    self.uploader.retry_pending()
    self.uploader.start()
    self.heartbeat.start()

  def _handle_trip_end(self, payload: dict):
    try:
      self.store.save_lifetime(self.collector.lifetime)
    except Exception as e:  # noqa: BLE001
      self._log("lifetime 保存失败：%s" % e)
    try:
      self.store.write_pending(payload)
    except Exception as e:  # noqa: BLE001
      self._log("pending 保存失败：%s" % e)
    try:
      self.history = self.store.append_history(payload)
    except Exception as e:  # noqa: BLE001
      self._log("history 保存失败：%s" % e)
    self.state.set_pending(self.store.pending_count())
    self.uploader.submit(payload.get("trip_id", ""), payload)
    self._log("行程结束 trip_id=%s 里程=%s km 时长=%s min" % (
      payload.get("trip_id"), payload.get("total_distance"), payload.get("total_duration")))

  def refresh_report(self, now: int | None = None) -> dict:
    now = int(now if now is not None else now_s())
    active = None
    try:
      if getattr(self.collector, "is_active", False):
        active = self.collector.snapshot(now)
    except Exception:
      active = None
    report = build_report(
      self.device_id, self.history, self.collector.lifetime,
      self.state.snapshot(), active_payload=active, now=now)
    try:
      self.store.write_report(report)
    except Exception as e:  # noqa: BLE001
      self._log("report 写入失败：%s" % e)
    return report

  def step(self, snap: dict | None = None, now_epoch: int | None = None):
    """推进一拍：读 source（或使用传入 snap）、采集、必要时落盘。返回结束的 trip payload。"""
    if snap is None:
      snap = self.source.read()
    ended = self.collector.update(snap)
    if ended is not None:
      self._handle_trip_end(ended)
    return ended

  def run(self, max_ticks: int = 0):
    self._start()
    ticks = 0
    try:
      while not self.stop_event.is_set():
        try:
          self.step()
        except Exception as e:  # noqa: BLE001 - 单帧异常不能杀守护进程
          self._log("主循环异常：%r" % e)
        mono = time.monotonic()
        if mono >= self._next_report:
          try:
            self.refresh_report()
          except Exception as e:  # noqa: BLE001
            self._log("刷新报表失败：%r" % e)
          self._next_report = mono + self.report_interval
        if mono >= self._next_retry:
          try:
            self.uploader.retry_pending()
            self.state.set_pending(self.store.pending_count())
          except Exception as e:  # noqa: BLE001
            self._log("补传扫描失败：%r" % e)
          self._next_retry = mono + self.retry_interval
        ticks += 1
        if max_ticks > 0 and ticks >= max_ticks:
          break
        if self.stop_event.wait(self.loop_interval):
          break
    finally:
      self._shutdown()

  def _shutdown(self):
    self.stop_event.set()
    # 进程退出前强制落盘当前行程（如果已经开动）；下次启动补传
    try:
      payload = self.collector.finalize(now=int(now_s()))
      if payload is not None:
        self._handle_trip_end(payload)
    except Exception as e:  # noqa: BLE001
      self._log("退出收尾失败：%r" % e)
    try:
      self.refresh_report()
    except Exception:
      pass
    for th in (self.heartbeat, self.uploader):
      try:
        if th.is_alive():
          th.join(timeout=0.5)
      except Exception:
        pass
    if self.perf is not None and hasattr(self.perf, "stop"):
      try:
        self.perf.stop()
      except Exception:
        pass


def _write_waiting_report(store: TripStore):
  """DongleId 未就绪时给 UI 一个明确状态，进程不退出等待参数出现。"""
  state = default_upload_status()
  state["heartbeat_ok"] = False
  state["heartbeat_message"] = "DongleId 未就绪"
  report = build_report("", [], new_lifetime(""), state, active_payload=None)
  try:
    store.ensure_dirs()
    store.write_report(report)
  except Exception:
    pass


def make_cloud() -> CloudClient:
  base = os.environ.get("EPL_TRIP_BASE_URL", "").strip() or DEFAULT_BASE
  key = os.environ.get("EPL_TRIP_ANON_KEY", "").strip() or DEFAULT_ANON_KEY
  return CloudClient(base, key)


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description="EasyPilot 行程统计与开去哪上报守护进程（always_run）")
  ap.add_argument("--root", default="", help="数据目录（默认 /data/media/0/easypilot/trip）")
  ap.add_argument("--device-id", default="", help="覆盖 DongleId（排查用）")
  ap.add_argument("--heartbeat-interval", type=float, default=HEARTBEAT_INTERVAL_S)
  ap.add_argument("--retry-interval", type=float, default=RETRY_INTERVAL_S)
  args = ap.parse_args(argv)

  stop_event = threading.Event()

  def _on_signal(_signum, _frame):
    stop_event.set()

  try:
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
  except Exception:
    pass

  store = TripStore(args.root)
  store.ensure_dirs()

  # 等待 DongleId 就绪（绝不降级 unknown）
  device_id = args.device_id or os.environ.get("EPL_TRIP_DEVICE_ID", "")
  _last_wait_log = 0.0
  while not stop_event.is_set():
    device_id = resolve_device_id(args.device_id)
    if device_id:
      break
    _write_waiting_report(store)
    if time.monotonic() - _last_wait_log > 30:
      _log("等待 DongleId 就绪…")
      _last_wait_log = time.monotonic()
    stop_event.wait(2.0)
  if not device_id:
    return 0

  try:
    source = CerealSource()
  except Exception as e:  # noqa: BLE001
    _log("cereal 不可用：%r" % e)
    return 1

  perf = PerfMonitor()
  cloud = make_cloud()
  daemon = TripDaemon(
    device_id, store, source, perf, cloud, stop_event=stop_event,
    heartbeat_interval=args.heartbeat_interval, retry_interval=args.retry_interval)
  _log("启动 device=%s root=%s" % (device_id, store.root))
  daemon.run()
  return 0


if __name__ == "__main__":
  sys.exit(main())
