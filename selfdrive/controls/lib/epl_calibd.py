"""EasyPilot 原地标定守护进程（manager 进程名 epl_calibd，always_run）。

状态机与步骤表在 epl_calib.py（纯逻辑）；这里只做 I/O：

  * 读 `EplCalibRequest`（序号）+ `EplCalibCmd`（start / stop）
  * 订阅 carState，把每帧转成采样喂给 CalibSession
  * 采样落盘 `<easypilot>/calib/<session>/samples.jsonl`（约 20 Hz 抽稀，按键帧必记）
  * 结束写 `summary.json` / `meta.json`；实时写 `<easypilot>/calib/live.json` 给手机
    提示页（27190 的 /calib/ 页每 400 ms 轮询 /calib/state）
  * 状态写 Params（EplCalibState/Step/Total/Prompt/Hint/Error/Summary）给设置页显示

数据导出复用数据采集器的只读 HTTP 服务（27190）：采集器会把 `calib/` 会话目录镜像进
导出目录（见 epl_collector.Collector._sync_calib），所以标定导出前需要打开「数据采集器」。

命令行（排查/测试）：
  python3 -m openpilot.selfdrive.controls.lib.epl_calibd --once
  python3 -m openpilot.selfdrive.controls.lib.epl_calibd --replay samples.jsonl
  python3 -m openpilot.selfdrive.controls.lib.epl_calibd --once --root D:/tmp/epl
"""

import argparse
import json
import os
import sys
import time

try:
  from .epl_calib import STEPS, CalibSession, analyze_samples, human_summary, sample_from_car_state
except ImportError:                      # 平铺进 selfdrive/controls/lib 之后的导入方式
  from epl_calib import STEPS, CalibSession, analyze_samples, human_summary, sample_from_car_state

CALIB_SUBDIR = "calib"
LIVE_NAME = "live.json"
SAMPLES_NAME = "samples.jsonl"
SUMMARY_NAME = "summary.json"
META_NAME = "meta.json"

TICK_INTERVAL_S = 0.2        # 守护轮询间隔
CMD_POLL_PERIOD_S = 0.5      # 读 EplCalibRequest/EplCalibCmd 的周期
SAMPLE_WRITE_PERIOD_S = 0.05  # 采样落盘抽稀到约 20 Hz


# --------------------------------------------------------------------------- 参数读写

def read_str(params, key: str) -> str:
  try:
    v = params.get(key)
  except Exception:
    return ""
  if v is None:
    return ""
  if isinstance(v, (bytes, bytearray)):
    return v.decode("utf-8", "replace").strip()
  return str(v).strip()


def read_int(params, key: str, default: int = 0) -> int:
  try:
    return int(read_str(params, key) or default)
  except ValueError:
    return default


# --------------------------------------------------------------------------- 路径

def _load_hardware():
  try:
    from openpilot.common.hardware import HARDWARE     # openpilot 1.0
    return HARDWARE
  except Exception:
    pass
  try:
    from openpilot.system.hardware import HARDWARE     # openpilot 0.10.x
    return HARDWARE
  except Exception:
    return None


def default_paths() -> dict:
  """easypilot 根目录；可用环境变量 EPL_EPL_ROOT / EPL_REALDATA 覆盖（测试用）。"""
  realdata = os.environ.get("EPL_REALDATA", "").strip()
  if not realdata:
    hard = _load_hardware()
    try:
      realdata = hard.log_root().rstrip("/") if hard is not None else ""
    except Exception:
      realdata = ""
  realdata = realdata or "/data/media/0/realdata"
  easypilot = os.environ.get("EPL_EPL_ROOT", "").strip() \
    or os.path.join(os.path.dirname(realdata), "easypilot")
  return {"realdata": realdata, "epl_root": easypilot,
          "calib_root": os.path.join(easypilot, CALIB_SUBDIR)}


def _wall() -> float:
  return time.time()


def _write_json(path: str, obj: dict) -> None:
  """原子写 JSON（先 .part 再 replace）。"""
  try:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
      json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
  except OSError:
    pass


def _load_messaging():
  try:
    from openpilot.cereal import messaging     # openpilot 1.0
    return messaging
  except Exception:
    pass
  try:
    from cereal import messaging               # openpilot 0.10.x
    return messaging
  except Exception:
    return None


# --------------------------------------------------------------------------- 守护

