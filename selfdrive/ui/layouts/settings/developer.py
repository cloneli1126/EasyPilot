from openpilot.common.params import Params
from openpilot.selfdrive.ui.widgets.ssh_key import ssh_key_item
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, multiple_button_item, text_item, toggle_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import DialogResult
from openpilot.selfdrive.ui.crash_logs import crash_log_dialog_html, crash_log_count
from openpilot.selfdrive.ui.external_storage import ExternalStorageManager
from openpilot.selfdrive.ui.epl_visual_settings import (
  PARAM_SHOW_ADVANCED_CONTROLS, PARAM_STEER_LIMIT_REPORT, PARAM_STEER_LIMIT_ROUNDS,
  PARAM_STEER_LIMIT_TEST, PARAM_TUNING_CURVE_MODE, STEER_LIMIT_ROUNDS_DEFAULT,
  STEER_LIMIT_ROUNDS_MAX, STEER_LIMIT_ROUNDS_MIN, TUNING_CURVE_MAX,
)

# Description constants
DESCRIPTIONS = {
  'enable_adb': tr_noop(
    "ADB (Android Debug Bridge) allows connecting to your device over USB or over the network. " +
    "See https://docs.comma.ai/how-to/connect-to-comma for more info."
  ),
  'ssh_key': tr_noop(
    "Warning: This grants SSH access to all public keys in your GitHub settings. Never enter a GitHub username " +
    "other than your own. A comma employee will NEVER ask you to add their GitHub username."
  ),
  'alpha_longitudinal': tr_noop(
    "<b>WARNING: openpilot longitudinal control is in alpha for this car and will disable Automatic Emergency Braking (AEB).</b><br><br>" +
    "On this car, openpilot defaults to the car's built-in ACC instead of openpilot's longitudinal control. " +
    "Enable this to switch to openpilot longitudinal control. Enabling Experimental mode is recommended when enabling openpilot longitudinal control alpha. " +
    "Changing this setting will restart openpilot if the car is powered on."
  ),
  'show_advanced': tr_noop(
    "仅控制下方调试行的显示/隐藏（调参曲线、转向极限测试），不会自动关闭已经开启的调试项。"
  ),
  'tuning_curve': tr_noop(
    "在行车 HUD 左下角叠加最近几秒的期望/实际曲线：横向加速度（扭矩控制器）或曲率。默认关闭，关闭时不采样也不绘制。"
  ),
  'steer_limit': tr_noop(
    "只读记录：车辆静止时人工左右打方向，记录左右最大角度与最大转向速率，满轮数后生成报告。不会主动施加任何转向指令。"
  ),
  'steer_rounds': tr_noop("转向极限测试需要完成的轮数（左右各到达一次 ±180° 记一轮）。"),
  'steer_report': tr_noop("最近一次转向极限测试生成的文字报告；尚未完成时显示「无」。"),
  'error_logs': tr_noop("查看设备 /var/crash 下的错误日志列表与最新文件开头；只读，不修改文件。"),
  'external_storage': tr_noop("辅助口外部存储：插入标有 openpilot 的 ext4 U 盘后可挂载到 /mnt/external_realdata；"
                              "格式化会清空驱动器，仅停车时可用。"),
}

TUNING_LABELS = ("关闭", "横向加速度", "曲率")
ROUND_PRESETS = (5, 10, 20)


class DeveloperLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._is_release = self._params.get_bool("IsReleaseBranch")

    # Build items and keep references for callbacks/state updates
    self._adb_toggle = toggle_item(
      lambda: tr("Enable ADB"),
      description=lambda: tr(DESCRIPTIONS["enable_adb"]),
      initial_state=self._params.get_bool("AdbEnabled"),
      callback=self._on_enable_adb,
      enabled=ui_state.is_offroad,
    )

    # SSH enable toggle + SSH key management
    self._ssh_toggle = toggle_item(
      lambda: tr("Enable SSH"),
      description="",
      initial_state=self._params.get_bool("SshEnabled"),
      callback=self._on_enable_ssh,
    )
    self._ssh_keys = ssh_key_item(lambda: tr("SSH Keys"), description=lambda: tr(DESCRIPTIONS["ssh_key"]))

    self._joystick_toggle = toggle_item(
      lambda: tr("Joystick Debug Mode"),
      description="",
      initial_state=self._params.get_bool("JoystickDebugMode"),
      callback=self._on_joystick_debug_mode,
      enabled=ui_state.is_offroad,
    )

    self._long_maneuver_toggle = toggle_item(
      lambda: tr("Longitudinal Maneuver Mode"),
      description="",
      initial_state=self._params.get_bool("LongitudinalManeuverMode"),
      callback=self._on_long_maneuver_mode,
    )

    self._alpha_long_toggle = toggle_item(
      lambda: tr("openpilot Longitudinal Control (Alpha)"),
      description=lambda: tr(DESCRIPTIONS["alpha_longitudinal"]),
      initial_state=self._params.get_bool("AlphaLongitudinalEnabled"),
      callback=self._on_alpha_long_enabled,
      enabled=lambda: not ui_state.engaged,
    )

    self._ui_debug_toggle = toggle_item(
      lambda: tr("UI Debug Mode"),
      description="",
      initial_state=self._params.get_bool("ShowDebugInfo"),
      callback=self._on_enable_ui_debug,
    )
    self._on_enable_ui_debug(self._params.get_bool("ShowDebugInfo"))

    # ---- EPL P2-8 外部存储入口（C3-D07；默认无驱动器，无操作）----
    self._external_storage = ExternalStorageManager()
    self._external_storage_item = button_item(
      lambda: tr("外部存储"),
      lambda: tr(self._external_storage.button_text()),
      description=lambda: tr(self._external_storage.description()) or tr(DESCRIPTIONS["external_storage"]),
      callback=self._on_external_storage,
      enabled=ui_state.is_offroad,
    )

    # ---- EPL P2-7 调试增强（默认全部关闭/隐藏）----
    self._advanced_toggle = toggle_item(
      lambda: tr("显示高级控制"),
      description=lambda: tr(DESCRIPTIONS["show_advanced"]),
      initial_state=self._params.get_bool(PARAM_SHOW_ADVANCED_CONTROLS),
      callback=self._on_show_advanced,
    )

    self._tuning_mode = multiple_button_item(
      lambda: tr("显示调参曲线"),
      description=lambda: tr(DESCRIPTIONS["tuning_curve"]),
      buttons=[lambda s=s: tr(s) for s in TUNING_LABELS],
      button_width=150,
      callback=self._on_tuning_mode,
      selected_index=0,
    )

    self._steer_toggle = toggle_item(
      lambda: tr("转向极限测试"),
      description=lambda: tr(DESCRIPTIONS["steer_limit"]),
      initial_state=self._params.get_bool(PARAM_STEER_LIMIT_TEST),
      callback=self._on_steer_test,
    )

    self._steer_rounds = multiple_button_item(
      lambda: tr("转向极限测试轮数"),
      description=lambda: tr(DESCRIPTIONS["steer_rounds"]),
      buttons=[lambda s=s: tr(s) for s in ("5", "10", "20")],
      button_width=110,
      callback=self._on_steer_rounds,
      selected_index=1,
    )

    self._steer_report = text_item(
      lambda: tr("转向极限测试报告"),
      lambda: self._steer_report_text(),
      description=lambda: tr(DESCRIPTIONS["steer_report"]),
    )

    self._crash_logs = button_item(
      lambda: tr("错误日志"),
      lambda: tr("查看"),
      description=lambda: self._crash_logs_desc(),
      callback=self._on_view_crash_logs,
    )

    # 初始可见性与参数一致（真正显示时 show_event 还会再刷新一次）
    _advanced_init = self._params.get_bool(PARAM_SHOW_ADVANCED_CONTROLS)
    for item in (self._tuning_mode, self._steer_toggle, self._steer_rounds, self._steer_report):
      item.set_visible(_advanced_init)

    self._scroller = Scroller([
      self._adb_toggle,
      self._ssh_toggle,
      self._ssh_keys,
      self._joystick_toggle,
      self._long_maneuver_toggle,
      self._alpha_long_toggle,
      self._external_storage_item,
      self._ui_debug_toggle,
      self._advanced_toggle,
      self._tuning_mode,
      self._steer_toggle,
      self._steer_rounds,
      self._steer_report,
      self._crash_logs,
    ], line_separator=True, spacing=0)

    # Toggles should be not available to change in onroad state
    ui_state.add_offroad_transition_callback(self._update_toggles)

  def _render(self, rect):
    self._scroller.render(rect)

  def show_event(self):
    self._scroller.show_event()
    self._external_storage.refresh()
    self._update_toggles()

  def _int_param(self, key: str, default: int = 0) -> int:
    raw = self._params.get(key)
    if raw is None:
      return default
    if isinstance(raw, (bytes, bytearray)):
      raw = raw.decode("ascii", "ignore")
    try:
      return int(float(str(raw).strip() or default))
    except (TypeError, ValueError):
      return default

  def _steer_report_text(self) -> str:
    try:
      val = self._params.get(PARAM_STEER_LIMIT_REPORT)
    except Exception:
      val = None
    if val is None:
      return tr("无")
    if isinstance(val, (bytes, bytearray)):
      val = val.decode("utf-8", "replace")
    text = str(val).strip()
    return text if text else tr("无")

  def _crash_logs_desc(self) -> str:
    try:
      n = crash_log_count()
    except Exception:
      n = 0
    base = tr(DESCRIPTIONS["error_logs"])
    return f"{base}（{tr('已有')} {n} {tr('个')}）" if n else f"{base}（{tr('暂无日志')}）"

  def _update_toggles(self):
    ui_state.update_params()

    # Hide non-release toggles on release builds
    # TODO: we can do an onroad cycle, but alpha long toggle requires a deinit function to re-enable radar and not fault
    for item in (self._joystick_toggle, self._long_maneuver_toggle, self._alpha_long_toggle):
      item.set_visible(not self._is_release)

    # CP gating
    if ui_state.CP is not None:
      alpha_avail = ui_state.CP.alphaLongitudinalAvailable
      if not alpha_avail or self._is_release:
        self._alpha_long_toggle.set_visible(False)
        self._params.remove("AlphaLongitudinalEnabled")
      else:
        self._alpha_long_toggle.set_visible(True)

      long_man_enabled = ui_state.has_longitudinal_control and ui_state.is_offroad()
      self._long_maneuver_toggle.action_item.set_enabled(long_man_enabled)
      if not long_man_enabled:
        self._long_maneuver_toggle.action_item.set_state(False)
        self._params.put_bool("LongitudinalManeuverMode", False)
    else:
      self._long_maneuver_toggle.action_item.set_enabled(False)
      self._alpha_long_toggle.set_visible(False)

    # TODO: make a param control list item so we don't need to manage internal state as much here
    # refresh toggles from params to mirror external changes
    for key, item in (
      ("AdbEnabled", self._adb_toggle),
      ("SshEnabled", self._ssh_toggle),
      ("JoystickDebugMode", self._joystick_toggle),
      ("LongitudinalManeuverMode", self._long_maneuver_toggle),
      ("AlphaLongitudinalEnabled", self._alpha_long_toggle),
      ("ShowDebugInfo", self._ui_debug_toggle),
      (PARAM_SHOW_ADVANCED_CONTROLS, self._advanced_toggle),
      (PARAM_STEER_LIMIT_TEST, self._steer_toggle),
    ):
      item.action_item.set_state(self._params.get_bool(key))

    # P2-7：高级控制只控制调试行的显示
    advanced = self._params.get_bool(PARAM_SHOW_ADVANCED_CONTROLS)
    for item in (self._tuning_mode, self._steer_toggle, self._steer_rounds, self._steer_report):
      item.set_visible(advanced)

    self._tuning_mode.action_item.set_selected_button(
      max(0, min(self._int_param(PARAM_TUNING_CURVE_MODE, 0), TUNING_CURVE_MAX)))

    rounds = self._int_param(PARAM_STEER_LIMIT_ROUNDS, STEER_LIMIT_ROUNDS_DEFAULT)
    rounds = max(STEER_LIMIT_ROUNDS_MIN, min(rounds, STEER_LIMIT_ROUNDS_MAX))
    self._steer_rounds.action_item.set_selected_button(
      min(range(len(ROUND_PRESETS)), key=lambda i: abs(ROUND_PRESETS[i] - rounds)))

  def _on_enable_ui_debug(self, state: bool):
    self._params.put_bool("ShowDebugInfo", state)
    gui_app.set_show_touches(state)
    gui_app.set_show_fps(state)

  def _on_enable_adb(self, state: bool):
    self._params.put_bool("AdbEnabled", state)

  def _on_enable_ssh(self, state: bool):
    self._params.put_bool("SshEnabled", state)

  def _on_joystick_debug_mode(self, state: bool):
    self._params.put_bool("JoystickDebugMode", state)
    self._params.put_bool("LongitudinalManeuverMode", False)
    self._long_maneuver_toggle.action_item.set_state(False)

  def _on_long_maneuver_mode(self, state: bool):
    self._params.put_bool("LongitudinalManeuverMode", state)
    self._params.put_bool("JoystickDebugMode", False)
    self._joystick_toggle.action_item.set_state(False)

  def _on_alpha_long_enabled(self, state: bool):
    if state:
      def confirm_callback(result: int):
        if result == DialogResult.CONFIRM:
          self._params.put_bool("AlphaLongitudinalEnabled", True)
          self._params.put_bool("OnroadCycleRequested", True)
          self._update_toggles()
        else:
          self._alpha_long_toggle.action_item.set_state(False)

      # show confirmation dialog
      content = (f"<h1>{self._alpha_long_toggle.title}</h1><br>" +
                 f"<p>{self._alpha_long_toggle.description}</p>")

      dlg = ConfirmDialog(content, tr("Enable"), rich=True)
      gui_app.set_modal_overlay(dlg, callback=confirm_callback)

    else:
      self._params.put_bool("AlphaLongitudinalEnabled", False)
      self._params.put_bool("OnroadCycleRequested", True)
      self._update_toggles()

  # ---- EPL P2-7 callbacks ----

  def _on_show_advanced(self, state: bool):
    self._params.put_bool(PARAM_SHOW_ADVANCED_CONTROLS, state)
    self._update_toggles()

  def _on_tuning_mode(self, index: int):
    self._params.put(PARAM_TUNING_CURVE_MODE, max(0, min(int(index), TUNING_CURVE_MAX)))

  def _on_steer_test(self, state: bool):
    self._params.put_bool(PARAM_STEER_LIMIT_TEST, state)

  def _on_steer_rounds(self, index: int):
    try:
      idx = int(index)
    except (TypeError, ValueError):
      idx = 1
    idx = max(0, min(idx, len(ROUND_PRESETS) - 1))
    self._params.put(PARAM_STEER_LIMIT_ROUNDS, ROUND_PRESETS[idx])

  def _on_view_crash_logs(self):
    try:
      content = crash_log_dialog_html()
    except Exception:
      content = "<b>错误日志</b><br><br>读取失败"
    dlg = ConfirmDialog(content, tr("关闭"), cancel_text="", rich=True)
    gui_app.set_modal_overlay(dlg, callback=lambda result: None)

  @staticmethod
  def _is_offroad_now() -> bool:
    value = getattr(ui_state, "is_offroad", False)
    return bool(value() if callable(value) else value)

  def _on_external_storage(self):
    if not self._is_offroad_now():
      return
    action = self._external_storage.action()
    if action == "format":
      content = ("<h1>格式化外部存储</h1><br>"
                 "<p>将清空辅助口 U 盘的全部数据，并创建带 openpilot 标签的 ext4 分区。<br>"
                 "只在确认盘内没有需要保留的数据时继续。</p>")
      dlg = ConfirmDialog(content, tr("格式化"), rich=True)
      gui_app.set_modal_overlay(
        dlg,
        callback=lambda result: (self._external_storage.confirm_format()
                                 if result == DialogResult.CONFIRM else None),
      )
