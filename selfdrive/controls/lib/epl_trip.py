"""EasyPilot 行程统计与开去哪上报核心（纯逻辑，不依赖 cereal / UI / 线程）。

协议来源：开去哪微信小程序 C3/C2 设备端参考实现（kaiquna.py）：
  * 心跳 POST /update_device_heartbeat
      {"device_id", "last_active_time", "gear"}
  * 行程 POST /receive_driving_data
      33 个顶层字段（见 TRIP_TOP_FIELDS），单位与参考实现一致：
      距离 km、时长 min、速度 km/h、温度 °C、占用率 %。
  * 只做本机行程统计与上报，不拉在线人数 / 排行榜，也不处理远程命令。

数据落在本机目录（默认 /data/media/0/easypilot/trip，可用 EPL_TRIP_ROOT 覆盖）：
  lifetime.json         累计统计（与参考实现 miniapp_lifetime.json 同构）
  history.json          最近 300 段行程（供本机报表 + 7 日趋势）
  pending_<trip_id>.json 待上报行程（失败保留，重启后继续补传）
  bad/                  无法解析的坏 pending 留证
  report.json           本机 UI 直接读取的报表快照（每秒刷新）
"""

from __future__ import annotations

import datetime
import json
import math
import os
import re
import time
import urllib.error
import urllib.request

# ---------------------------------------------------------------------------
# 开去哪云端配置（内置，与参考仓库 install_kaiquna.sh 默认值一致）
# ---------------------------------------------------------------------------
DEFAULT_BASE = "https://backend.appmiaoda.com/projects/supabase305154498811179008/functions/v1"
DEFAULT_ANON_KEY = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJhdWQiOiJhdXRoZW50aWNhdGVkIiwiZXhwIjoyMDkyMTgxNzAyLCJpc3MiOiJzdXBhYmFzZSIsInJvbGUiOiJhbm9uIiwic3ViIjoiYW5vbiJ9."
    "MsZM1Na7aByRRAZzHOC4wZFrMgHunSgQYGOeMxFs-bI"
)
HTTP_TIMEOUT_S = 10
HEARTBEAT_INTERVAL_S = 30
RETRY_INTERVAL_S = 60
PERF_INTERVAL_S = 5

# 行程状态机参数（与参考实现一致）
MOVING_SPEED_MS = 0.5
MIN_ACCUM_SPEED = 1.0
MAX_DT = 1.5
MIN_TRIP_END_SPEED = 0.1

MAX_HISTORY_TRIPS = 300
REPORT_VERSION = 1

# 行程 payload 顶层 33 字段（少一个都算协议不合格）
TRIP_TOP_FIELDS = [
    "device_id", "trip_id", "trip_start_time", "trip_end_time",
    "total_distance", "op_distance", "total_duration", "op_duration",
    "continuous_op_duration", "max_speed", "avg_speed", "max_single_distance",
    "driver_takeover_count", "forward_collision_warning_count",
    "tailgating_handled_count", "front_vehicle_static_warning_count",
    "front_vehicle_brake_warning_count", "front_vehicle_slow_warning_count",
    "front_vehicle_start_reminder_count", "lane_change_assist_count",
    "max_temperature", "min_temperature", "avg_temperature",
    "max_cpu_temperature", "min_cpu_temperature", "avg_cpu_temperature",
    "max_cpu_usage", "min_cpu_usage", "avg_cpu_usage",
    "max_memory_usage", "min_memory_usage", "avg_memory_usage",
    "lifetime_stats",
]

STAT_KEYS = [
    "total_distance", "op_distance", "total_duration", "op_duration",
    "continuous_op_duration", "max_speed", "avg_speed", "max_single_distance",
    "driver_takeover_count", "forward_collision_warning_count",
    "tailgating_handled_count", "front_vehicle_static_warning_count",
    "front_vehicle_brake_warning_count", "front_vehicle_slow_warning_count",
    "front_vehicle_start_reminder_count", "lane_change_assist_count",
    "max_temperature", "min_temperature", "avg_temperature",
    "max_cpu_temperature", "min_cpu_temperature", "avg_cpu_temperature",
    "max_cpu_usage", "min_cpu_usage", "avg_cpu_usage",
    "max_memory_usage", "min_memory_usage", "avg_memory_usage",
]

COUNT_KEYS = [
    "driver_takeover_count", "forward_collision_warning_count",
    "tailgating_handled_count", "front_vehicle_static_warning_count",
    "front_vehicle_brake_warning_count", "front_vehicle_slow_warning_count",
    "front_vehicle_start_reminder_count", "lane_change_assist_count",
]
SUM_KEYS = ["total_distance", "op_distance", "total_duration", "op_duration"]
MAX_KEYS = ["max_speed", "max_single_distance", "continuous_op_duration",
            "max_temperature", "max_cpu_temperature", "max_cpu_usage",
            "max_memory_usage"]
