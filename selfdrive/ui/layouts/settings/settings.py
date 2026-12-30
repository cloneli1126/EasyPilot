"""EasyPilot 0.10.x 设置页：玻璃侧栏 + 品牌/版本 + 导航图标 + 视觉/模型/行程面板。

侧栏顺序：
Device / Network / Toggles / Assist / Trip / Models / Visuals / Software / Vehicle / Firehose / Developer。
绘制改动不影响任何按钮命中矩形。
"""

import pyray as rl
from dataclasses import dataclass
from enum import IntEnum
from collections.abc import Callable
from openpilot.common.git import get_short_branch
from openpilot.selfdrive.ui.layouts.settings.developer import DeveloperLayout
from openpilot.selfdrive.ui.layouts.settings.assist import AssistLayout
from openpilot.selfdrive.ui.layouts.settings.vehicle import VehicleLayout
from openpilot.selfdrive.ui.layouts.settings.models import ModelsLayout
from openpilot.selfdrive.ui.layouts.settings.trip import TripLayout
from openpilot.selfdrive.ui.layouts.settings.visuals import VisualsLayout
from openpilot.selfdrive.ui.layouts.settings.device import DeviceLayout
from openpilot.selfdrive.ui.layouts.settings.firehose import FirehoseLayout
from openpilot.selfdrive.ui.layouts.settings.software import SoftwareLayout
from openpilot.selfdrive.ui.layouts.settings.toggles import TogglesLayout
from openpilot.system.ui.lib.application import gui_app, FontWeight, MousePos
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wifi_manager import WifiManager
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.network import NetworkUI

# Constants
SIDEBAR_WIDTH = 500
CLOSE_BTN_SIZE = 200
CLOSE_ICON_SIZE = 70
NAV_BTN_HEIGHT = 56
PANEL_MARGIN = 50
LOGO_SIZE = 84
BRAND_NAME = "EasyPilot"
BRAND_SUB = "BYD TANG DM-i"

NAV_ICON_SIZE = 32
NAV_TEXT_SIZE = 42
NAV_ICON_FILES = {
  "DEVICE": "icons/epl_nav_device.png",
  "NETWORK": "icons/epl_nav_network.png",
  "TOGGLES": "icons/epl_nav_toggles.png",
  "ASSIST": "icons/epl_nav_assist.png",
  "TRIP": "icons/epl_nav_trip.png",
  "MODELS": "icons/epl_nav_models.png",
  "VISUALS": "icons/epl_nav_visuals.png",
  "SOFTWARE": "icons/epl_nav_software.png",
  "VEHICLE": "icons/epl_nav_vehicle.png",
  "FIREHOSE": "icons/epl_nav_firehose.png",
  "DEVELOPER": "icons/epl_nav_developer.png",
}
NAV_ICON_NORMAL = rl.Color(242, 244, 247, 156)  # EPL theme
NAV_ICON_SELECTED = rl.Color(77, 163, 255, 255)  # EPL accent-info


def _version_lines() -> list[str]:
  """Sidebar footer: app version / git branch / safety. Best effort, never raises."""
  import os
  lines = [BRAND_NAME]
  try:
    version_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "..", "..", "common", "version.h")
    with open(version_path, encoding="utf-8") as f:
      version = f.read().split('"')[1]
    lines[0] = f"{BRAND_NAME} {version}"
  except Exception:
    pass
  try:
    branch = get_short_branch()
    if branch:
      lines.append(f"branch: {branch}")
  except Exception:
    pass
  lines.append("safety: byd")
  return lines


# Colors
SIDEBAR_COLOR = rl.Color(11, 13, 16, 255)  # EPL theme
PANEL_COLOR = rl.Color(18, 20, 24, 140)  # EPL theme
CLOSE_BTN_COLOR = rl.Color(18, 20, 24, 184)  # EPL theme
CLOSE_BTN_PRESSED = rl.Color(59, 59, 59, 255)
TEXT_NORMAL = rl.Color(242, 244, 247, 184)  # EPL theme
TEXT_SELECTED = rl.Color(242, 244, 247, 255)  # EPL theme


class PanelType(IntEnum):
  DEVICE = 0
  NETWORK = 1
  TOGGLES = 2
  ASSIST = 3
  TRIP = 4
  MODELS = 5
  VISUALS = 6
  SOFTWARE = 7
  VEHICLE = 8
  FIREHOSE = 9
  DEVELOPER = 10


@dataclass
class PanelInfo:
  name: str
  instance: Widget
  button_rect: rl.Rectangle = rl.Rectangle(0, 0, 0, 0)


class SettingsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._current_panel = PanelType.DEVICE

    # Panel configuration
    wifi_manager = WifiManager()
    wifi_manager.set_active(False)

    self._panels = {
      PanelType.DEVICE: PanelInfo(tr_noop("Device"), DeviceLayout()),
      PanelType.NETWORK: PanelInfo(tr_noop("Network"), NetworkUI(wifi_manager)),
      PanelType.TOGGLES: PanelInfo(tr_noop("Toggles"), TogglesLayout()),
      PanelType.ASSIST: PanelInfo(tr_noop("Assist"), AssistLayout()),
      PanelType.TRIP: PanelInfo(tr_noop("行程"), TripLayout()),
      PanelType.MODELS: PanelInfo(tr_noop("Models"), ModelsLayout()),
      PanelType.VISUALS: PanelInfo(tr_noop("Visuals"), VisualsLayout()),
      PanelType.SOFTWARE: PanelInfo(tr_noop("Software"), SoftwareLayout()),
      PanelType.VEHICLE: PanelInfo(tr_noop("车辆设定"), VehicleLayout()),
      PanelType.FIREHOSE: PanelInfo(tr_noop("Firehose"), FirehoseLayout()),
      PanelType.DEVELOPER: PanelInfo(tr_noop("Developer"), DeveloperLayout()),
    }

    self._font_medium = gui_app.font(FontWeight.MEDIUM)
    self._font_bold = gui_app.font(FontWeight.BOLD)
    self._close_icon = gui_app.texture("icons/close2.png", CLOSE_ICON_SIZE, CLOSE_ICON_SIZE)
    self._logo_tex = gui_app.texture("images/epl_mark.png", LOGO_SIZE, LOGO_SIZE)
    self._nav_icons = {pt: gui_app.texture(f, NAV_ICON_SIZE, NAV_ICON_SIZE) for pt, f in NAV_ICON_FILES.items()}
    self._ver_lines = _version_lines()

    # Callbacks
    self._close_callback: Callable | None = None

  def set_callbacks(self, on_close: Callable):
    self._close_callback = on_close

  def _render(self, rect: rl.Rectangle):
    # Calculate layout
    sidebar_rect = rl.Rectangle(rect.x, rect.y, SIDEBAR_WIDTH, rect.height)
    panel_rect = rl.Rectangle(rect.x + SIDEBAR_WIDTH, rect.y, rect.width - SIDEBAR_WIDTH, rect.height)

    # Draw components
    self._draw_sidebar(sidebar_rect)
    self._draw_current_panel(panel_rect)

  def _draw_sidebar(self, rect: rl.Rectangle):
    # EPL glass rail
    rail = rl.Rectangle(rect.x + 32, rect.y + 32, rect.width - 64, rect.height - 64)
    rl.draw_rectangle_rounded(rail, 0.22, 24, SIDEBAR_COLOR)

    # Brand block: mark + name
    brand_x = rect.x + 56
    brand_y = rect.y + 48
    rl.draw_texture_pro(
      self._logo_tex,
      rl.Rectangle(0, 0, self._logo_tex.width, self._logo_tex.height),
      rl.Rectangle(brand_x, brand_y, LOGO_SIZE, LOGO_SIZE),
      rl.Vector2(0, 0),
      0,
      rl.Color(255, 255, 255, 255),
    )
    text_x = brand_x + LOGO_SIZE + 18
    rl.draw_text_ex(self._font_bold, BRAND_NAME, rl.Vector2(text_x, brand_y + 14), 30, 0, TEXT_SELECTED)
    rl.draw_text_ex(self._font_medium, BRAND_SUB, rl.Vector2(text_x, brand_y + 50), 19, 0, TEXT_NORMAL)

    # Close button
    close_btn_rect = rl.Rectangle(
      rect.x + (rect.width - CLOSE_BTN_SIZE) / 2, rect.y + 164, CLOSE_BTN_SIZE, CLOSE_BTN_SIZE
    )

    pressed = (rl.is_mouse_button_down(rl.MouseButton.MOUSE_BUTTON_LEFT) and
               rl.check_collision_point_rec(rl.get_mouse_position(), close_btn_rect))
    close_color = CLOSE_BTN_PRESSED if pressed else CLOSE_BTN_COLOR
    rl.draw_rectangle_rounded(close_btn_rect, 1.0, 20, close_color)

    icon_color = rl.Color(255, 255, 255, 255) if not pressed else rl.Color(220, 220, 220, 255)
    icon_dest = rl.Rectangle(
      close_btn_rect.x + (close_btn_rect.width - self._close_icon.width) / 2,
      close_btn_rect.y + (close_btn_rect.height - self._close_icon.height) / 2,
      self._close_icon.width,
      self._close_icon.height,
    )
    rl.draw_texture_pro(
      self._close_icon,
      rl.Rectangle(0, 0, self._close_icon.width, self._close_icon.height),
      icon_dest,
      rl.Vector2(0, 0),
      0,
      icon_color,
    )

    # Store close button rect for click detection
    self._close_btn_rect = close_btn_rect

    # Navigation buttons（11 项，从 340 开始、行高 56：340 + 11*56 = 956 < 底部版本信息 991）
    y = rect.y + 340
    for panel_type, panel_info in self._panels.items():
      button_rect = rl.Rectangle(rect.x + 50, y, rect.width - 150, NAV_BTN_HEIGHT)

      # Button styling
      is_selected = panel_type == self._current_panel
      if is_selected:
        hl = rl.Rectangle(button_rect.x - 14, button_rect.y + 8, button_rect.width + 28, button_rect.height - 16)
        rl.draw_rectangle_rounded(hl, 0.45, 18, rl.Color(255, 255, 255, 28))  # EPL glass rail
      text_color = TEXT_SELECTED if is_selected else TEXT_NORMAL

      # Nav icon on the left, label anchored next to it
      nav_icon = self._nav_icons.get(panel_type.name)
      if nav_icon is not None:
        icon_dest = rl.Rectangle(
          button_rect.x + 20,
          button_rect.y + (button_rect.height - NAV_ICON_SIZE) / 2,
          NAV_ICON_SIZE,
          NAV_ICON_SIZE,
        )
        rl.draw_texture_pro(
          nav_icon,
          rl.Rectangle(0, 0, nav_icon.width, nav_icon.height),
          icon_dest,
          rl.Vector2(0, 0),
          0,
          NAV_ICON_SELECTED if is_selected else NAV_ICON_NORMAL,
        )

      panel_name = tr(panel_info.name)
      text_size = measure_text_cached(self._font_medium, panel_name, NAV_TEXT_SIZE)
      text_pos = rl.Vector2(
        button_rect.x + 20 + NAV_ICON_SIZE + 18,
        button_rect.y + (button_rect.height - text_size.y) / 2,
      )
      rl.draw_text_ex(self._font_medium, panel_name, text_pos, NAV_TEXT_SIZE, 0, text_color)

      # Store button rect for click detection
      panel_info.button_rect = button_rect

      y += NAV_BTN_HEIGHT

    # Version footer
    line_h = 25
    ver_y = rect.y + rect.height - 14 - line_h * len(self._ver_lines)
    for i, line in enumerate(self._ver_lines):
      rl.draw_text_ex(self._font_medium, line, rl.Vector2(rect.x + 56, ver_y + i * line_h), 19, 0, TEXT_NORMAL)

  def _draw_current_panel(self, rect: rl.Rectangle):
    rl.draw_rectangle_rounded(
      rl.Rectangle(rect.x + 10, rect.y + 10, rect.width - 20, rect.height - 20), 0.04, 30, PANEL_COLOR
    )
    content_rect = rl.Rectangle(rect.x + PANEL_MARGIN, rect.y + 25, rect.width - (PANEL_MARGIN * 2), rect.height - 50)
    # rl.draw_rectangle_rounded(content_rect, 0.03, 30, PANEL_COLOR)
    panel = self._panels[self._current_panel]
    if panel.instance:
      panel.instance.render(content_rect)

  def _handle_mouse_release(self, mouse_pos: MousePos) -> None:
    # Check close button
    if rl.check_collision_point_rec(mouse_pos, self._close_btn_rect):
      if self._close_callback:
        self._close_callback()
      return

    # Check navigation buttons
    for panel_type, panel_info in self._panels.items():
      if rl.check_collision_point_rec(mouse_pos, panel_info.button_rect):
        self.set_current_panel(panel_type)
        return

  def set_current_panel(self, panel_type: PanelType):
    if panel_type != self._current_panel:
      self._panels[self._current_panel].instance.hide_event()
      self._current_panel = panel_type
      self._panels[self._current_panel].instance.show_event()

  def show_event(self):
    super().show_event()
    self._panels[self._current_panel].instance.show_event()

  def hide_event(self):
    super().hide_event()
    self._panels[self._current_panel].instance.hide_event()
