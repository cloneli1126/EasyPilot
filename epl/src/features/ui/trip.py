"""EasyPilot 设置页「行程」面板：本机行程报表（不拉排行榜）。

读取 epl_tripd 每秒写的 report.json，只展示本机数据：
本次里程/OP 使用率、近 7 日趋势、时长与车速、性能监控、场景统计、综合评分、
心跳/上报状态。无数据时给空态，不阻塞渲染。
"""

from __future__ import annotations

import json
import os
import time

import pyray as rl

from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget

DEFAULT_REPORT_PATH = "/data/media/0/easypilot/trip/report.json"
REFRESH_INTERVAL = 2.0
HEARTBEAT_FRESH_S = 90

# 与 epl_trip.SCENE_ROWS 对齐（顺序/标签）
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

CARD_BG = rl.Color(255, 255, 255, 15)
CARD_BORDER = rl.Color(255, 255, 255, 26)
TEXT = rl.Color(242, 244, 247, 255)
TEXT_SUB = rl.Color(242, 244, 247, 164)
TEXT_DIM = rl.Color(242, 244, 247, 110)
GREEN = rl.Color(46, 230, 91, 255)
GREEN_SOFT = rl.Color(46, 230, 91, 150)
GREEN_FAINT = rl.Color(46, 230, 91, 45)
AMBER = rl.Color(255, 170, 60, 255)
AMBER_SOFT = rl.Color(255, 170, 60, 170)
RED = rl.Color(255, 92, 92, 255)
TRACK = rl.Color(255, 255, 255, 28)
DIVIDER = rl.Color(255, 255, 255, 24)


def _default_path() -> str:
  return os.environ.get("EPL_TRIP_REPORT_PATH", "").strip() or DEFAULT_REPORT_PATH


def _f(v, default=0.0) -> float:
  try:
    return float(v)
  except (TypeError, ValueError):
    return float(default)


def _i(v, default=0) -> int:
  try:
    return int(v)
  except (TypeError, ValueError):
    return int(default)


def _short(text: str, limit: int = 16) -> str:
  s = str(text or "").strip()
  return s if len(s) <= limit else s[:limit - 1] + "…"