MIN_KEYS = ["min_temperature", "min_cpu_temperature", "min_cpu_usage",
            "min_memory_usage"]
AVG_KEYS = ["avg_speed", "avg_temperature", "avg_cpu_temperature",
            "avg_cpu_usage", "avg_memory_usage"]

# 前车类预警（综合评分会扣分）；接管/变道/起步提醒属于使用统计，不扣分
SAFETY_WARNING_KEYS = [
    "forward_collision_warning_count", "tailgating_handled_count",
    "front_vehicle_static_warning_count", "front_vehicle_brake_warning_count",
    "front_vehicle_slow_warning_count",
]

SCENE_ROWS = [
    ("driver_takeover_count", "驾驶员接管数", "green"),
    ("lane_change_assist_count", "拨杆变道辅助", "green"),
    ("tailgating_handled_count", "处理跟车过近", "amber"),
    ("front_vehicle_static_warning_count", "前车静止预警", "amber"),
    ("front_vehicle_start_reminder_count", "前车起步提醒", "green"),
    ("forward_collision_warning_count", "前方碰撞预警", "amber"),
    ("front_vehicle_slow_warning_count", "前车龟速预警", "amber"),
    ("front_vehicle_brake_warning_count", "前车刹车预警", "amber"),
]


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def now_s() -> int:
    return int(time.time())


def default_root() -> str:
    return os.environ.get("EPL_TRIP_ROOT", "").strip() or "/data/media/0/easypilot/trip"


def m_to_km(m) -> float:
    return round(float(m) / 1000.0, 2)


def s_to_min(s) -> int:
    """秒 -> 整分钟（half-up，与参考实现一致）。"""
    return int(math.floor(float(s) / 60.0 + 0.5))


def ms_to_kmh(v) -> float:
    return round(float(v) * 3.6, 1)


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return int(default)


def _minmaxavg(values, digit=1):
    """过滤 0/None 后返回 (max, min, avg)；全空时返回 (0, 0, 0)。"""
    vals = [float(v) for v in values if v not in (None, 0) and _num(v) != 0]
    if not vals:
        return 0.0, 0.0, 0.0
    return round(max(vals), digit), round(min(vals), digit), round(sum(vals) / len(vals), digit)


def atomic_write_text(path: str, text: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def atomic_write_json(path: str, obj) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2))


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def safe_trip_filename(trip_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(trip_id or "trip"))[:180]


# ---------------------------------------------------------------------------
# 开去哪云端客户端（只保留心跳 + 行程上报；不拉排行榜/在线人数）
# ---------------------------------------------------------------------------
def _parse_json(raw: bytes):
    try:
        txt = (raw or b"").decode("utf-8", "replace").strip()
        return json.loads(txt) if txt else {}
    except Exception:
        return {}


def _urllib_transport(method: str, url: str, headers: dict, data: bytes | None, timeout: float):
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, _parse_json(resp.read())
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        return e.code, _parse_json(body)
    except Exception as e:
        return None, {"error": str(e)}


class CloudClient:
    """开去哪最小 HTTP 客户端；transport 可注入以便离线测试。"""

    def __init__(self, base: str = DEFAULT_BASE, anon_key: str = DEFAULT_ANON_KEY,
                 timeout: float = HTTP_TIMEOUT_S, transport=None, clock=time.time,
                 user_agent: str = "Mozilla/5.0"):
        self.base = (base or DEFAULT_BASE).rstrip("/")
        self.anon_key = anon_key or DEFAULT_ANON_KEY
        self.timeout = float(timeout)
        self._transport = transport or _urllib_transport
        self._clock = clock
        self.user_agent = user_agent

    def _post(self, path: str, payload: dict):
        url = self.base + path
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if self.anon_key:
            headers["Authorization"] = "Bearer " + self.anon_key
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            return self._transport("POST", url, headers, data, self.timeout)
        except Exception as e:
            return None, {"error": str(e)}

    def heartbeat(self, device_id: str, gear: str = "unknown"):
        payload = {
            "device_id": device_id,
            "last_active_time": int(self._clock()),
            "gear": gear or "unknown",
        }
        return self._post("/update_device_heartbeat", payload)

    def report_trip(self, payload: dict):
        return self._post("/receive_driving_data", payload)


def heartbeat_ok(status, resp) -> bool:
    return status == 200 and isinstance(resp, dict) and resp.get("success", True) is not False


