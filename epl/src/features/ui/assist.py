"""EasyPilot 设置 →「辅助」面板。

为什么值得单独做一个 panel 而不是塞进 Toggles：这里的每一项都互相有依赖
（MADS 关了，横向独立和刹车策略就没意义；打灯变道停了，等待时长也没意义），
而且有两个"重启才生效"的坑要写清楚，混在通用开关里没人看得懂。

数据源全部是 Params，不引入新的 IPC；界面只负责读写参数，真正的行为在
controlsd / safety 里。
"""

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray（这里只用到 Rectangle）
  import pyray as rl

from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import (
  ItemAction, ListItem, button_item, multiple_button_item, text_item, toggle_item,
)
from openpilot.system.ui.widgets.button import Button, ButtonStyle
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.ui.ui_state import ui_state

try:
  from openpilot.common.qrcode import make_texture
except Exception:                                  # 没有 qrcode 模块的树/桩环境：只显示文字地址
  make_texture = None

# 与 controlsd 侧读的枚举保持一致（0 保持 / 1 暂停 / 2 退出）
BRAKE_MODE_KEYS = (0, 1, 2)
BRAKE_MODE_LABELS = (tr_noop("保持"), tr_noop("暂停"), tr_noop("退出"))

DELAY_MS = (0, 500, 1000, 2000, 3000)
DELAY_LABELS = ("0", "0.5s", "1s", "2s", "3s")

BLINDSPOT_WAIT_MS = (0, 500, 1000, 2000)
BLINDSPOT_WAIT_LABELS = ("0", "0.5s", "1s", "2s")

ACC_SHORT_PRESETS = (1, 2, 5, 10)
ACC_LONG_PRESETS = (5, 10, 20, 30)
PROFILE_LABELS = ("关", "标准", "强")
CURVE_SPEED_LABELS = ("关", "50%", "75%", "100%", "125%")
CURVE_SPEED_OPTIONS = (0, 50, 75, 100, 125)
LANE_OFFSET_MIN = -20
LANE_OFFSET_MAX = 20
LANE_OFFSET_STEP = 5