class TripLayout(Widget):
  def __init__(self, report_path: str | None = None):
    super().__init__()
    self._report_path = report_path or _default_path()
    self._report = None
    self._loaded_at = 0.0
    self._font_medium = gui_app.font(FontWeight.MEDIUM)
    self._font_bold = gui_app.font(FontWeight.BOLD)
    self._load(force=True)

  # ------------------------------------------------------------------ 数据
  def show_event(self):
    super().show_event()
    self._load(force=True)

  def _load(self, force: bool = False):
    now = time.monotonic()
    if not force and now - self._loaded_at < REFRESH_INTERVAL:
      return
    self._loaded_at = now
    try:
      with open(self._report_path, encoding="utf-8") as f:
        obj = json.load(f)
      if isinstance(obj, dict):
        self._report = obj
      else:
        self._report = None
    except Exception:
      self._report = None

  # ------------------------------------------------------------------ 基础绘制
  def _text(self, text, x, y, size, color, bold=False):
    font = self._font_bold if bold else self._font_medium
    rl.draw_text_ex(font, str(text), rl.Vector2(round(x), round(y)), int(size), 0, color)

  def _text_w(self, text, size, bold=False):
    font = self._font_bold if bold else self._font_medium
    return float(measure_text_cached(font, str(text), int(size)).x)

  def _text_right(self, text, right_x, y, size, color, bold=False):
    self._text(text, right_x - self._text_w(text, size, bold), y, size, color, bold)

  def _text_center(self, text, center_x, y, size, color, bold=False):
    self._text(text, center_x - self._text_w(text, size, bold) / 2.0, y, size, color, bold)

  def _card(self, rect, radius=0.07):
    rl.draw_rectangle_rounded(rect, radius, 16, CARD_BG)
    # 细描边：略缩一圈叠一层半透明边，视觉接近截图里的细线卡片
    rl.draw_rectangle_rounded_lines_ex(rect, radius, 16, 1.0, CARD_BORDER)

  def _bar(self, rect, frac, color, track_color=TRACK, radius=0.5):
    rl.draw_rectangle_rounded(rect, radius, 10, track_color)
    f = max(0.0, min(1.0, _f(frac)))
    if f > 0.0 and rect.width > 0:
      w = max(3.0, rect.width * f)
      rl.draw_rectangle_rounded(
        rl.Rectangle(rect.x, rect.y, min(w, rect.width), rect.height), radius, 10, color)

  def _line(self, x1, y1, x2, y2, color, thick=3):
    w = max(1, int(thick))
    for dy in range(-(w // 2), w // 2 + 1):
      rl.draw_line(rl.Vector2(round(x1), round(y1 + dy)),
                   rl.Vector2(round(x2), round(y2 + dy)), color)

  def _dot(self, x, y, radius, color):
    rl.draw_circle_v(rl.Vector2(round(x), round(y)), float(radius), color)

  def _pill(self, text, right_x, y, size, fg, bg=None):
    w = self._text_w(text, size) + 26
    h = size + 14
    rect = rl.Rectangle(right_x - w, y, w, h)
    rl.draw_rectangle_rounded(rect, 0.5, 12, bg or rl.Color(255, 255, 255, 18))
    self._text(text, rect.x + 13, rect.y + (h - size) / 2 - 2, size, fg)
    return rect

  # ------------------------------------------------------------------ 心跳/上传
  def _upload_state(self, now_ts):
    up = (self._report or {}).get("upload") or {}
    hb_ok = bool(up.get("heartbeat_ok"))
    last_hb = _i(up.get("last_heartbeat"), 0)
    msg = str(up.get("heartbeat_message") or "").strip()
    if hb_ok and last_hb > 0:
      age = max(0, int(now_ts) - last_hb)
      if age <= HEARTBEAT_FRESH_S:
        hb_text, hb_color = "心跳正常", GREEN
        hb_detail = f"心跳正常 · {age if age < 120 else str(age // 60) + ' min'} 前"
      else:
        hb_text, hb_color = "心跳超时", AMBER
        hb_detail = f"心跳超时 · {age // 60} min 前"
    else:
      hb_text, hb_color = "心跳异常", RED
      hb_detail = ("心跳异常：" + _short(msg, 20)) if msg else "心跳异常"
    pending = _i(up.get("pending_count"), 0)
    if pending > 0:
      up_text, up_color = f"待补传 {pending} 条", AMBER
    elif up.get("last_upload_ok"):
      up_text, up_color = "行程已同步", GREEN
    elif up.get("last_upload_error"):
      up_text, up_color = "上报失败：" + _short(up.get("last_upload_error"), 14), RED
    else:
      up_text, up_color = "暂无待上传", TEXT_SUB
    return {
      "hb_text": hb_text, "hb_color": hb_color, "hb_detail": hb_detail,
      "pending": pending, "up_text": up_text, "up_color": up_color,
    }

  # ------------------------------------------------------------------ 主渲染
  def _render(self, rect):
    self._load()
    rep = self._report
    now_ts = time.time()
    up = self._upload_state(now_ts)

    # Header
    self._text("行程报表", rect.x + 4, rect.y - 2, 38, TEXT, bold=True)
    self._text("本机行程统计 · 自动上报开去哪", rect.x + 6, rect.y + 40, 17, TEXT_SUB)

    # 右侧状态胶囊：设备号 / 心跳 / 待补传
    right = rect.x + rect.width - 4
    did = str((rep or {}).get("device_id") or "")
    if did:
      dev_text = "设备 " + (did[-8:] if len(did) > 8 else did)
      pill = self._pill(dev_text, right, rect.y + 2, 16, TEXT_SUB)
      right = pill.x - 10
    if up["pending"] > 0:
      pill = self._pill(up["up_text"], right, rect.y + 2, 16, up["up_color"],
                        rl.Color(255, 170, 60, 34))
      right = pill.x - 10
    pill = self._pill(up["hb_text"], right, rect.y + 2, 16, up["hb_color"],
                      rl.Color(255, 255, 255, 18))
    self._dot(pill.x + 10, pill.y + pill.height / 2, 4, up["hb_color"])

    if not rep or not rep.get("has_data"):
      self._render_empty(rect, up, now_ts)
      return

    trip = rep.get("trip") or {}
    daily = rep.get("daily") or {}
    lifetime = rep.get("lifetime") or {}

    x = rect.x
    y = rect.y + 68
    w = rect.width
    h = max(520.0, rect.height - 68)
    gap = 14

    h1 = round(h * 0.185)
    h2 = round(h * 0.105)
    h3 = round(h * 0.242)
    h4 = max(220.0, h - h1 - h2 - h3 - gap * 3)

    # Row 1: 本次里程 + 7 日趋势
    w1a = round((w - gap) * 0.56)
    w1b = w - gap - w1a
    self._render_summary(rl.Rectangle(x, y, w1a, h1), trip)
    self._render_trend(rl.Rectangle(x + w1a + gap, y, w1b, h1), daily)
    y += h1 + gap

    # Row 2: 6 个指标卡
    tile_gap = 12
    tw = (w - tile_gap * 5) / 6.0
    tiles = [
      ("总时长", f"{_i(trip.get('total_duration'), 0)} min", TEXT),
      ("OP 时长", f"{_i(trip.get('op_duration'), 0)} min", GREEN),
      ("场景次数", f"{_i(trip.get('scene_total'), 0)} 次", TEXT),
      ("连续 OP 时长", f"{_i(trip.get('continuous_op_duration'), 0)} min", TEXT),
      ("最高车速", f"{_f(trip.get('max_speed')):.1f} km/h", TEXT),
      ("平均车速", f"{_f(trip.get('avg_speed')):.1f} km/h", TEXT),
    ]
    for idx, (label, value, color) in enumerate(tiles):
      r = rl.Rectangle(x + idx * (tw + tile_gap), y, tw, h2)
      self._card(r)
      self._text(label, r.x + 16, r.y + 14, 16, TEXT_SUB)
      self._text(value, r.x + 16, r.y + 44, 28, color, bold=True)
    y += h2 + gap

    # Row 3: 性能监控
    self._render_perf(rl.Rectangle(x, y, w, h3), trip.get("performance") or {})
    y += h3 + gap

    # Row 4: 场景统计 + 综合评分/上传状态
    w4a = round((w - gap) * 0.60)
    w4b = w - gap - w4a
    self._render_scenes(rl.Rectangle(x, y, w4a, h4), trip)
    self._render_score(rl.Rectangle(x + w4a + gap, y, w4b, h4), rep, trip, daily, lifetime, up)

  def _render_empty(self, rect, up, now_ts):
    y = rect.y + 80
    card = rl.Rectangle(rect.x, y, rect.width, max(300.0, rect.height - 100))
    self._card(card, 0.05)
    cx = card.x + card.width / 2
    self._text_center("暂无行程数据", cx, card.y + card.height * 0.32, 42, TEXT, bold=True)
    self._text_center("完成一次驾驶后自动生成本机行程报表，并同步到开去哪",
                      cx, card.y + card.height * 0.32 + 62, 22, TEXT_SUB)
    self._text_center(up["hb_detail"], cx, card.y + card.height * 0.32 + 112, 20, up["hb_color"])
    self._text_center("数据仅保存在本机，不获取排行榜", cx, card.y + card.height * 0.32 + 148, 18, TEXT_DIM)

  def _render_summary(self, rect, trip):
    self._card(rect)
    active = bool(trip.get("active"))
    label = "当前行程里程" if active else "本次里程"
    self._text(label, rect.x + 24, rect.y + 18, 19, TEXT_SUB)
    if active:
      pill_w = self._text_w("行程中", 15) + 24
      pill = rl.Rectangle(rect.x + 24 + self._text_w(label, 19) + 16, rect.y + 16, pill_w, 28)
      rl.draw_rectangle_rounded(pill, 0.5, 10, GREEN_FAINT)
      self._text("行程中", pill.x + 12, pill.y + 4, 15, GREEN)

    total = _f(trip.get("total_distance"))
    num = f"{total:.2f}"
    self._text(num, rect.x + 24, rect.y + 42, 66, TEXT, bold=True)
    num_w = self._text_w(num, 66, bold=True)
    self._text("km", rect.x + 30 + num_w, rect.y + 82, 24, TEXT_SUB)

    dur = _i(trip.get("total_duration"), 0)
    avg = _f(trip.get("avg_speed"))
    self._text(f"{dur} min · 平均 {avg:.1f} km/h", rect.x + 26, rect.y + 124, 22, TEXT_SUB)

    # 右侧 OP 使用率
    pct = max(0.0, min(100.0, _f(trip.get("op_usage_pct"))))
    right_x = rect.x + rect.width - 24
    self._text_right(f"{pct:.1f}%", right_x, rect.y + 38, 46, GREEN, bold=True)
    self._text_right("OP 使用率", right_x, rect.y + 94, 18, TEXT_SUB)

    # 底部 OP/人工 里程条
    bar_x = rect.x + 24
    bar_w = rect.width - 48
    lab_y = rect.y + rect.height - 48
    op_km = _f(trip.get("op_distance"))
    manual = _f(trip.get("manual_distance"))
    self._text(f"OP 里程 {op_km:.1f} km", bar_x, lab_y, 16, TEXT_SUB)
    self._text_right(f"人工 {manual:.1f} km", bar_x + bar_w, lab_y, 16, TEXT_SUB)
    self._bar(rl.Rectangle(bar_x, lab_y + 26, bar_w, 11), pct / 100.0, GREEN, TRACK, 0.5)

  def _render_trend(self, rect, daily):
    self._card(rect)
    self._text("日度里程趋势", rect.x + 22, rect.y + 16, 22, TEXT, bold=True)
    self._text_right("虚线为平均", rect.x + rect.width - 20, rect.y + 21, 15, TEXT_DIM)

    rows = daily.get("daily") or []
    if not isinstance(rows, list) or not rows:
      self._text_center("暂无近 7 日数据", rect.x + rect.width / 2, rect.y + rect.height / 2, 18, TEXT_SUB)
      return
    vals = [max(0.0, _f(r.get("distance"))) for r in rows if isinstance(r, dict)]
    dates = [str(r.get("date") or "") for r in rows if isinstance(r, dict)]
    if not vals:
      return
    dmax = max(vals)
    avg = _f(daily.get("daily_avg"))
    scale_max = max(dmax * 1.12, avg * 1.2, 1.0)

    left = rect.x + 24
    right = rect.x + rect.width - 22
    top = rect.y + 58
    bottom = rect.y + rect.height - 34
    chart_h = max(20.0, bottom - top)
    n = len(vals)
    step = (right - left) / max(1, n - 1)

    def py(v):
      return bottom - min(1.0, max(0.0, v / scale_max)) * chart_h

    # 平均虚线
    if avg > 0:
      ya = py(avg)
      dash = 9
      xx = left
      while xx < right:
        x2 = min(xx + dash, right)
        rl.draw_line(rl.Vector2(round(xx), round(ya)), rl.Vector2(round(x2), round(ya)),
                     rl.Color(242, 244, 247, 120))
        xx += dash + 7
      self._text(f"平均 {avg:.1f}", left + 4, max(top - 4, ya - 20), 14, TEXT_DIM)

    pts = [(left + i * step, py(v)) for i, v in enumerate(vals)]
    for i in range(n - 1):
      self._line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], GREEN, 3)
    max_i = max(range(n), key=lambda i: vals[i])
    for i, ((px, pyv), v) in enumerate(zip(pts, vals)):
      is_max = i == max_i and v > 0
      self._dot(px, pyv, 6 if is_max else 4.5, GREEN if is_max else rl.Color(46, 230, 91, 210))
      if is_max:
        self._text_center(f"最高 {v:.1f}", px, max(top - 6, pyv - 28), 14, GREEN)
      elif v > 0 and v == min(vals) and i != max_i:
        self._text_center(f"最低 {v:.1f}", px, min(bottom - 18, pyv + 10), 13, TEXT_DIM)
      if i < len(dates):
        self._text_center(dates[i], px, bottom + 8, 13, TEXT_SUB)

  def _render_perf(self, rect, perf):
    self._card(rect)
    self._text("性能监控", rect.x + 22, rect.y + 16, 22, TEXT, bold=True)
    self._text_right("最低 / 平均 / 最高", rect.x + rect.width - 20, rect.y + 21, 15, TEXT_DIM)

    metrics = [
      ("电池温度", "°C", "temperature", 100.0),
      ("CPU 温度", "°C", "cpu_temperature", 100.0),
      ("CPU 占用率", "%", "cpu_usage", 120.0),
      ("内存占用率", "%", "memory_usage", 100.0),
    ]
    pad_x = 22
    gap_x = 28
    top = rect.y + 56
    cell_w = (rect.width - pad_x * 2 - gap_x) / 2.0
    cell_h = (rect.height - 56 - 16) / 2.0
    for i, (label, unit, key, domain) in enumerate(metrics):
      col, row = i % 2, i // 2
      x = rect.x + pad_x + col * (cell_w + gap_x)
      y = top + row * cell_h
      item = perf.get(key) or {}
      mn, av, mx = _f(item.get("min")), _f(item.get("avg")), _f(item.get("max"))
      has = max(abs(mn), abs(av), abs(mx)) > 0.05
      self._text(label, x, y, 17, TEXT_SUB)
      value_text = f"{mn:.1f} / {av:.1f} / {mx:.1f} {unit}" if has else "—"
      self._text_right(value_text, x + cell_w, y - 1, 18, TEXT if has else TEXT_DIM, bold=has)

      bar = rl.Rectangle(x, y + 34, cell_w, 10)
      rl.draw_rectangle_rounded(bar, 0.5, 10, TRACK)
      if has:
        lo = max(0.0, min(1.0, mn / domain))
        hi = max(lo, min(1.0, mx / domain))
        seg = rl.Rectangle(bar.x + lo * bar.width, bar.y,
                           max(4.0, (hi - lo) * bar.width), bar.height)
        rl.draw_rectangle_rounded(seg, 0.5, 10, GREEN_SOFT)
        mx_x = bar.x + max(0.02, min(0.98, av / domain)) * bar.width
        rl.draw_rectangle_rounded(
          rl.Rectangle(mx_x - 2, bar.y - 5, 4, bar.height + 10), 0.5, 8, GREEN)

  def _render_scenes(self, rect, trip):
    self._card(rect)
    counts = trip.get("counts") or {}
    total = _i(trip.get("scene_total"), 0)
    self._text("本次场景统计", rect.x + 22, rect.y + 16, 22, TEXT, bold=True)
    self._text_right(f"{len(SCENE_ROWS)} 项 · 共 {total} 次",
                     rect.x + rect.width - 20, rect.y + 21, 15, TEXT_DIM)

    vals = [max(0, _i(counts.get(k), 0)) for k, _, _ in SCENE_ROWS]
    max_v = max(1, max(vals) if vals else 1)
    pad_x = 22
    gap_x = 26
    top = rect.y + 58
    cell_w = (rect.width - pad_x * 2 - gap_x) / 2.0
    cell_h = max(38.0, (rect.height - 58 - 14) / 4.0)
    for i, (key, label, tone) in enumerate(SCENE_ROWS):
      col, row = i // 4, i % 4
      x = rect.x + pad_x + col * (cell_w + gap_x)
      y = top + row * cell_h
      n = max(0, _i(counts.get(key), 0))
      color = AMBER if tone == "amber" else GREEN
      self._text(label, x, y, 16, TEXT_SUB)
      self._text_right(f"{n} 次", x + cell_w, y - 1, 19, color if n > 0 else TEXT_DIM, bold=n > 0)
      bar_y = y + cell_h - 18
      bar = rl.Rectangle(x, bar_y, cell_w, 8)
      rl.draw_rectangle_rounded(bar, 0.5, 10, TRACK)
      if n > 0:
        frac = max(0.04, min(1.0, n / max_v))
        rl.draw_rectangle_rounded(
          rl.Rectangle(x, bar_y, max(4.0, cell_w * frac), 8), 0.5, 10,
          rl.Color(color.r, color.g, color.b, 185))

  def _render_score(self, rect, rep, trip, daily, lifetime, up):
    self._card(rect)
    self._text("综合体验评分", rect.x + 22, rect.y + 16, 21, TEXT, bold=True)
    score = max(0, min(100, _i(trip.get("score"), 0)))
    grade = str(trip.get("grade") or "—")
    grade_color = GREEN if score >= 85 else (AMBER if score >= 60 else RED)
    pill_w = self._text_w(grade, 17) + 28
    pill = rl.Rectangle(rect.x + rect.width - 20 - pill_w, rect.y + 14, pill_w, 30)
    rl.draw_rectangle_rounded(pill, 0.5, 10, rl.Color(grade_color.r, grade_color.g, grade_color.b, 34))
    self._text(grade, pill.x + 14, pill.y + 5, 17, grade_color, bold=True)

    self._text(str(score), rect.x + 24, rect.y + 48, 88, grade_color, bold=True)
    sw = self._text_w(str(score), 88, bold=True)
    self._text(grade, rect.x + 34 + sw, rect.y + 80, 30, TEXT, bold=True)
    self._text("本次行程各项指标综合计算", rect.x + 34 + sw, rect.y + 120, 14, TEXT_SUB)

    # 5 段评分条
    seg_y = rect.y + 164
    seg_w = 30
    seg_gap = 7
    filled = max(1, min(5, int(round(score / 20.0)))) if score > 0 else 0
    for i in range(5):
      color = grade_color if i < filled else TRACK
      rl.draw_rectangle_rounded(
        rl.Rectangle(rect.x + 24 + i * (seg_w + seg_gap), seg_y, seg_w, 7), 0.5, 8, color)

    rl.draw_line(rl.Vector2(rect.x + 22, seg_y + 24), rl.Vector2(rect.x + rect.width - 22, seg_y + 24),
                 DIVIDER)

    # 本机累计 / 今日
    today = _f(daily.get("today_distance"))
    total_km = _f(lifetime.get("total_distance"))
    trips = _i(lifetime.get("trip_count"), 0)
    info_y = seg_y + 38
    self._text(f"今日 {today:.2f} km · 累计 {trips} 次 / {total_km:.1f} km",
               rect.x + 22, info_y, 15, TEXT_SUB)

    def _status_line(icon_color, text, y):
      self._dot(rect.x + 29, y + 10, 4, icon_color)
      self._text(text, rect.x + 42, y, 15, icon_color)

    _status_line(up["hb_color"], up["hb_detail"], info_y + 32)
    _status_line(up["up_color"], up["up_text"], info_y + 60)

    mode = "本机仅统计本设备" if not (self._report or {}).get("upload", {}).get("pending_count") else "失败行程已落盘，重启后自动补传"
    self._text(mode, rect.x + 22, rect.y + rect.height - 26, 13, TEXT_DIM)