class CalibDaemon:
  """一次 tick：处理开始/停止命令 → 取一帧采样 → 推进状态机 → 落盘 / 发布参数。"""

  def __init__(self, params, paths: dict = None, sample_source=None, log=None) -> None:
    self.params = params
    self.paths = paths or default_paths()
    self.calib_root = self.paths.get("calib_root") or os.path.join(self.paths["epl_root"], CALIB_SUBDIR)
    self._sample_source = sample_source      # callable(now) -> sample dict | None（测试注入）
    self._log = log or (lambda _msg: None)
    self._messaging = None
    self._sm = None
    self._session = None
    self._session_id = ""
    self._session_dir = ""
    self._samples = []
    self._samples_fp = None
    self._last_write_t = None
    self._last_req = read_int(params, "EplCalibRequest", 0)
    self._published = {}
    self._next_cmd_poll = 0.0

  # ------------------------------------------------------------ 一个 tick

  def tick(self, now: float = None) -> None:
    now = time.monotonic() if now is None else now
    if now >= self._next_cmd_poll:
      self._next_cmd_poll = now + CMD_POLL_PERIOD_S
      self._poll_cmd()

    if self._session is None:
      self._publish_idle()
      return
    if self._session.state != "running":
      return

    sample = self._next_sample(now)
    if sample is None:
      return

    prev_index = self._session.index
    prev_state = self._session.state
    self._session.update(sample)
    self._append_sample(sample)

    if self._session.state != prev_state:
      self._finalize()
    elif self._session.index != prev_index:
      self._publish_session()
      self._write_live()

  # ------------------------------------------------------------ 命令

  def _poll_cmd(self) -> None:
    req = read_int(self.params, "EplCalibRequest", 0)
    if req == self._last_req:
      return
    self._last_req = req
    cmd = read_str(self.params, "EplCalibCmd").lower()
    if cmd == "start":
      self.start()
    elif cmd == "stop":
      self.stop()

  def start(self) -> None:
    if self._session is not None and self._session.state == "running":
      return
    self._session = CalibSession(started_wall=_wall())
    base = os.path.join(self.calib_root, time.strftime("calib-%Y%m%d-%H%M%S", time.localtime()))
    sess_dir, n = base, 1
    while os.path.exists(sess_dir):
      n += 1
      sess_dir = f"{base}-{n}"
    self._session_id = os.path.basename(sess_dir)
    self._session_dir = sess_dir
    try:
      os.makedirs(sess_dir, exist_ok=True)
      self._samples_fp = open(os.path.join(sess_dir, SAMPLES_NAME), "w", encoding="utf-8")
    except OSError as e:
      self._log(f"cannot create session dir: {e}")
      self._samples_fp = None
    self._samples = []
    self._last_write_t = None
    self._publish_session()
    self._write_live()
    self._log(f"session started {self._session_id}")

  def stop(self) -> None:
    if self._session is None or self._session.state != "running":
      return
    self._session.stop()
    self._finalize()

  # ------------------------------------------------------------ 采样

  def _next_sample(self, now: float):
    if self._sample_source is not None:
      return self._sample_source(now)
    msg = self._recv_car_state()
    if msg is None:
      return None
    try:
      cs = msg.carState
    except Exception:
      return None
    return sample_from_car_state(cs, now)

  def _recv_car_state(self):
    if self._messaging is None:
      self._messaging = _load_messaging()
    if self._messaging is None:
      return None
    if self._sm is None:
      try:
        self._sm = self._messaging.sub_sock("carState", conflate=True)
      except Exception:
        return None
    try:
      return self._messaging.recv_sock(self._sm)
    except Exception:
      return None

  def _append_sample(self, sample: dict) -> None:
    if self._samples_fp is None:
      return
    t = float(sample.get("t", 0.0))
    buttons = sample.get("buttons") or []
    if self._last_write_t is not None and not buttons \
        and (t - self._last_write_t) < SAMPLE_WRITE_PERIOD_S:
      return
    self._last_write_t = t
    self._samples.append(sample)
    try:
      self._samples_fp.write(json.dumps(sample, ensure_ascii=False, separators=(",", ":")) + "\n")
      self._samples_fp.flush()
    except OSError:
      pass

  # ------------------------------------------------------------ 结束 / 落盘

  def _finalize(self) -> None:
    sess = self._session
    if sess is None:
      return
    if self._samples_fp is not None:
      try:
        self._samples_fp.flush()
        self._samples_fp.close()
      except Exception:
        pass
      self._samples_fp = None

    summary = sess.summary(self._samples)
    summary["session"] = self._session_id
    summary["started_at"] = round(sess.started_wall, 3)
    summary["ended_at"] = round(_wall(), 3)
    summary["samples_written"] = len(self._samples)
    if self._session_dir:
      _write_json(os.path.join(self._session_dir, SUMMARY_NAME), summary)
      _write_json(os.path.join(self._session_dir, META_NAME), {
        "version": 1,
        "session": self._session_id,
        "state": sess.state,
        "steps_total": sess.total,
        "steps_done": sess.index,
        "samples": len(self._samples),
        "error": sess.error,
        "started_at": summary["started_at"],
        "ended_at": summary["ended_at"],
      })
    self._publish_session()
    self._write_live()
    self._log(f"session {sess.state} {self._session_id}: {sess.error or 'ok'}")

  def close(self) -> None:
    if self._samples_fp is not None:
      try:
        self._samples_fp.close()
      except Exception:
        pass
      self._samples_fp = None

  # ------------------------------------------------------------ Params / live.json

  def _put_many(self, kv: dict) -> None:
    for key, val in kv.items():
      if self._published.get(key) == val:
        continue
      self._published[key] = val
      try:
        self.params.put(key, val)
      except Exception:
        pass

  def _publish_idle(self) -> None:
    self._put_many({
      "EplCalibState": "idle",
      "EplCalibStep": 0,
      "EplCalibTotal": len(STEPS),
      "EplCalibPrompt": "",
      "EplCalibHint": "",
      "EplCalibError": "",
      "EplCalibSummary": "",
    })

  def _publish_session(self) -> None:
    sess = self._session
    if sess is None:
      self._publish_idle()
      return
    summary_text = ""
    if sess.state in ("done", "aborted"):
      summary_text = human_summary(sess.summary(self._samples))
    self._put_many({
      "EplCalibState": sess.state,
      "EplCalibStep": sess.index,
      "EplCalibTotal": sess.total,
      "EplCalibPrompt": sess.prompt,
      "EplCalibHint": sess.hint,
      "EplCalibError": sess.error,
      "EplCalibSummary": summary_text,
    })

  def _write_live(self) -> None:
    sess = self._session
    live = {
      "state": sess.state if sess is not None else "idle",
      "step": sess.index if sess is not None else 0,
      "total": sess.total if sess is not None else len(STEPS),
      "step_id": sess.step_id if sess is not None else "idle",
      "prompt": sess.prompt if sess is not None else "",
      "hint": sess.hint if sess is not None else "",
      "error": sess.error if sess is not None else "",
      "session": self._session_id if sess is not None else "",
      "updated_at": round(_wall(), 3),
    }
    _write_json(os.path.join(self.calib_root, LIVE_NAME), live)


