"""EasyPilot 设置 →「软件」在线补丁更新面板。

原来的 stock git updater 面板被替换为本面板；后端 daemon 是 epl_updaterd：
  - 拉取服务器 latest.json（默认 https://119.29.232.132:8787/epl/updates/latest.json，
    可用参数 EplUpdateUrl 覆盖）
  - 只下载相对基线有变化的文件（累积补丁），逐个校验 SHA256
  - 暂存校验全部通过后才备份并原子替换文件，失败自动回滚
  - 写 EplUpdateStatus（JSON）给这里展示；安装/回滚完成后 daemon 自动重启生效
UI 不直接做网络/文件操作，只读状态并递增请求序号。
"""

import json
import time

from openpilot.common.params import Params
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.widgets import Widget, DialogResult
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog, alert_dialog
from openpilot.system.ui.widgets.list_view import ListItem, button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.selfdrive.ui.ui_state import ui_state

REFRESH_KEY = "EplUpdateRefresh"
REQUEST_KEY = "EplUpdateRequest"
ROLLBACK_KEY = "EplUpdateRollback"
STATUS_KEY = "EplUpdateStatus"
URL_KEY = "EplUpdateUrl"
DEFAULT_URL = "https://119.29.232.132:8787/epl/updates/latest.json"

DESCRIPTIONS = {
  "current": tr_noop("当前设备上已经应用的最后一个补丁版本；首次使用或未走在线更新时显示「未记录」。"),
  "latest": tr_noop("服务器 latest.json 里的最新补丁版本；点「检查更新」后刷新。"),
  "status": tr_noop("更新状态由 epl_updaterd 写入 Params。更新只能在停车（offroad）时进行；"
                    "下载的补丁会先全部校验 SHA256，再备份旧文件并原子替换；应用失败会自动回滚；"
                    "安装或回滚完成后会自动重启生效，无需命令行操作。"),
  "check": tr_noop("联网拉取 latest.json 并比较版本。只检查，不下载、不修改任何文件。"),
  "install": tr_noop("下载并安装最新补丁：只下载相对基线有变化的文件，校验通过后备份旧文件再替换；"
                     "完成后自动重启生效。若含 C/C++ 或 params_keys 改动，会自动移除编译标记并在重启时自动重新编译。"
                     "停车时才可操作，安装期间请不要点火或断电。"),
  "rollback": tr_noop("用最近一次更新前的备份恢复上一版本（包括被删除的文件），完成后自动重启生效。"),
  "source": tr_noop("补丁清单地址。默认使用内置服务器；如以补丁方式改了 EplUpdateUrl 参数，则显示自定义地址。"
                    "后续代码更新以增量补丁形式发布，不再整包覆盖。"),
}

STATE_FALLBACK = {
  "idle": "尚未检查更新",
  "checking": "正在检查更新…",
  "available": "发现可用更新",
  "up_to_date": "已是最新版本",
  "downloading": "正在下载补丁…",
  "installing": "正在应用补丁…",
  "done": "更新完成，设备将自动重启生效",
  "error": "更新失败",
}
BUSY_STATES = ("checking", "downloading", "installing")


def _to_str(value) -> str:
  if value is None:
    return ""
  if isinstance(value, (bytes, bytearray)):
    return value.decode("utf-8", "replace")
  return str(value)


def _size_text(n) -> str:
  try:
    n = float(n or 0)
  except (TypeError, ValueError):
    n = 0.0
  if n < 1024:
    return f"{int(n)} B"
  if n < 1024 * 1024:
    return f"{n / 1024:.1f} KB"
  return f"{n / (1024 * 1024):.1f} MB"


class SoftwareLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._status = {}
    self._frame = 0
    self._pending_action = ""
    self._pending_until = 0.0
    self._pending_base_ts = 0

    self._onroad_label = ListItem(lambda: tr("行车中不可更新，请停车后操作。"))
    self._onroad_label.set_visible(False)

    self._current_item = text_item(
      lambda: tr("当前版本"), self._installed_text, lambda: tr(DESCRIPTIONS["current"]),
    )
    self._latest_item = text_item(
      lambda: tr("服务器版本"), self._latest_text, lambda: tr(DESCRIPTIONS["latest"]),
    )
    self._status_item = text_item(
      lambda: tr("更新状态"), self._status_text, lambda: tr(DESCRIPTIONS["status"]),
    )
    self._notes_item = text_item(
      lambda: tr("更新内容"), self._notes_text, self._notes_desc,
    )
    self._notes_item.set_visible(False)

    self._check_btn = button_item(
      lambda: tr("检查更新"), self._check_button_text, lambda: tr(DESCRIPTIONS["check"]),
      callback=self._on_check, enabled=self._can_check,
    )
    self._install_btn = button_item(
      lambda: tr("安装补丁"), self._install_button_text, self._install_desc,
      callback=self._on_install_prompt, enabled=self._can_install,
    )
    self._rollback_btn = button_item(
      lambda: tr("回滚上一版本"), lambda: tr("回滚"), lambda: tr(DESCRIPTIONS["rollback"]),
      callback=self._on_rollback_prompt, enabled=self._can_rollback,
    )
    self._rollback_btn.set_visible(False)
    self._source_item = text_item(
      lambda: tr("更新源"), self._source_text, lambda: tr(DESCRIPTIONS["source"]),
    )

    self._scroller = Scroller([
      self._onroad_label,
      self._current_item,
      self._latest_item,
      self._status_item,
      self._notes_item,
      self._check_btn,
      self._install_btn,
      self._rollback_btn,
      self._source_item,
    ], line_separator=True, spacing=0)

  # ------------------------------------------------------------ 参数与状态

  def _int_param(self, key: str) -> int:
    try:
      raw = self._params.get(key)
      if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("ascii", "ignore")
      return int(_to_str(raw).strip() or 0)
    except (TypeError, ValueError):
      return 0

  def _str_param(self, key: str) -> str:
    try:
      return _to_str(self._params.get(key)).strip()
    except Exception:
      return ""

  def _refresh(self) -> None:
    raw = self._str_param(STATUS_KEY)
    if raw:
      try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
          self._status = obj
      except ValueError:
        pass
    state = self._state()
    status_ts = self._status.get("updated_at", 0)
    try:
      status_ts = int(status_ts or 0)
    except (TypeError, ValueError):
      status_ts = 0
    if self._pending_action and (
      state in BUSY_STATES or status_ts > self._pending_base_ts
      or time.monotonic() >= self._pending_until
    ):
      self._pending_action = ""
    self._onroad_label.set_visible(ui_state.is_onroad())
    self._notes_item.set_visible(bool(self._notes_text()))
    self._rollback_btn.set_visible(bool(self._status.get("can_rollback")))

  def _state(self) -> str:
    return str(self._status.get("state", "idle") or "idle")

  def _busy(self) -> bool:
    return self._state() in BUSY_STATES

  def _pending_active(self) -> bool:
    return bool(self._pending_action) and time.monotonic() < self._pending_until

  def _set_pending(self, action: str) -> None:
    self._pending_action = action
    self._pending_until = time.monotonic() + 2.0
    try:
      self._pending_base_ts = int(self._status.get("updated_at", 0) or 0)
    except (TypeError, ValueError):
      self._pending_base_ts = 0

  # ------------------------------------------------------------ 展示文本

  def _installed_text(self) -> str:
    version = str(self._status.get("installed", "") or "").strip()
    return version if version else tr("未记录")

  def _latest_text(self) -> str:
    latest = str(self._status.get("latest", "") or "").strip()
    if not latest:
      return tr("未检查")
    title = str(self._status.get("title", "") or "").strip()
    return f"{latest} · {title}" if title else latest

  def _status_text(self) -> str:
    if self._pending_active() and not self._busy():
      if self._pending_action == "check":
        return tr("正在检查更新…")
      if self._pending_action == "install":
        return tr("正在请求安装…")
      if self._pending_action == "rollback":
        return tr("正在请求回滚…")
    msg = str(self._status.get("message", "") or "").strip()
    if msg:
      if self._state() == "downloading":
        try:
          pct = max(0, min(100, int(self._status.get("progress", 0) or 0)))
        except (TypeError, ValueError):
          pct = 0
        return f"{msg}（{pct}%）"
      return msg
    return tr(STATE_FALLBACK.get(self._state(), "尚未检查更新"))

  def _notes_text(self) -> str:
    title = str(self._status.get("title", "") or "").strip()
    notes = str(self._status.get("notes", "") or "").strip()
    if title and notes:
      return f"{title}：{notes[:80]}{'…' if len(notes) > 80 else ''}"
    if notes:
      return notes[:80] + ("…" if len(notes) > 80 else "")
    return title

  def _notes_desc(self) -> str:
    notes = str(self._status.get("notes", "") or "").strip()
    title = str(self._status.get("title", "") or "").strip()
    if notes and title:
      return f"{title}\n{notes}"
    return notes or title or tr("暂无更新说明")

  def _source_text(self) -> str:
    custom = self._str_param(URL_KEY)
    return custom if custom else tr("内置服务器")

  def _check_button_text(self) -> str:
    if self._state() == "checking" and not self._pending_active():
      return tr("检查中…")
    return tr("检查")

  def _install_button_text(self) -> str:
    state = self._state()
    if state == "downloading":
      try:
        pct = max(0, min(100, int(self._status.get("progress", 0) or 0)))
      except (TypeError, ValueError):
        pct = 0
      return f"{pct}%"
    if state == "installing":
      return tr("安装中…")
    return tr("安装")

  def _can_check(self) -> bool:
    return ui_state.is_offroad() and not self._busy() and not self._pending_active()

  def _can_install(self) -> bool:
    if not ui_state.is_offroad() or self._busy() or self._pending_active():
      return False
    if self._state() != "available":
      return False
    latest = str(self._status.get("latest", "") or "").strip()
    installed = str(self._status.get("installed", "") or "").strip()
    return bool(latest) and latest != installed

  def _install_desc(self) -> str:
    if self._state() == "downloading":
      return tr("正在下载并校验补丁；请保持停车，完成后会自动应用并重启。")
    if self._state() == "installing":
      return tr("正在备份旧文件并应用补丁…")
    if self._state() == "available":
      files = int(self._status.get("files", 0) or 0)
      size = _size_text(self._status.get("size", 0))
      extra = ""
      if self._status.get("needs_rebuild"):
        extra = tr("；本次包含 C/C++ 或 params_keys 改动，重启时会自动重新编译")
      return tr("将下载 {n} 个文件（{s}），校验 SHA256 后备份并替换现有文件，完成后自动重启生效。{e}").format(
        n=files, s=size, e=extra)
    if self._state() == "up_to_date":
      return tr("当前已是最新版本，无需安装。")
    return tr("先点「检查更新」，发现新版本后可在此安装。")

  def _can_rollback(self) -> bool:
    return (ui_state.is_offroad() and not self._busy() and not self._pending_active()
            and bool(self._status.get("can_rollback")))

  # ------------------------------------------------------------ 动作

  def _on_check(self) -> None:
    if not ui_state.is_offroad():
      gui_app.set_modal_overlay(alert_dialog(tr("请停车后再检查更新")))
      return
    if self._busy() or self._pending_active():
      return
    try:
      self._params.put(REFRESH_KEY, self._int_param(REFRESH_KEY) + 1)
    except Exception:
      return
    self._set_pending("check")

  def _on_install_prompt(self) -> None:
    if not ui_state.is_offroad() or ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("行车中不可更新，请停车后操作")))
      return
    if not self._can_install():
      return
    latest = str(self._status.get("latest", "") or "?").strip()
    files = int(self._status.get("files", 0) or 0)
    size = _size_text(self._status.get("size", 0))
    extra = tr("本次含 C/C++ 或 params_keys 改动，重启时会自动重新编译。") if self._status.get("needs_rebuild") else ""
    text = tr("确定安装补丁 {v} 吗？将只下载有变化的 {n} 个文件（{s}），校验 SHA256 后备份并替换文件；"
              "安装期间请保持停车，完成后设备会自动重启。{e}").format(v=latest, n=files, s=size, e=extra)
    dialog = ConfirmDialog(text, tr("安装"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_install)

  def _perform_install(self, result: int) -> None:
    if result != DialogResult.CONFIRM:
      return
    if not ui_state.is_offroad() or ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("行车中不可更新，请停车后操作")))
      return
    try:
      self._params.put(REQUEST_KEY, self._int_param(REQUEST_KEY) + 1)
    except Exception:
      return
    self._set_pending("install")

  def _on_rollback_prompt(self) -> None:
    if not ui_state.is_offroad() or ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("行车中不可回滚，请停车后操作")))
      return
    if not self._can_rollback():
      return
    text = tr("确定回滚到上一版本吗？当前补丁修改过的文件会用最近一次备份恢复（新增文件会被删除），"
              "完成后设备会自动重启。")
    dialog = ConfirmDialog(text, tr("回滚"))
    gui_app.set_modal_overlay(dialog, callback=self._perform_rollback)

  def _perform_rollback(self, result: int) -> None:
    if result != DialogResult.CONFIRM:
      return
    if not ui_state.is_offroad() or ui_state.engaged:
      gui_app.set_modal_overlay(alert_dialog(tr("行车中不可回滚，请停车后操作")))
      return
    try:
      self._params.put(ROLLBACK_KEY, self._int_param(ROLLBACK_KEY) + 1)
    except Exception:
      return
    self._set_pending("rollback")

  # ------------------------------------------------------------ Widget

  def _update_state(self) -> None:
    self._frame += 1
    if self._frame % 15 == 0:
      self._refresh()

  def show_event(self) -> None:
    ui_state.update_params()
    self._refresh()
    self._scroller.show_event()

  def hide_event(self) -> None:
    self._scroller.hide_event()

  def _render(self, rect) -> None:
    self._scroller.render(rect)