def report_ok(status, resp) -> bool:
    return status == 200 and isinstance(resp, dict) and resp.get("success", True) is not False


def cloud_error_text(status, resp) -> str:
    if isinstance(resp, dict):
        for key in ("warning", "error", "message", "msg"):
            val = resp.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if status is None:
        return "网络不可用"
    return f"HTTP {status}"


# ---------------------------------------------------------------------------
# 累计统计与上报 payload
# ---------------------------------------------------------------------------
def new_lifetime(device_id: str) -> dict:
    life = {"device_id": device_id, "last_updated": now_s(), "trip_count": 0}
    for k in STAT_KEYS:
        life[k] = 0
    return life


def normalize_lifetime(life, device_id: str) -> dict:
    out = new_lifetime(device_id)
    if not isinstance(life, dict):
        return out
    out["trip_count"] = _int(life.get("trip_count", 0), 0)
    out["last_updated"] = _int(life.get("last_updated", now_s()), now_s())
    for k in STAT_KEYS:
        if k in COUNT_KEYS:
            out[k] = _int(life.get(k, 0), 0)
        else:
            out[k] = _num(life.get(k, 0), 0.0)
            # 保留参考实现的小数位数习惯；min/avg 允许 1 位，距离 2 位
            if k in SUM_KEYS and "distance" in k:
                out[k] = round(out[k], 2)
            elif k in ("total_duration", "op_duration"):
                out[k] = int(round(out[k]))
    out["device_id"] = device_id
    return out


def lifetime_payload(life: dict, sync_time: int) -> dict:
    out = {}
    for k in STAT_KEYS:
        out[k] = life.get(k, 0)
    out["trip_count"] = _int(life.get("trip_count", 0), 0)
    out["sync_time"] = int(sync_time)
    return out


def apply_trip_to_lifetime(life: dict, payload: dict, sync_time: int, device_id: str) -> dict:
    """把一段行程并入累计统计（就地修改），返回 lifetime_stats 上报体。"""
    life["device_id"] = device_id
    life["last_updated"] = int(sync_time)
    n = _int(life.get("trip_count", 0), 0) + 1
    for k in SUM_KEYS + COUNT_KEYS:
        if k in COUNT_KEYS:
            life[k] = _int(life.get(k, 0), 0) + _int(payload.get(k, 0), 0)
        else:
            life[k] = round(_num(life.get(k, 0.0)) + _num(payload.get(k, 0.0)), 2)
    for k in MAX_KEYS:
        life[k] = max(_num(life.get(k, 0.0)), _num(payload.get(k, 0.0)))
    for k in MIN_KEYS:
        old = _num(life.get(k, 0.0))
        cur = _num(payload.get(k, 0.0))
        life[k] = min(old, cur) if old > 0 else cur
    for k in AVG_KEYS:
        old = _num(life.get(k, 0.0))
        life[k] = round((old * (n - 1) + _num(payload.get(k, 0.0))) / n, 1)
    life["trip_count"] = n
    if "total_duration" in life:
        life["total_duration"] = int(round(_num(life["total_duration"])))
    if "op_duration" in life:
        life["op_duration"] = int(round(_num(life["op_duration"])))
    return lifetime_payload(life, sync_time)


def fill_trip_fields(payload: dict) -> dict:
    for k in TRIP_TOP_FIELDS:
        if k != "lifetime_stats" and k not in payload:
            payload[k] = 0
    return payload


def compact_trip(payload: dict) -> dict:
    """历史记录：去掉体积较大的 lifetime_stats，保留 32 个行程字段 + 本地评分。"""
    rec = {k: v for k, v in payload.items() if k != "lifetime_stats"}
    score, grade = score_trip(rec)
    rec["score"] = score
    rec["grade"] = grade
    return rec


# ---------------------------------------------------------------------------
# 综合评分（本地展示用；非开去哪云端公式）
# ---------------------------------------------------------------------------
def score_grade(score: int) -> str:
    if score >= 85:
        return "优秀"
    if score >= 70:
        return "良好"
    if score >= 60:
        return "一般"
    return "待提升"