# --------------------------------------------------------------------------- 离线回放

def replay_samples(samples: list) -> dict:
  """把一段 samples 喂给状态机，返回 summary（PC 端离线回放 / 测试用）。"""
  sess = CalibSession()
  for s in samples:
    sess.update(s)
    if sess.state != "running":
      break
  return sess.summary(samples)


def replay_file(path: str) -> dict:
  samples = []
  with open(path, "r", encoding="utf-8") as f:
    for line in f:
      line = line.strip()
      if line:
        samples.append(json.loads(line))
  return replay_samples(samples)


# --------------------------------------------------------------------------- 入口

def _stderr_log(msg: str) -> None:
  try:
    sys.stderr.write(f"[epl_calibd] {msg}\n")
    sys.stderr.flush()
  except Exception:
    pass


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description="EasyPilot 原地标定守护进程")
  ap.add_argument("--once", action="store_true",
                  help="打印当前 <easypilot>/calib/live.json 状态后退出（不订阅 carState、不写参数）")
  ap.add_argument("--replay", default="",
                  help="离线回放 samples.jsonl：跑一遍状态机并打印 summary JSON")
  ap.add_argument("--root", default="", help="easypilot 根目录（默认 <realdata 同级>/easypilot）")
  ap.add_argument("--interval", type=float, default=TICK_INTERVAL_S, help="守护轮询间隔（秒）")
  args, _unknown = ap.parse_known_args(argv)      # manager 拉起时 argv 可能带别的参数

  if args.replay:
    print(json.dumps(replay_file(args.replay), ensure_ascii=False, sort_keys=True))
    return 0

  paths = default_paths()
  if args.root:
    paths["epl_root"] = args.root
    paths["calib_root"] = os.path.join(args.root, CALIB_SUBDIR)

  if args.once:
    live_path = os.path.join(paths["calib_root"], LIVE_NAME)
    try:
      with open(live_path, "r", encoding="utf-8") as f:
        live = json.load(f)
    except (OSError, ValueError):
      live = {"state": "idle", "step": 0, "total": len(STEPS)}
    print(json.dumps(live, ensure_ascii=False, sort_keys=True))
    return 0

  try:
    from openpilot.common.params import Params
    params = Params()
  except Exception:
    _stderr_log("cannot create Params(); only --once / --replay mode is usable here")
    return 1

  daemon = CalibDaemon(params, paths, log=_stderr_log)
  _stderr_log(f"started calib_root={daemon.calib_root}")
  try:
    while True:
      try:
        daemon.tick()
      except Exception as e:
        _stderr_log(f"tick failed: {e}")
      time.sleep(max(0.05, args.interval))
  except KeyboardInterrupt:
    pass
  finally:
    daemon.close()
  return 0


if __name__ == "__main__":
  sys.exit(main())