DESC = {
  "Mads": tr_noop("MADS 接管横向：ACC 激活时由 openpilot 决定方向盘，而不是简单地跟随原车状态。"
                  "关闭时行为与官方 openpilot 完全一致。"),
  "MadsLatOnly": tr_noop("允许 ACC 关闭后继续保持横向。需要重新上电生效（安全层的开关只在启动时下发）。"
                         "关闭时 ACC 一退出，方向盘立刻回到原车。"),
  "MadsMainCruise": tr_noop("用原车巡航 Main 键开关 MADS：按下 Main 键即请求横向辅助，关闭 Main 键结束 MADS。"
                            "唐 DM-i 没有独立 LKAS 键，需要此项来手动开关；关闭时沿用原有逻辑。"),
  "MadsUEM": tr_noop("统一激活模式：开启巡航时同时接管横向与纵向；之后取消巡航，横向仍保持接管，"
                     "直到关闭 Main 巡航或松开 MADS 才退出。"),
  "Brake": tr_noop("踩刹车时的横向策略：保持 = 继续扶着方向；暂停 = 暂时松开，松刹车后恢复；退出 = 结束本次 MADS。"),
  "Alc": tr_noop("打灯自动变道：打转向灯后等待设定时间，条件满足时自动并入相邻车道。"
                 "一次打灯最多变一条道。"),
  "AlcDelay": tr_noop("打完灯到开始变道之间的等待时间。0 表示与原车行为完全一致。"),
  "AlcEdge": tr_noop("变道道路边缘检测：模型识别到目标侧道路边缘离本车不足一条车道时，不自动变道"
                     "（边缘消失后需重新等满等待时间）。关闭时不做边缘检查。"),
  "AlcBlindspotWait": tr_noop("盲区有车时不取消变道，只等待；盲区清空后再稳定这段时间才开始变道。"
                              "0 表示盲区一清空就立刻开始。"),
  "PauseLat": tr_noop("打转向灯时暂停横向控制（车道保持）：打灯期间松开方向盘控制，回灯后恢复。"
                      "与「打灯自动变道」互斥——开启自动变道时本项自动失效。"),
  "Log": tr_noop("记录功能日志（MADS 状态、变道事件、固件是否放行横向），用于事后分析。"
                 "只有车速和状态位，没有图像、位置或录音。"),
  "Upload": tr_noop("把已记录但还没上传的日志立刻推送一次。服务器地址在 EplLogUploadUrl 参数里配置。"),
  "Collector": tr_noop("数据采集器：把可回放的行车数据（rlog/qlog，不含视频）、启动与运行日志、功能日志"
                       "复制到一个独立目录，并开一个只读网页供导出。开启后下方显示访问地址与二维码；"
                       "关闭后停止采集并关掉网页，已采到的数据保留。"),
  "Calib": tr_noop("原地标定：按提示在原地打方向盘、踩油门/刹车、按按键、打转向灯，记录转向角、扭矩、"
                   "踏板与按键信号，用于标定参考。标定过程必须挂 P 挡且车辆静止；"
                   "导出与手机动画提示复用数据采集器的网页（需打开数据采集器）。"),
  "LaneOffset": tr_noop("在车道内整体偏移本车位置：正值向左、负值向右，步进 5 cm，范围 ±20 cm。"
                        "0 表示完全居中（与官方一致）。"),
  "AccStep": tr_noop("自定义 ACC 速度步进：开启后短按 / 长按巡航加减键使用自定义步进值，"
                     "关闭时与官方一致（短按 1、长按 5 km/h）。"),
  "AccShort": tr_noop("短按一次 ACC 加/减速键的步进（km/h）。"),
  "AccLong": tr_noop("长按一次 ACC 加/减速键的步进（km/h，按 0.5 秒触发）。"),
  "StartAccel": tr_noop("起步提速：从静止起步时的加速度档位（关 / 标准 / 强，对应原标定的"
                        " 1.0 / 1.25 / 1.5 倍）。只在 openpilot 纵向接管时生效；关闭时与官方一致。"
                        "档位为起点值，以实车舒适性为准。"),
  "StopAccel": tr_noop("拟人停车：跟停最后阶段的减速度档位（关 / 标准 / 强，对应原标定的"
                       " 1.0 / 0.8 / 0.6 倍，越强越柔和）。只在 openpilot 纵向接管时生效；"
                       "关闭时与官方一致。档位为起点值，以实车舒适性为准。"),
  "CurveCenter": tr_noop("弯道居中增强：弯道里加大横向控制反馈权重（关 / 标准 / 强，"
                         "反馈项 ×1.0 / 1.25 / 1.5，按曲率从 R500m 起渐变到 R100m 满增益）。"
                         "直道与关闭时完全不变；只改 openpilot 横向输出，不写 CAN。"),
  "CurveSpeed": tr_noop("弯道减速倍数：按参考横向加速度 2.5 m/s² 计算弯道限速，再乘以倍数"
                        "（关 / 50% / 75% / 100% / 125%），巡航设定速度取「设定值 与 弯道限速」"
                        "的较小值。关闭时不限制；直道曲率很小时不触发。"),
  "Dec": tr_noop("车速控制模式动态切换（DEC）：仅在「实验模式」已开启且 openpilot 纵向控制生效时起作用。"
                 "按模型轨迹预测的减速/停车需求、前车置信度与车速，在 ACC（平稳跟车）与 "
                 "Experimental（端到端纵向）之间自动切换，带 10 帧最短保持与滞回防抖。"
                 "关闭时完全保持官方行为。"),
  "EnforceTorque": tr_noop("强制扭矩横向控制：开启后让默认 PID 横向的 BYD 车型改用扭矩横向"
                           "（使用该车型已有的扭矩标定数据）。唐 DM-i 本身就是扭矩横向，开关对其无增量。"
                           "默认关闭；缺少扭矩标定的车型会保持原 PID。修改后需重启 card / 车机生效。"),
  "TorqueCustom": tr_noop("自定义参数：打开扭矩横向子页，包含 Self-Tune 自学习、宽松设置、"
                          "启用手动自定义调参（横向加速度系数与摩擦系数）。对应 C3 的 "
                          "Customize Params；全部默认关闭，关闭时保持官方行为。"),
}