def score_trip(payload: dict):
    """0-100 本地综合体验评分。

    规则（透明、可预期）：
      基础 100；扣分项：
      - OP 使用率：未使用比例 × 30
      - 驾驶员接管：每 10km 接管次数 × 0.5（封顶 20）
      - 安全预警：每 10km 预警次数 × 0.5（封顶 20）
      - 连续 OP 占比：行程≥5min 且连续 OP/总时长 <30% 时，差值 × 20
      - 超速：最高车速超过 120km/h 的部分 × 0.25
    变道辅助、前车起步提醒不扣分；无里程返回 0 / "—"。
    """
    km = max(_num(payload.get("total_distance", 0.0)), 0.0)
    if km <= 0.0:
        return 0, "—"
    op_km = max(0.0, min(_num(payload.get("op_distance", 0.0)), km))
    op_rate = op_km / km
    takeovers = max(0, _int(payload.get("driver_takeover_count", 0), 0))
    warnings = sum(max(0, _int(payload.get(k, 0), 0)) for k in SAFETY_WARNING_KEYS)
    duration = max(_num(payload.get("total_duration", 0), 0.0), 0.0)
    cont = max(_num(payload.get("continuous_op_duration", 0), 0.0), 0.0)
    max_speed = max(_num(payload.get("max_speed", 0), 0.0), 0.0)

    penalty = (1.0 - op_rate) * 30.0
    penalty += min(20.0, takeovers / max(km, 1.0) * 10.0 * 0.5)
    penalty += min(20.0, warnings / max(km, 1.0) * 10.0 * 0.5)
    if duration >= 5.0:
        penalty += max(0.0, 0.30 - min(1.0, cont / duration)) * 20.0
    penalty += max(0.0, max_speed - 120.0) * 0.25
    score = int(max(0, min(100, round(100.0 - penalty))))
    return score, score_grade(score)


# ---------------------------------------------------------------------------
# 本机报表
# ---------------------------------------------------------------------------
def empty_trip_payload() -> dict:
    p = {"device_id": "", "trip_id": "", "trip_start_time": 0, "trip_end_time": 0}
    for k in STAT_KEYS:
        p[k] = 0
    return p


def trip_summary(payload: dict | None, active: bool = False) -> dict:
    p = empty_trip_payload()
    if isinstance(payload, dict):
        p.update(payload)
    total = round(max(_num(p.get("total_distance", 0.0)), 0.0), 2)
    op = round(max(0.0, min(_num(p.get("op_distance", 0.0)), total)), 2)
    manual = round(max(0.0, total - op), 2)
    op_pct = round(op / total * 100.0, 1) if total > 0 else 0.0
    counts = {k: max(0, _int(p.get(k, 0), 0)) for k in COUNT_KEYS}
    score, grade = score_trip(p)
    return {
        "active": bool(active),
        "trip_id": str(p.get("trip_id") or ""),
        "start_time": _int(p.get("trip_start_time", 0), 0),
        "end_time": _int(p.get("trip_end_time", 0), 0),
        "total_distance": total,
        "op_distance": op,
        "manual_distance": manual,
        "op_usage_pct": op_pct,
        "total_duration": int(max(0, _int(p.get("total_duration", 0), 0))),
        "op_duration": int(max(0, _int(p.get("op_duration", 0), 0))),
        "continuous_op_duration": int(max(0, _int(p.get("continuous_op_duration", 0), 0))),
        "max_speed": round(max(0.0, _num(p.get("max_speed", 0), 0.0)), 1),
        "avg_speed": round(max(0.0, _num(p.get("avg_speed", 0), 0.0)), 1),
        "max_single_distance": round(max(0.0, _num(p.get("max_single_distance", 0), 0.0)), 2),
        "scene_total": int(sum(counts.values())),
        "counts": counts,
        "performance": {
            "temperature": {
                "min": _num(p.get("min_temperature", 0), 0.0),
                "avg": _num(p.get("avg_temperature", 0), 0.0),
                "max": _num(p.get("max_temperature", 0), 0.0),
            },
            "cpu_temperature": {
                "min": _num(p.get("min_cpu_temperature", 0), 0.0),
                "avg": _num(p.get("avg_cpu_temperature", 0), 0.0),
                "max": _num(p.get("max_cpu_temperature", 0), 0.0),
            },
            "cpu_usage": {
                "min": _num(p.get("min_cpu_usage", 0), 0.0),
                "avg": _num(p.get("avg_cpu_usage", 0), 0.0),
                "max": _num(p.get("max_cpu_usage", 0), 0.0),
            },
            "memory_usage": {
                "min": _num(p.get("min_memory_usage", 0), 0.0),
                "avg": _num(p.get("avg_memory_usage", 0), 0.0),
                "max": _num(p.get("max_memory_usage", 0), 0.0),
            },
        },
        "score": score,
        "grade": grade,
    }


def _local_date(ts: int):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).date()
    except Exception:
        return datetime.date.today()


