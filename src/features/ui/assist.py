"""EasyPilot 设置 →「辅助」面板。

为什么值得单独做一个 panel 而不是塞进 Toggles：这里的每一项都互相有依赖
（MADS 关了，横向独立和刹车策略就没意义；打灯变道停了，等待时长也没意义），
而且有两个"重启才生效"的坑要写清楚，混在通用开关里没人看得懂。

数据源全部是 Params，不引入新的 IPC；界面只负责读写参数，真正的行为在
controlsd / safety 里。
"""

from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, multiple_button_item, text_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.ui.ui_state import ui_state

# 与 controlsd 侧读的枚举保持一致（0 保持 / 1 暂停 / 2 退出）
BRAKE_MODE_KEYS = (0, 1, 2)
BRAKE_MODE_LABELS = (tr_noop("保持"), tr_noop("暂停"), tr_noop("退出"))

DELAY_MS = (0, 500, 1000, 2000, 3000)
DELAY_LABELS = ("0", "0.5s", "1s", "2s", "3s")

DESC = {
  "Mads": tr_noop("MADS 接管横向：ACC 激活时由 openpilot 决定方向盘，而不是简单地跟随原车状态。"
                  "关闭时行为与官方 openpilot 完全一致。"),
  "MadsLatOnly": tr_noop("允许 ACC 关闭后继续保持横向。需要重新上电生效（安全层的开关只在启动时下发）。"
                         "关闭时 ACC 一退出，方向盘立刻回到原车。"),
  "Brake": tr_noop("踩刹车时的横向策略：保持 = 继续扶着方向；暂停 = 暂时松开，松刹车后恢复；退出 = 结束本次 MADS。"),
  "Alc": tr_noop("打灯自动变道：打转向灯后等待设定时间，条件满足时自动并入相邻车道。"
                 "一次打灯最多变一条道。"),
  "AlcDelay": tr_noop("打完灯到开始变道之间的等待时间。0 表示与原车行为完全一致。"),
  "Log": tr_noop("记录功能日志（MADS 状态、变道事件、固件是否放行横向），用于事后分析。"
                 "只有车速和状态位，没有图像、位置或录音。"),
  "Upload": tr_noop("把已记录但还没上传的日志立刻推送一次。服务器地址在 EplLogUploadUrl 参数里配置。"),
}


class AssistLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._frame = 0

    self._mads = toggle_item(lambda: tr("MADS 横向独立"), lambda: tr(DESC["Mads"]),
                             self._params.get_bool("Mads"), callback=self._on_mads, icon="chffr_wheel.png")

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

    self._log = toggle_item(lambda: tr("功能日志"), lambda: tr(DESC["Log"]),
                            self._params.get_bool("EplLogEnabled"),
                            callback=self._on_log, icon="monitoring.png")

    self._upload = button_item(lambda: tr("日志上传"), lambda: tr("立即上传"),
                               lambda: tr(DESC["Upload"]), callback=self._on_upload)

    # 标题用 callable，每次重绘都会取最新值；真正的计数只在 _refresh 里算
    self._status_text = ""
    self._status = text_item(tr("日志状态"), lambda: self._status_text or tr("暂无待上传日志"))

    self._scroller = Scroller([self._mads, self._mads_lat_only, self._brake, self._alc,
                               self._alc_delay, self._log, self._upload, self._status],
                              line_separator=True, spacing=0)
    self._refresh()

  # ------------------------------------------------------------ 参数读写

  def _int_param(self, key: str, default: int = 0) -> int:
    try:
      v = self._params.get(key)
      return default if v is None else int(v.decode("utf-8") if isinstance(v, bytes) else v)
    except Exception:
      return default

  def _delay_index(self) -> int:
    ms = self._int_param("AutoLaneChangeDelayMs")
    nearest = min(range(len(DELAY_MS)), key=lambda i: abs(DELAY_MS[i] - ms))
    return nearest

  # ------------------------------------------------------------ 刷新

  def _refresh(self) -> None:
    mads = self._params.get_bool("Mads")
    alc = self._params.get_bool("AutoLaneChangeEnabled")
    log = self._params.get_bool("EplLogEnabled")

    self._mads.action_item.set_state(mads)
    self._mads_lat_only.action_item.set_state(self._params.get_bool("MadsLatOnly"))
    self._alc.action_item.set_state(alc)
    self._log.action_item.set_state(log)

    # 依赖关系：上层关掉时把下层置灰，避免"改了没反应"的困惑
    self._mads_lat_only.action_item.set_enabled(mads)
    self._brake.action_item.set_enabled(mads)
    self._alc_delay.action_item.set_enabled(alc)
    self._upload.action_item.set_enabled(log)

    self._brake.action_item.set_selected_button(self._int_param("MadsSteeringModeOnBrake") % 3)
    self._alc_delay.action_item.set_selected_button(self._delay_index())
    self._status_text = self._pending_text() if log else ""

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

  def _on_log(self, state: bool) -> None:
    self._params.put_bool("EplLogEnabled", state)
    self._refresh()

  def _on_upload(self) -> None:
    self._params.put_bool("EplLogUploadNow", True)
    self._status_text = tr("已排队，下一次联网时上传")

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
