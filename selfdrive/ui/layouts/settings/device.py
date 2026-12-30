import os
import math

from cereal import messaging, log
from openpilot.common.basedir import BASEDIR
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.onroad.driver_camera_dialog import DriverCameraDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.layouts.onboarding import TrainingGuide
from openpilot.selfdrive.ui.widgets.pairing_dialog import PairingDialog
from openpilot.system.hardware import TICI
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.multilang import multilang, tr, tr_noop
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.html_render import HtmlModal
from openpilot.system.ui.widgets.keyboard import Keyboard
from openpilot.system.ui.widgets.list_view import text_item, button_item, dual_button_item
from openpilot.system.ui.widgets.option_dialog import MultiOptionDialog
from openpilot.selfdrive.ui.layouts.settings.dongle_restore import current_dongle_id, format_current, normalize_dongle_id
from openpilot.system.ui.widgets.scroller_tici import Scroller

# Description constants
DESCRIPTIONS = {
  'pair_device': tr_noop("Pair your device with comma connect (connect.comma.ai) and claim your comma prime offer."),
  'driver_camera': tr_noop("Preview the driver facing camera to ensure that driver monitoring has good visibility. (vehicle must be off)"),
  'reset_calibration': tr_noop("openpilot requires the device to be mounted within 4° left or right and within 5° up or 9° down."),
  'review_guide': tr_noop("Review the rules, features, and limitations of openpilot"),
  'force_offroad': tr_noop(
    "开启后设备保持离线（Always Offroad），即使车辆点火也不启动行车进程；联网与模型下载仍可用。"
    "关闭后恢复随点火自动上线。设备重启/manager 重启后会退出强制下线，避免忘在离线状态。"),
  'restore_dongle': tr_noop(
    "正常换分支部署不会改变 Dongle ID；仅因参数被清空、注册失败变成 UnregisteredDevice 等异常需要恢复时使用。"
    "输入旧设备生成的 Dongle ID，保存后需重启设备生效。"),
}