class _StepAction(ItemAction):
  """紧凑的 - 值 + 步进器（车道内偏移用），不依赖图标字体。"""

  BUTTON_W = 90
  BUTTON_H = 84
  VALUE_W = 150
  GAP = 10

  def __init__(self, value_fn, on_minus, on_plus):
    super().__init__(width=self.BUTTON_W * 2 + self.VALUE_W + self.GAP * 2, enabled=True)
    self._value_fn = value_fn
    self._on_minus = on_minus
    self._on_plus = on_plus
    self._minus = Button("-", button_style=ButtonStyle.LIST_ACTION, text_padding=0, click_callback=on_minus)
    self._plus = Button("+", button_style=ButtonStyle.LIST_ACTION, text_padding=0, click_callback=on_plus)

  def _rects(self, rect):
    y = rect.y + (rect.height - self.BUTTON_H) / 2
    left = rl.Rectangle(rect.x, y, self.BUTTON_W, self.BUTTON_H)
    value = rl.Rectangle(rect.x + self.BUTTON_W + self.GAP, y, self.VALUE_W, self.BUTTON_H)
    right = rl.Rectangle(rect.x + self.BUTTON_W + self.GAP + self.VALUE_W + self.GAP, y,
                         self.BUTTON_W, self.BUTTON_H)
    return left, value, right

  def _render(self, rect):
    left, value, right = self._rects(rect)
    self._minus.render(left)
    self._plus.render(right)
    from openpilot.system.ui.lib.text_measure import measure_text_cached
    from openpilot.system.ui.lib.application import gui_app, FontWeight
    font = gui_app.font(FontWeight.MEDIUM)
    text = self._value_fn()
    size = measure_text_cached(font, text, 44)
    rl.draw_text_ex(font, text,
                    rl.Vector2(value.x + (value.width - size.x) / 2,
                               value.y + (value.height - size.y) / 2),
                    44, 0, rl.Color(242, 244, 247, 255))
    return None


class _CollectorQR(Widget):
  """采集器访问地址的二维码；采集器关闭时整行隐藏。"""

  SIZE = 280

  def __init__(self, url_fn):
    super().__init__()
    self._url_fn = url_fn
    self._url = ""
    self._texture = None
    # 占位高度在 init 时定好：Scroller 排布读的就是 item.rect.height
    self.set_rect(rl.Rectangle(0, 0, 900, self.SIZE + 40))
    self.set_visible(False)

  def set_parent_rect(self, parent_rect) -> None:
    super().set_parent_rect(parent_rect)
    self._rect.width = parent_rect.width

  def _update_state(self) -> None:
    if not self.is_visible:
      return
    url = self._url_fn()
    if url == self._url and (self._texture is not None or not url):
      return
    self._url = url
    if self._texture is not None and getattr(self._texture, "id", 0) != 0:
      try:
        rl.unload_texture(self._texture)
      except Exception:
        pass
    self._texture = None
    if url and make_texture is not None:
      try:
        self._texture = make_texture(url, inverted=True)   # 深色底：白码
      except Exception:
        self._texture = None

  def _render(self, rect) -> None:
    if self._texture is None:
      return
    scale = self.SIZE / float(self._texture.height)
    x = rect.x + (rect.width - self._texture.width * scale) / 2
    rl.draw_texture_ex(self._texture, rl.Vector2(round(x), round(rect.y)), 0.0, scale, rl.WHITE)

  def __del__(self):
    tex = getattr(self, "_texture", None)
    if tex is not None and getattr(tex, "id", 0) != 0:
      try:
        rl.unload_texture(tex)
      except Exception:
        pass


class AssistLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._frame = 0

    self._mads = toggle_item(lambda: tr("MADS 横向独立"), lambda: tr(DESC["Mads"]),
                             self._params.get_bool("Mads"), callback=self._on_mads, icon="chffr_wheel.png")

    self._mads_main = toggle_item(
      lambda: tr("巡航 Main 键开关"), lambda: tr(DESC["MadsMainCruise"]),
      self._params.get_bool("MadsMainCruiseAllowed"),
      callback=self._on_mads_main, icon="speed_limit.png")

    self._mads_uem = toggle_item(
      lambda: tr("统一激活模式 (UEM)"), lambda: tr(DESC["MadsUEM"]),
      self._params.get_bool("MadsUnifiedEngagementMode"),
      callback=self._on_mads_uem, icon="experimental_white.png")

    self._mads_lat_only = toggle_item(
      lambda: tr("ACC 关闭后保持横向"), lambda: tr(DESC["MadsLatOnly"]),
      self._params.get_bool("MadsLatOnly"), callback=self._on_mads_lat_only, icon="warning.png")

    self._brake = multiple_button_item(
      lambda: tr("踩刹车时"), lambda: tr(DESC["Brake"]),
      buttons=[lambda: tr(x) for x in BRAKE_MODE_LABELS], button_width=210,
      callback=self._on_brake_mode, selected_index=self._int_param("MadsSteeringModeOnBrake") % 3,
      icon="disengage_on_accelerator.png")

    self._alc = toggle_item(lambda: tr("打灯自动变道"), lambda: tr(DESC["Alc"]),
                            self._params.get_bool("AutoLaneChangeEnabled"),
                            callback=self._on_alc, icon="experimental_white.png")

    self._alc_delay = multiple_button_item(
      lambda: tr("变道等待"), lambda: tr(DESC["AlcDelay"]),
      buttons=[lambda s=s: s for s in DELAY_LABELS], button_width=150,
      callback=self._on_alc_delay, selected_index=self._delay_index(), icon="speed_limit.png")

    self._alc_edge = toggle_item(
      lambda: tr("变道道路边缘检测"), lambda: tr(DESC["AlcEdge"]),
      self._params.get_bool("AutoLaneChangeRoadEdgeCheck"),
      callback=self._on_alc_edge, icon="warning.png")

    self._alc_bs_wait = multiple_button_item(
      lambda: tr("盲区清空后等待"), lambda: tr(DESC["AlcBlindspotWait"]),
      buttons=[lambda s=s: s for s in BLINDSPOT_WAIT_LABELS], button_width=150,
      callback=self._on_alc_bs_wait, selected_index=self._blindspot_wait_index(),
      icon="speed_limit.png")

    self._pause_lat = toggle_item(
      lambda: tr("打灯暂停横向"), lambda: tr(DESC["PauseLat"]),
      self._params.get_bool("EplPauseLatOnBlinker"),
      callback=self._on_pause_lat, icon="chffr_wheel.png")

    self._lane_offset = ListItem(
      title=lambda: tr("车道内偏移"), description=lambda: tr(DESC["LaneOffset"]),
      icon="chffr_wheel.png",
      action_item=_StepAction(self._lane_offset_text, self._on_lane_minus, self._on_lane_plus))

    self._acc_step = toggle_item(
      lambda: tr("自定义 ACC 速度步进"), lambda: tr(DESC["AccStep"]),
      self._params.get_bool("EplAccSpeedStepEnabled"),
      callback=self._on_acc_step, icon="speed_limit.png")
    self._acc_short = multiple_button_item(
      lambda: tr("ACC 短按步进"), lambda: tr(DESC["AccShort"]),
      buttons=[f"{v}" for v in ACC_SHORT_PRESETS], button_width=110,
      callback=self._on_acc_short, selected_index=0, icon="speed_limit.png")
    self._acc_long = multiple_button_item(
      lambda: tr("ACC 长按步进"), lambda: tr(DESC["AccLong"]),
      buttons=[f"{v}" for v in ACC_LONG_PRESETS], button_width=110,
      callback=self._on_acc_long, selected_index=0, icon="speed_limit.png")
    self._start_accel = multiple_button_item(
      lambda: tr("起步提速"), lambda: tr(DESC["StartAccel"]),
      buttons=[lambda s=s: tr(s) for s in PROFILE_LABELS], button_width=110,
      callback=self._on_start_accel, selected_index=0, icon="speed_limit.png")
    self._stop_accel = multiple_button_item(
      lambda: tr("拟人停车"), lambda: tr(DESC["StopAccel"]),
      buttons=[lambda s=s: tr(s) for s in PROFILE_LABELS], button_width=110,
      callback=self._on_stop_accel, selected_index=0, icon="speed_limit.png")
    self._curve_center = multiple_button_item(
      lambda: tr("弯道居中增强"), lambda: tr(DESC["CurveCenter"]),
      buttons=[lambda s=s: tr(s) for s in PROFILE_LABELS], button_width=110,
      callback=self._on_curve_center, selected_index=0, icon="speed_limit.png")
    self._curve_speed = multiple_button_item(
      lambda: tr("弯道减速倍数"), lambda: tr(DESC["CurveSpeed"]),
      buttons=[lambda s=s: tr(s) for s in CURVE_SPEED_LABELS], button_width=110,
      callback=self._on_curve_speed, selected_index=0, icon="speed_limit.png")
    self._dec = toggle_item(
      lambda: tr("动态实验模式 (DEC)"), lambda: tr(DESC["Dec"]),
      self._params.get_bool("EplDynamicExperimentalControl"),
      callback=self._on_dec, icon="experimental_white.png")
    self._enforce_torque = toggle_item(
      lambda: tr("强制扭矩横向控制"), lambda: tr(DESC["EnforceTorque"]),
      self._params.get_bool("EnforceTorqueControl"),
      callback=self._on_enforce_torque, icon="chffr_wheel.png")
    self._torque_custom = button_item(
      lambda: tr("自定义参数"), lambda: tr("打开"),
      lambda: tr(DESC["TorqueCustom"]), callback=self._open_torque_tuning)

    self._log = toggle_item(lambda: tr("功能日志"), lambda: tr(DESC["Log"]),
                            self._params.get_bool("EplLogEnabled"),
                            callback=self._on_log, icon="monitoring.png")

    self._upload = button_item(lambda: tr("日志上传"), lambda: tr("立即上传"),
                               lambda: tr(DESC["Upload"]), callback=self._on_upload)

    # 标题用 callable，每次重绘都会取最新值；真正的计数只在 _refresh 里算
    self._status_text = ""
    self._status = text_item(tr("日志状态"), lambda: self._status_text or tr("暂无待上传日志"))

    self._collector = toggle_item(lambda: tr("数据采集器"), lambda: tr(DESC["Collector"]),
                                  self._params.get_bool("EplCollectorEnabled"),
                                  callback=self._on_collector, icon="wifi_uploading.png")
    self._collector_url = text_item(tr("采集器地址"), lambda: self._collector_url_text())
    self._collector_size = text_item(tr("已采集"), lambda: self._collector_size_text())
    self._collector_qr = _CollectorQR(self._collector_url_text)

    # 原地标定：按钮文字随状态在「开始标定 / 停止标定」之间切换；步骤与结果都从 Params 读
    self._calib = button_item(lambda: tr("原地标定"), lambda: self._calib_button_text(),
                              lambda: tr(DESC["Calib"]), callback=self._on_calib)
    self._calib_step = text_item(tr("标定步骤"), lambda: self._calib_step_text())
    self._calib_summary = text_item(tr("标定结果"), lambda: self._calib_summary_text())
    self._calib_url = text_item(tr("标定动画"), lambda: self._calib_url_text())

    self._scroller = Scroller([self._mads, self._mads_main, self._mads_uem, self._mads_lat_only,
                               self._brake, self._alc,
                               self._alc_delay, self._alc_edge, self._alc_bs_wait,
                               self._pause_lat, self._lane_offset,
                               self._acc_step, self._acc_short, self._acc_long,
                               self._start_accel, self._stop_accel,
                               self._curve_center, self._curve_speed, self._dec,
                               self._enforce_torque, self._torque_custom,
                               self._log, self._upload, self._status,
                               self._collector, self._collector_url, self._collector_size,
                               self._collector_qr,
                               self._calib, self._calib_step, self._calib_summary, self._calib_url],
                              line_separator=True, spacing=0)
    self._refresh()

  # ------------------------------------------------------------ 参数读写

  def _int_param(self, key: str, default: int = 0) -> int:
    try:
      v = self._params.get(key)
      return default if v is None else int(v.decode("utf-8") if isinstance(v, bytes) else v)
    except Exception:
      return default

  def _str_param(self, key: str, default: str = "") -> str:
    try:
      v = self._params.get(key)
    except Exception:
      return default
    if v is None:
      return default
    if isinstance(v, (bytes, bytearray)):
      return v.decode("utf-8", "replace").strip()
    return str(v).strip()

  def _delay_index(self) -> int:
    ms = self._int_param("AutoLaneChangeDelayMs")
    nearest = min(range(len(DELAY_MS)), key=lambda i: abs(DELAY_MS[i] - ms))
    return nearest

  def _blindspot_wait_index(self) -> int:
    ms = self._int_param("AutoLaneChangeBlindspotWaitMs")
    nearest = min(range(len(BLINDSPOT_WAIT_MS)), key=lambda i: abs(BLINDSPOT_WAIT_MS[i] - ms))
    return nearest

  def _lane_offset_cm(self) -> int:
    v = self._int_param("EplLaneOffsetCm", 0)
    return max(LANE_OFFSET_MIN, min(LANE_OFFSET_MAX, v))

  def _lane_offset_text(self) -> str:
    v = self._lane_offset_cm()
    return f"{v:+d} cm" if v else "0 cm"

  def _acc_preset_index(self, value: int, presets: tuple[int, ...]) -> int:
    return min(range(len(presets)), key=lambda i: abs(presets[i] - value))

  def _acc_short_index(self) -> int:
    return self._acc_preset_index(self._int_param("EplAccShortStep", 1), ACC_SHORT_PRESETS)

  def _acc_long_index(self) -> int:
    return self._acc_preset_index(self._int_param("EplAccLongStep", 5), ACC_LONG_PRESETS)

  def _profile_index(self, key: str) -> int:
    v = self._int_param(key, 0)
    return max(0, min(len(PROFILE_LABELS) - 1, v))

  # ------------------------------------------------------------ 刷新

  def _refresh(self) -> None:
    mads = self._params.get_bool("Mads")
    alc = self._params.get_bool("AutoLaneChangeEnabled")
    log = self._params.get_bool("EplLogEnabled")

    self._mads.action_item.set_state(mads)
    self._mads_main.action_item.set_state(self._params.get_bool("MadsMainCruiseAllowed"))
    self._mads_uem.action_item.set_state(self._params.get_bool("MadsUnifiedEngagementMode"))
    self._mads_lat_only.action_item.set_state(self._params.get_bool("MadsLatOnly"))
    self._alc.action_item.set_state(alc)
    self._alc_edge.action_item.set_state(self._params.get_bool("AutoLaneChangeRoadEdgeCheck"))
    self._pause_lat.action_item.set_state(self._params.get_bool("EplPauseLatOnBlinker"))
    self._log.action_item.set_state(log)

    # 依赖关系：上层关掉时把下层置灰，避免"改了没反应"的困惑
    self._mads_main.action_item.set_enabled(mads)
    self._mads_uem.action_item.set_enabled(mads)
    self._mads_lat_only.action_item.set_enabled(mads)
    self._brake.action_item.set_enabled(mads)
    self._alc_delay.action_item.set_enabled(alc)
    self._alc_edge.action_item.set_enabled(alc)
    self._alc_bs_wait.action_item.set_enabled(alc)
    # 打灯暂停横向与打灯自动变道互斥：ALC 开启时置灰
    self._pause_lat.action_item.set_enabled(not alc)

    acc_step = self._params.get_bool("EplAccSpeedStepEnabled")
    self._acc_step.action_item.set_state(acc_step)
    self._acc_short.action_item.set_enabled(acc_step)
    self._acc_long.action_item.set_enabled(acc_step)
    self._acc_short.action_item.set_selected_button(self._acc_short_index())
    self._acc_long.action_item.set_selected_button(self._acc_long_index())
    self._start_accel.action_item.set_selected_button(self._profile_index("EplStartAccelMode"))
    self._stop_accel.action_item.set_selected_button(self._profile_index("EplStopAccelMode"))
    self._curve_center.action_item.set_selected_button(self._profile_index("EplCurveCenteringMode"))
    self._curve_speed.action_item.set_selected_button(
      self._acc_preset_index(self._int_param("EplCurveSpeedFactor", 0), CURVE_SPEED_OPTIONS))
    self._dec.action_item.set_state(self._params.get_bool("EplDynamicExperimentalControl"))
    self._enforce_torque.action_item.set_state(self._params.get_bool("EnforceTorqueControl"))
    self._upload.action_item.set_enabled(log)

    self._brake.action_item.set_selected_button(self._int_param("MadsSteeringModeOnBrake") % 3)
    self._alc_delay.action_item.set_selected_button(self._delay_index())
    self._alc_bs_wait.action_item.set_selected_button(self._blindspot_wait_index())
    self._status_text = self._pending_text() if log else ""

    # 数据采集器：关着就把地址/大小/二维码三行都藏起来，面板保持干净
    collector = self._params.get_bool("EplCollectorEnabled")
    self._collector.action_item.set_state(collector)
    self._collector_url.set_visible(collector)
    self._collector_size.set_visible(collector)
    self._collector_qr.set_visible(collector)

  # ------------------------------------------------------------ 采集器

  def _collector_url_text(self) -> str:
    if not self._params.get_bool("EplCollectorEnabled"):
      return ""
    try:
      from openpilot.selfdrive.controls.lib.epl_collector import collector_url
    except Exception:
      return ""
    port = self._int_param("EplCollectorPort", 27190)
    if not (1024 <= port <= 65535):
      port = 27190
    try:
      return collector_url(port)
    except Exception:
      return ""

  def _collector_size_text(self) -> str:
    if not self._params.get_bool("EplCollectorEnabled"):
      return ""
    try:
      from openpilot.selfdrive.controls.lib.epl_collector import dir_stats
      from openpilot.selfdrive.controls.lib.epl_collectord import default_paths
      st = dir_stats(default_paths()["root"])
    except Exception:
      return ""
    mb = st["bytes"] / (1024.0 * 1024.0)
    return tr("{n} 个文件 / {mb} MB").format(n=st["files"], mb=f"{mb:.1f}")

  # ------------------------------------------------------------ 原地标定

  def _calib_state(self) -> str:
    return self._str_param("EplCalibState", "idle") or "idle"

  def _calib_button_text(self) -> str:
    return tr("停止标定") if self._calib_state() == "running" else tr("开始标定")

  def _calib_step_text(self) -> str:
    state = self._calib_state()
    if state == "running":
      step = self._int_param("EplCalibStep", 0)
      total = self._int_param("EplCalibTotal", 0)
      prompt = self._str_param("EplCalibPrompt")
      return f"{step + 1}/{total}  {prompt}" if total else prompt
    if state == "done":
      return tr("已完成")
    if state == "aborted":
      return tr("已中止：") + (self._str_param("EplCalibError") or tr("未知原因"))
    return tr("未开始")

  def _calib_summary_text(self) -> str:
    return self._str_param("EplCalibSummary") or "—"

  def _calib_url_text(self) -> str:
    url = self._collector_url_text()
    return (url.rstrip("/") + "/calib/") if url else tr("打开数据采集器后可用")

  def _on_calib(self) -> None:
    cmd = "stop" if self._calib_state() == "running" else "start"
    self._params.put("EplCalibCmd", cmd)
    self._params.put("EplCalibRequest", self._int_param("EplCalibRequest") + 1)
    self._refresh()

  def _pending_text(self) -> str:
    try:
      from openpilot.selfdrive.controls.lib.epl_upload import pending_summary
      from openpilot.selfdrive.controls.lib.epl_telemetry import default_root
      s = pending_summary(default_root())
      if not s["files"]:
        return tr("待上传：0 个文件")
      return tr("待上传：{n} 个文件 / {kb} KB").format(n=s["files"], kb=max(1, s["bytes"] // 1024))
    except Exception:
      return ""

  # ------------------------------------------------------------ 回调

  def _on_mads(self, state: bool) -> None:
    self._params.put_bool("Mads", state)
    self._refresh()

  def _on_mads_main(self, state: bool) -> None:
    self._params.put_bool("MadsMainCruiseAllowed", state)
    self._refresh()

  def _on_mads_uem(self, state: bool) -> None:
    self._params.put_bool("MadsUnifiedEngagementMode", state)
    self._refresh()

  def _on_mads_lat_only(self, state: bool) -> None:
    self._params.put_bool("MadsLatOnly", state)
    # 安全层的这个位只在 panda 初始化时下发；提示用户在offroad重开一次
    self._params.put_bool("OnroadCycleRequested", True)
    self._refresh()

  def _on_brake_mode(self, index: int) -> None:
    self._params.put("MadsSteeringModeOnBrake", BRAKE_MODE_KEYS[min(index, len(BRAKE_MODE_KEYS) - 1)])
    self._refresh()

  def _on_alc(self, state: bool) -> None:
    self._params.put_bool("AutoLaneChangeEnabled", state)
    self._refresh()

  def _on_alc_delay(self, index: int) -> None:
    self._params.put("AutoLaneChangeDelayMs", DELAY_MS[min(index, len(DELAY_MS) - 1)])
    self._refresh()

  def _on_alc_edge(self, state: bool) -> None:
    self._params.put_bool("AutoLaneChangeRoadEdgeCheck", state)
    self._refresh()

  def _on_alc_bs_wait(self, index: int) -> None:
    self._params.put("AutoLaneChangeBlindspotWaitMs",
                     BLINDSPOT_WAIT_MS[min(index, len(BLINDSPOT_WAIT_MS) - 1)])
    self._refresh()

  def _on_pause_lat(self, state: bool) -> None:
    self._params.put_bool("EplPauseLatOnBlinker", state)
    self._refresh()

  def _on_lane_minus(self) -> None:
    v = max(LANE_OFFSET_MIN, self._lane_offset_cm() - LANE_OFFSET_STEP)
    self._params.put("EplLaneOffsetCm", v)
    self._refresh()

  def _on_lane_plus(self) -> None:
    v = min(LANE_OFFSET_MAX, self._lane_offset_cm() + LANE_OFFSET_STEP)
    self._params.put("EplLaneOffsetCm", v)
    self._refresh()

  def _on_acc_step(self, state: bool) -> None:
    self._params.put_bool("EplAccSpeedStepEnabled", state)
    self._refresh()

  def _on_acc_short(self, index: int) -> None:
    self._params.put("EplAccShortStep", ACC_SHORT_PRESETS[max(0, min(index, len(ACC_SHORT_PRESETS) - 1))])
    self._refresh()

  def _on_acc_long(self, index: int) -> None:
    self._params.put("EplAccLongStep", ACC_LONG_PRESETS[max(0, min(index, len(ACC_LONG_PRESETS) - 1))])
    self._refresh()

  def _on_start_accel(self, index: int) -> None:
    self._params.put("EplStartAccelMode", max(0, min(index, len(PROFILE_LABELS) - 1)))
    self._refresh()

  def _on_stop_accel(self, index: int) -> None:
    self._params.put("EplStopAccelMode", max(0, min(index, len(PROFILE_LABELS) - 1)))
    self._refresh()

  def _on_curve_center(self, index: int) -> None:
    self._params.put("EplCurveCenteringMode", max(0, min(index, len(PROFILE_LABELS) - 1)))
    self._refresh()

  def _on_curve_speed(self, index: int) -> None:
    self._params.put("EplCurveSpeedFactor",
                     CURVE_SPEED_OPTIONS[max(0, min(index, len(CURVE_SPEED_OPTIONS) - 1))])
    self._refresh()

  def _on_dec(self, state: bool) -> None:
    self._params.put_bool("EplDynamicExperimentalControl", state)
    self._refresh()

  def _on_enforce_torque(self, state: bool) -> None:
    self._params.put_bool("EnforceTorqueControl", state)
    self._refresh()

  def _open_torque_tuning(self) -> None:
    from openpilot.system.ui.lib.application import gui_app
    from openpilot.selfdrive.ui.layouts.settings.torque_tuning import TorqueTuningOverlay
    gui_app.set_modal_overlay(TorqueTuningOverlay(), callback=lambda _result: self._refresh())

  def _on_log(self, state: bool) -> None:
    self._params.put_bool("EplLogEnabled", state)
    self._refresh()

  def _on_upload(self) -> None:
    self._params.put_bool("EplLogUploadNow", True)
    self._status_text = tr("已排队，下一次联网时上传")

  def _on_collector(self, state: bool) -> None:
    self._params.put_bool("EplCollectorEnabled", state)
    self._refresh()

  # ------------------------------------------------------------ Widget

  def _update_state(self) -> None:
    # 参数读盘不便宜：每 60 帧（约 1 s）刷新一次就够
    self._frame += 1
    if self._frame % 60 == 0:
      self._refresh()

  def show_event(self) -> None:
    ui_state.update_params()
    self._refresh()
    self._scroller.show_event()

  def hide_event(self) -> None:
    self._scroller.hide_event()

  def _render(self, rect) -> None:
    self._scroller.render(rect)