def build_daily_trend(history: list, active_payload: dict | None, now: int) -> dict:
    """最近 7 个自然日（含今天）的里程趋势；active 行程计入今天。"""
    today = _local_date(now)
    days = [today - datetime.timedelta(days=i) for i in range(6, -1, -1)]
    dist = {d: 0.0 for d in days}
    op_dist = {d: 0.0 for d in days}
    for rec in history or []:
        if not isinstance(rec, dict):
            continue
        ts = _int(rec.get("trip_end_time", 0), 0) or _int(rec.get("trip_start_time", 0), 0)
        if ts <= 0:
            continue
        d = _local_date(ts)
        if d in dist:
            total = max(0.0, _num(rec.get("total_distance", 0.0)))
            op = max(0.0, min(_num(rec.get("op_distance", 0.0)), total))
            dist[d] += total
            op_dist[d] += op
    if isinstance(active_payload, dict):
        total = max(0.0, _num(active_payload.get("total_distance", 0.0)))
        op = max(0.0, min(_num(active_payload.get("op_distance", 0.0)), total))
        if today in dist:
            dist[today] += total
            op_dist[today] += op
    rows = []
    for d in days:
        rows.append({
            "date": d.strftime("%m/%d"),
            "date_iso": d.isoformat(),
            "distance": round(dist[d], 2),
            "op_distance": round(op_dist[d], 2),
        })
    nonzero = [r["distance"] for r in rows if r["distance"] > 0]
    if nonzero:
        dmax = round(max(nonzero), 1)
        dmin = round(min(nonzero), 1)
        davg = round(sum(nonzero) / len(nonzero), 1)
    else:
        dmax = dmin = davg = 0.0
    return {
        "daily": rows,
        "daily_max": dmax,
        "daily_avg": davg,
        "daily_min": dmin,
        "today_distance": round(dist.get(today, 0.0), 2),
    }


def default_upload_status() -> dict:
    return {
        "enabled": True,
        "last_heartbeat": 0,
        "heartbeat_ok": False,
        "heartbeat_message": "尚未发送心跳",
        "last_heartbeat_attempt": 0,
        "pending_count": 0,
        "last_upload_time": 0,
        "last_upload_ok": False,
        "last_upload_error": "",
    }


def build_report(device_id: str, history: list, lifetime: dict,
                 upload: dict | None = None, active_payload: dict | None = None,
                 now: int | None = None) -> dict:
    now = int(now if now is not None else now_s())
    trips = [r for r in (history or []) if isinstance(r, dict)]
    upload_out = default_upload_status()
    if isinstance(upload, dict):
        upload_out.update(upload)

    if isinstance(active_payload, dict):
        trip_raw = active_payload
        is_active = True
    elif trips:
        trip_raw = trips[-1]
        is_active = False
    else:
        trip_raw = None
        is_active = False

    report = {
        "version": REPORT_VERSION,
        "updated_at": now,
        "device_id": device_id or "",
        "has_data": bool(trip_raw is not None),
        "trip_active": is_active,
        "trip": trip_summary(trip_raw, active=is_active),
        "daily": build_daily_trend(trips, active_payload if is_active else None, now),
        "lifetime": {
            "trip_count": _int((lifetime or {}).get("trip_count", 0), 0),
            "total_distance": round(_num((lifetime or {}).get("total_distance", 0), 0.0), 2),
            "op_distance": round(_num((lifetime or {}).get("op_distance", 0), 0.0), 2),
            "total_duration": _int((lifetime or {}).get("total_duration", 0), 0),
            "op_duration": _int((lifetime or {}).get("op_duration", 0), 0),
        },
        "upload": upload_out,
    }
    return report