class DeviceLayout(Widget):
  def __init__(self):
    super().__init__()

    self._params = Params()
    self._offroad_mode = self._params.get_bool("OffroadMode")
    self._select_language_dialog: MultiOptionDialog | None = None
    self._driver_camera: DriverCameraDialog | None = None
    self._pair_device_dialog: PairingDialog | None = None
    self._fcc_dialog: HtmlModal | None = None
    self._training_guide: TrainingGuide | None = None
    self._dongle_keyboard = Keyboard(max_text_size=64, min_text_size=1)

    items = self._initialize_items()
    self._scroller = Scroller(items, line_separator=True, spacing=0)

    ui_state.add_offroad_transition_callback(self._offroad_transition)

  def _initialize_items(self):
    self._pair_device_btn = button_item(lambda: tr("Pair Device"), lambda: tr("PAIR"), lambda: tr(DESCRIPTIONS['pair_device']), callback=self._pair_device)
    self._pair_device_btn.set_visible(lambda: not ui_state.prime_state.is_paired())

    self._reset_calib_btn = button_item(lambda: tr("Reset Calibration"), lambda: tr("RESET"), lambda: tr(DESCRIPTIONS['reset_calibration']),
                                        callback=self._reset_calibration_prompt)
    self._reset_calib_btn.set_description_opened_callback(self._update_calib_description)

    self._force_offroad_btn = button_item(
      lambda: tr("强制下线 / 上线"),
      self._force_offroad_button_text,
      self._force_offroad_description,
      callback=self._force_offroad_prompt,
    )

    self._power_off_btn = dual_button_item(lambda: tr("Reboot"), lambda: tr("Power Off"),
                                           left_callback=self._reboot_prompt, right_callback=self._power_off_prompt)

    self._restore_dongle_btn = button_item(
      lambda: tr("恢复 Dongle ID"),
      lambda: tr("恢复"),
      lambda: tr(DESCRIPTIONS['restore_dongle']),
      callback=self._restore_dongle_prompt,
      enabled=ui_state.is_offroad,
    )

    items = [
      text_item(lambda: tr("Dongle ID"), self._params.get("DongleId") or (lambda: tr("N/A"))),
      self._restore_dongle_btn,
      text_item(lambda: tr("Serial"), self._params.get("HardwareSerial") or (lambda: tr("N/A"))),
      self._pair_device_btn,
      button_item(lambda: tr("Driver Camera"), lambda: tr("PREVIEW"), lambda: tr(DESCRIPTIONS['driver_camera']),
                  callback=self._show_driver_camera, enabled=ui_state.is_offroad),
      self._reset_calib_btn,
      button_item(lambda: tr("Review Training Guide"), lambda: tr("REVIEW"), lambda: tr(DESCRIPTIONS['review_guide']),
                  self._on_review_training_guide, enabled=ui_state.is_offroad),
      regulatory_btn := button_item(lambda: tr("Regulatory"), lambda: tr("VIEW"), callback=self._on_regulatory, enabled=ui_state.is_offroad),
      button_item(lambda: tr("Change Language"), lambda: tr("CHANGE"), callback=self._show_language_dialog),
      self._force_offroad_btn,
      self._power_off_btn,
    ]
    regulatory_btn.set_visible(TICI)
    return items

  def _offroad_transition(self):
    self._refresh_force_offroad()
    self._power_off_btn.action_item.right_button.set_visible(ui_state.is_offroad())

  def show_event(self):
    self._refresh_force_offroad()
    self._scroller.show_event()

  def _refresh_force_offroad(self):
    self._offroad_mode = self._params.get_bool("OffroadMode")

  def _force_offroad_button_text(self):
    return tr("强制上线") if self._offroad_mode else tr("强制下线")

  def _force_offroad_description(self):
    state = tr("当前：已强制下线（Always Offroad）") if self._offroad_mode else tr("当前：随点火自动上下线")
    return f"{state}。{tr(DESCRIPTIONS['force_offroad'])}"

  def _force_offroad_prompt(self):
    self._refresh_force_offroad()
    enable = not self._offroad_mode
    if enable and ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("请先退出辅助驾驶再强制下线")))
      return

    if enable:
      text = tr("确定强制下线吗？开启后即使车辆点火也会保持离线（Always Offroad）。")
      confirm = tr("强制下线")
    else:
      text = tr("确定强制上线吗？退出后将恢复随点火自动上线。")
      confirm = tr("强制上线")

    dialog = ConfirmDialog(text, confirm)
    gui_app.set_modal_overlay(dialog, callback=lambda result: self._perform_force_offroad(enable, result))

  def _perform_force_offroad(self, enable: bool, result: int):
    if result != DialogResult.CONFIRM:
      return
    if enable and ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("请先退出辅助驾驶再强制下线")))
      return
    self._params.put_bool_nonblocking("OffroadMode", enable)
    self._offroad_mode = enable

  def _restore_dongle_prompt(self):
    if ui_state.engaged or not ui_state.is_offroad():
      gui_app.set_modal_overlay(alert_dialog(tr("请先停车并退出辅助驾驶再恢复 Dongle ID")))
      return
    self._dongle_keyboard.reset()
    self._dongle_keyboard.set_title(tr("恢复 Dongle ID"), tr("输入旧设备生成的 Dongle ID，保存后需重启设备生效"))
    gui_app.set_modal_overlay(self._dongle_keyboard, callback=self._on_restore_dongle_submit)

  def _on_restore_dongle_submit(self, result: int):
    if result != DialogResult.CONFIRM:
      return
    if ui_state.engaged or not ui_state.is_offroad():
      gui_app.set_modal_overlay(alert_dialog(tr("请先停车并退出辅助驾驶再恢复 Dongle ID")))
      return
    try:
      new_id = normalize_dongle_id(self._dongle_keyboard.text)
    except ValueError as e:
      gui_app.set_modal_overlay(alert_dialog(tr(str(e))))
      return

    current = current_dongle_id(self._params.get("DongleId"))
    if new_id == current:
      gui_app.set_modal_overlay(alert_dialog(tr("当前 Dongle ID 已是该值，无需修改")))
      return

    dialog = ConfirmDialog(
      tr("将 Dongle ID 从 {} 改为 {}？保存后需要重启设备生效。").format(format_current(current), new_id),
      tr("恢复"),
    )
    gui_app.set_modal_overlay(dialog, callback=lambda confirm_result: self._perform_restore_dongle(new_id, confirm_result))

  def _perform_restore_dongle(self, new_id: str, result: int):
    if result != DialogResult.CONFIRM:
      return
    if ui_state.engaged or not ui_state.is_offroad():
      gui_app.set_modal_overlay(alert_dialog(tr("请先停车并退出辅助驾驶再恢复 Dongle ID")))
      return
    self._params.put("DongleId", new_id)
    # 旧 token 绑定旧 DongleId，清掉后日志/NNLC 会在下次请求按新 ID 自动重新注册
    for key in ("EplLogUploadToken", "EplNnlcToken"):
      try:
        self._params.remove(key)
      except Exception:
        pass
    gui_app.set_modal_overlay(alert_dialog(tr("Dongle ID 已保存，请重启设备后生效")))

  def _render(self, rect):
    self._scroller.render(rect)

  def _show_language_dialog(self):
    def handle_language_selection(result: int):
      if result == 1 and self._select_language_dialog:
        selected_language = multilang.languages[self._select_language_dialog.selection]
        multilang.change_language(selected_language)
        self._update_calib_description()
      self._select_language_dialog = None

    self._select_language_dialog = MultiOptionDialog(tr("Select a language"), multilang.languages, multilang.codes[multilang.language],
                                                     option_font_weight=FontWeight.UNIFONT)
    gui_app.set_modal_overlay(self._select_language_dialog, callback=handle_language_selection)

  def _show_driver_camera(self):
    if not self._driver_camera:
      self._driver_camera = DriverCameraDialog()

    gui_app.set_modal_overlay(self._driver_camera, callback=lambda result: setattr(self, '_driver_camera', None))

  def _reset_calibration_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage to Reset Calibration")))
      return

    def reset_calibration(result: int):
      # Check engaged again in case it changed while the dialog was open
      if ui_state.engaged or result != DialogResult.CONFIRM:
        return

      self._params.remove("CalibrationParams")
      self._params.remove("LiveTorqueParameters")
      self._params.remove("LiveParameters")
      self._params.remove("LiveParametersV2")
      self._params.remove("LiveDelay")
      self._params.put_bool("OnroadCycleRequested", True)
      self._update_calib_description()

    dialog = ConfirmDialog(tr("Are you sure you want to reset calibration?"), tr("Reset"))
    gui_app.set_modal_overlay(dialog, callback=reset_calibration)

  def _update_calib_description(self):
    desc = tr(DESCRIPTIONS['reset_calibration'])

    calib_bytes = self._params.get("CalibrationParams")
    if calib_bytes:
      try:
        calib = messaging.log_from_bytes(calib_bytes, log.Event).liveCalibration

        if calib.calStatus != log.LiveCalibrationData.Status.uncalibrated:
          pitch = math.degrees(calib.rpyCalib[1])
          yaw = math.degrees(calib.rpyCalib[2])
          desc += tr(" Your device is pointed {:.1f}° {} and {:.1f}° {}.").format(abs(pitch), tr("down") if pitch > 0 else tr("up"),
                                                                                  abs(yaw), tr("left") if yaw > 0 else tr("right"))
      except Exception:
        cloudlog.exception("invalid CalibrationParams")

    lag_perc = 0
    lag_bytes = self._params.get("LiveDelay")
    if lag_bytes:
      try:
        lag_perc = messaging.log_from_bytes(lag_bytes, log.Event).liveDelay.calPerc
      except Exception:
        cloudlog.exception("invalid LiveDelay")
    if lag_perc < 100:
      desc += tr("<br><br>Steering lag calibration is {}% complete.").format(lag_perc)
    else:
      desc += tr("<br><br>Steering lag calibration is complete.")

    torque_bytes = self._params.get("LiveTorqueParameters")
    if torque_bytes:
      try:
        torque = messaging.log_from_bytes(torque_bytes, log.Event).liveTorqueParameters
        # don't add for non-torque cars
        if torque.useParams:
          torque_perc = torque.calPerc
          if torque_perc < 100:
            desc += tr(" Steering torque response calibration is {}% complete.").format(torque_perc)
          else:
            desc += tr(" Steering torque response calibration is complete.")
      except Exception:
        cloudlog.exception("invalid LiveTorqueParameters")

    desc += "<br><br>"
    desc += tr("openpilot is continuously calibrating, resetting is rarely required. " +
               "Resetting calibration will restart openpilot if the car is powered on.")

    self._reset_calib_btn.set_description(desc)

  def _reboot_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage to Reboot")))
      return

    dialog = ConfirmDialog(tr("Are you sure you want to reboot?"), tr("Reboot"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_reboot)

  def _perform_reboot(self, result: int):
    if not ui_state.engaged and result == DialogResult.CONFIRM:
      self._params.put_bool_nonblocking("DoReboot", True)

  def _power_off_prompt(self):
    if ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("Disengage to Power Off")))
      return

    dialog = ConfirmDialog(tr("Are you sure you want to power off?"), tr("Power Off"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_power_off)

  def _perform_power_off(self, result: int):
    if not ui_state.engaged and result == DialogResult.CONFIRM:
      self._params.put_bool_nonblocking("DoShutdown", True)

  def _pair_device(self):
    if not self._pair_device_dialog:
      self._pair_device_dialog = PairingDialog()
    gui_app.set_modal_overlay(self._pair_device_dialog, callback=lambda result: setattr(self, '_pair_device_dialog', None))

  def _on_regulatory(self):
    if not self._fcc_dialog:
      self._fcc_dialog = HtmlModal(os.path.join(BASEDIR, "selfdrive/assets/offroad/fcc.html"))
    gui_app.set_modal_overlay(self._fcc_dialog)

  def _on_review_training_guide(self):
    if not self._training_guide:
      def completed_callback():
        gui_app.set_modal_overlay(None)

      self._training_guide = TrainingGuide(completed_callback=completed_callback)
    gui_app.set_modal_overlay(self._training_guide)