# ---------------------------------------------------------------------------
# 落盘存储
# ---------------------------------------------------------------------------
class TripStore:
    def __init__(self, root: str = ""):
        self.root = root or default_root()
        self.lifetime_path = os.path.join(self.root, "lifetime.json")
        self.history_path = os.path.join(self.root, "history.json")
        self.report_path = os.path.join(self.root, "report.json")
        self.bad_dir = os.path.join(self.root, "bad")

    def ensure_dirs(self):
        os.makedirs(self.root, exist_ok=True)
        os.makedirs(self.bad_dir, exist_ok=True)

    def pending_path(self, trip_id: str) -> str:
        return os.path.join(self.root, "pending_%s.json" % safe_trip_filename(trip_id))

    def load_lifetime(self, device_id: str) -> dict:
        return normalize_lifetime(read_json(self.lifetime_path, None), device_id)

    def save_lifetime(self, life: dict):
        atomic_write_json(self.lifetime_path, life)

    def load_history(self) -> list:
        obj = read_json(self.history_path, None)
        if isinstance(obj, dict):
            trips = obj.get("trips", [])
        elif isinstance(obj, list):
            trips = obj
        else:
            trips = []
        out = [r for r in trips if isinstance(r, dict) and r.get("trip_id")]
        out.sort(key=lambda r: _int(r.get("trip_end_time", 0), 0))
        return out[-MAX_HISTORY_TRIPS:]

    def save_history(self, trips: list):
        trips = sorted([r for r in trips if isinstance(r, dict) and r.get("trip_id")],
                       key=lambda r: _int(r.get("trip_end_time", 0), 0))
        trips = trips[-MAX_HISTORY_TRIPS:]
        atomic_write_json(self.history_path, {
            "version": 1,
            "updated_at": now_s(),
            "trips": trips,
        })

    def append_history(self, payload: dict) -> list:
        trips = self.load_history()
        tid = str(payload.get("trip_id") or "")
        if tid:
            trips = [r for r in trips if str(r.get("trip_id") or "") != tid]
        rec = compact_trip(payload)
        trips.append(rec)
        self.save_history(trips)
        return trips

    def write_pending(self, payload: dict):
        tid = str(payload.get("trip_id") or "")
        if not tid:
            raise ValueError("trip payload missing trip_id")
        atomic_write_json(self.pending_path(tid), payload)

    def delete_pending(self, trip_id: str):
        path = self.pending_path(trip_id)
        for p in (path, path + ".tmp"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass

    def move_bad(self, path: str, reason: str = "") -> str:
        try:
            self.ensure_dirs()
            dst = os.path.join(self.bad_dir, os.path.basename(path) + "." + str(now_s()))
            os.replace(path, dst)
            return dst
        except Exception:
            return ""

    def scan_pending(self) -> list:
        """扫描 pending_*.json（忽略 .tmp）；坏文件移入 bad/ 留证。"""
        try:
            names = sorted(os.listdir(self.root))
        except Exception:
            return []
        out = []
        for name in names:
            if not name.startswith("pending_") or not name.endswith(".json"):
                continue
            path = os.path.join(self.root, name)
            payload = read_json(path, None)
            if not isinstance(payload, dict) or not payload.get("trip_id"):
                self.move_bad(path, "invalid json")
                continue
            out.append(payload)
        return out

    def pending_count(self) -> int:
        try:
            return len([n for n in os.listdir(self.root)
                        if n.startswith("pending_") and n.endswith(".json")])
        except Exception:
            return 0

    def write_report(self, report: dict):
        atomic_write_json(self.report_path, report)

    def reconcile_history_from_pending(self) -> list:
        """启动时把已落盘但崩溃前没进 history 的 pending 行程补进本机历史。"""
        trips = self.load_history()
        known = {str(r.get("trip_id") or "") for r in trips}
        changed = False
        for payload in self.scan_pending():
            tid = str(payload.get("trip_id") or "")
            if tid and tid not in known:
                trips.append(compact_trip(payload))
                known.add(tid)
                changed = True
        if changed:
            self.save_history(trips)
        return trips[-MAX_HISTORY_TRIPS:]


# ---------------------------------------------------------------------------
# 行程采集状态机（与 cereal/线程无关，传入 snap 即可）
# ---------------------------------------------------------------------------
class TripCollector:
    def __init__(self, device_id: str, perf=None, now_fn=time.time):
        self.device_id = device_id
        self.perf = perf
        self._now_fn = now_fn
        self.lifetime = new_lifetime(device_id)
        self._cur = self._new_trip()
        self._trip_seq = 0
        self._last_trip_sec = -1
        self._prev_op_active = False
        self._prev_fcw = False
        self._prev_events = set()
        self._prev_blinker = False
        self._event_latched = {}
        self._last_temp_t = 0.0
        self.gear = "unknown"

    def set_lifetime(self, life: dict):
        self.lifetime = normalize_lifetime(life, self.device_id)

    @property
    def is_active(self) -> bool:
        return bool(self._cur.get("active"))

    @staticmethod
    def _new_trip() -> dict:
        d = {
            "active": False, "start_time": 0, "perf_t0": 0.0,
            "total_distance": 0.0, "total_duration": 0.0,
            "op_distance": 0.0, "op_duration": 0.0,
            "continuous_op_duration": 0.0, "cur_continuous": 0.0,
            "max_continuous": 0.0, "single_op_distance": 0.0,
            "max_single_distance": 0.0, "max_speed": 0.0,
            "sum_speed": 0.0, "speed_samples": 0, "last_v": 0.0,
            "device_temps": [],
        }
        for k in COUNT_KEYS:
            d[k] = 0
        return d

    def _now(self) -> int:
        try:
            return int(self._now_fn())
        except Exception:
            return now_s()

    # ---- 事件计数（上升沿 + 去抖） ----
    def _count_event(self, key, cond, latch_key, reset_cond):
        if reset_cond:
            self._event_latched[latch_key] = False
            return
        if cond and not self._event_latched.get(latch_key, False):
            self._cur[key] += 1
            self._event_latched[latch_key] = True

    def _events_tick(self, snap: dict):
        c = self._cur
        op = bool(snap.get("op_active"))
        events = set(snap.get("events") or [])
        new_events = events - self._prev_events
        self._prev_events = events
        v = _num(snap.get("vEgo", 0.0))
        lead = snap.get("lead")

        if self._prev_op_active and not op:
            c["driver_takeover_count"] += 1
        self._prev_op_active = op

        fcw = bool(snap.get("fcw"))
        if (fcw and not self._prev_fcw) or ({"fcw", "stockFcw"} & new_events):
            c["forward_collision_warning_count"] += 1
        self._prev_fcw = fcw

        blinker = bool(snap.get("leftBlinker")) or bool(snap.get("rightBlinker"))
        if ({"laneChange", "laneChangeBlocked"} & new_events) or \
                (op and v >= 8.0 and blinker and not self._prev_blinker):
            c["lane_change_assist_count"] += 1
        self._prev_blinker = blinker

        no_lead = (not op) or (lead is None)
        d_rel = _num(lead.get("dRel", 0.0)) if isinstance(lead, dict) else 0.0
        v_rel = _num(lead.get("vRel", 0.0)) if isinstance(lead, dict) else 0.0
        a_lead_k = _num(lead.get("aLeadK", 0.0)) if isinstance(lead, dict) else 0.0
        v_lead_abs = v + v_rel
        safe_dist = max(v * 0.8, 10.0)

        self._count_event("tailgating_handled_count",
                          v_rel * 3.6 > 5.0 and d_rel < safe_dist,
                          "tail", no_lead)
        self._count_event("front_vehicle_static_warning_count",
                          v_lead_abs * 3.6 < 2.0, "static", no_lead)
        self._count_event("front_vehicle_slow_warning_count",
                          v_rel * 3.6 > 30.0 and d_rel < 1.5 * safe_dist,
                          "slow", no_lead)
        self._count_event("front_vehicle_brake_warning_count",
                          a_lead_k < -3.0 and safe_dist <= d_rel < 1.5 * safe_dist,
                          "brake", no_lead)
        if {"resumeRequired", "resumeBlocked"} & new_events:
            c["front_vehicle_start_reminder_count"] += 1

    # ---- 主循环每帧 ----
    def update(self, snap: dict):
        """喂一帧；行程结束时返回完整 payload，否则返回 None。"""
        gear = str(snap.get("gear") or "unknown")
        self.gear = gear
        v = _num(snap.get("vEgo", 0.0))
        dt = _num(snap.get("dt", 0.0))
        dt = min(max(dt, 0.0), MAX_DT)
        c = self._cur

        if not c["active"]:
            if bool(snap.get("started", True)) and gear != "park" and v > MOVING_SPEED_MS:
                self._start_trip()
            else:
                return None
        else:
            if v >= MIN_ACCUM_SPEED:
                dist = (v + c["last_v"]) / 2.0 * dt
                c["total_distance"] += dist
                c["total_duration"] += dt
                if v > c["max_speed"]:
                    c["max_speed"] = v
                c["sum_speed"] += v
                c["speed_samples"] += 1
                if snap.get("op_active"):
                    c["op_distance"] += dist
                    c["op_duration"] += dt
                    c["cur_continuous"] += dt
                    c["single_op_distance"] += dist
                    if c["cur_continuous"] > c["max_continuous"]:
                        c["max_continuous"] = c["cur_continuous"]
                    if c["single_op_distance"] > c["max_single_distance"]:
                        c["max_single_distance"] = c["single_op_distance"]
                else:
                    c["cur_continuous"] = 0.0
                    c["single_op_distance"] = 0.0
            c["last_v"] = v
            self._events_tick(snap)

            t = _num(snap.get("t", 0.0))
            dev_temp = _num(snap.get("device_temp", 0.0))
            if dev_temp and (t - self._last_temp_t >= 1.0 or t < self._last_temp_t):
                c["device_temps"].append(dev_temp)
                self._last_temp_t = t

            if gear == "park" and v < MIN_TRIP_END_SPEED:
                return self._end_trip()
        return None

    def _start_trip(self):
        c = self._cur
        c["active"] = True
        c["start_time"] = self._now()
        c["perf_t0"] = time.time()
        c["last_v"] = 0.0
        self._last_temp_t = 0.0

    def _perf_samples(self):
        c = self._cur
        samples = []
        if self.perf is not None:
            try:
                samples = list(self.perf.since(c["perf_t0"]))
            except Exception:
                samples = []
            if not samples:
                try:
                    latest = self.perf.latest()
                    if latest and any(_num(x) != 0 for x in latest):
                        samples = [(time.time(), latest[0], latest[1], latest[2])]
                except Exception:
                    samples = []
        return samples

    def _build_payload(self, end_time: int, include_lifetime: bool = False) -> dict:
        c = self._cur
        samples = self._perf_samples()
        cpu_usage = [s[1] for s in samples]
        mem_usage = [s[2] for s in samples]
        cpu_temp = [s[3] for s in samples]
        dev_temp = list(c.get("device_temps") or [])

        max_u, min_u, avg_u = _minmaxavg(cpu_usage)
        max_m, min_m, avg_m = _minmaxavg(mem_usage)
        max_ct, min_ct, avg_ct = _minmaxavg(cpu_temp)
        max_t, min_t, avg_t = _minmaxavg(dev_temp)

        avg_speed_ms = (c["sum_speed"] / c["speed_samples"]) if c["speed_samples"] else 0.0
        payload = {
            "device_id": self.device_id,
            "trip_id": "%s_%d" % (self.device_id, int(end_time)),
            "trip_start_time": int(c["start_time"]),
            "trip_end_time": int(end_time),
            "total_distance": m_to_km(c["total_distance"]),
            "op_distance": m_to_km(c["op_distance"]),
            "total_duration": s_to_min(c["total_duration"]),
            "op_duration": s_to_min(c["op_duration"]),
            "continuous_op_duration": s_to_min(c["max_continuous"]),
            "max_speed": ms_to_kmh(c["max_speed"]),
            "avg_speed": ms_to_kmh(avg_speed_ms),
            "max_single_distance": m_to_km(c["max_single_distance"]),
            "driver_takeover_count": int(c["driver_takeover_count"]),
            "forward_collision_warning_count": int(c["forward_collision_warning_count"]),
            "tailgating_handled_count": int(c["tailgating_handled_count"]),
            "front_vehicle_static_warning_count": int(c["front_vehicle_static_warning_count"]),
            "front_vehicle_brake_warning_count": int(c["front_vehicle_brake_warning_count"]),
            "front_vehicle_slow_warning_count": int(c["front_vehicle_slow_warning_count"]),
            "front_vehicle_start_reminder_count": int(c["front_vehicle_start_reminder_count"]),
            "lane_change_assist_count": int(c["lane_change_assist_count"]),
            "max_temperature": max_t, "min_temperature": min_t, "avg_temperature": avg_t,
            "max_cpu_temperature": max_ct, "min_cpu_temperature": min_ct,
            "avg_cpu_temperature": avg_ct,
            "max_cpu_usage": max_u, "min_cpu_usage": min_u, "avg_cpu_usage": avg_u,
            "max_memory_usage": max_m, "min_memory_usage": min_m,
            "avg_memory_usage": avg_m,
        }
        payload = fill_trip_fields(payload)
        if include_lifetime:
            payload["lifetime_stats"] = lifetime_payload(self.lifetime, end_time)
        return payload

    def snapshot(self, end_time: int | None = None) -> dict | None:
        """活动行程的实时快照（给本机 UI），不修改累计/不清空当前行程。"""
        if not self._cur.get("active"):
            return None
        ts = int(end_time if end_time is not None else self._now())
        return self._build_payload(ts, include_lifetime=False)

    def _end_trip(self) -> dict:
        end_time = self._now()
        sec = end_time
        if sec == self._last_trip_sec:
            self._trip_seq += 1
        else:
            self._trip_seq = 0
            self._last_trip_sec = sec
        trip_id = "%s_%d" % (self.device_id, sec)
        if self._trip_seq:
            trip_id += "_%d" % (self._trip_seq + 1)

        payload = self._build_payload(end_time, include_lifetime=False)
        payload["trip_id"] = trip_id
        payload["lifetime_stats"] = apply_trip_to_lifetime(
            self.lifetime, payload, end_time, self.device_id)

        self._cur = self._new_trip()
        self._prev_op_active = False
        self._prev_fcw = False
        self._prev_events = set()
        self._prev_blinker = False
        self._event_latched = {}
        self._last_temp_t = 0.0
        return payload

    def finalize(self, now: int | None = None) -> dict | None:
        """进程收到退出信号时强制结束当前行程，避免最后一趟丢失。"""
        if not self._cur.get("active"):
            return None
        if _num(self._cur.get("total_distance", 0.0)) < 1.0:
            self._cur = self._new_trip()
            return None
        if now is not None:
            self._now_fn = lambda: int(now)
        return self._end_trip()
