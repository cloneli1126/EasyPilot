try:
  import raylib_nb as rl
except ImportError:
  import pyray as rl
from collections.abc import Sequence
from openpilot.system.ui.lib.scroll_panel import GuiScrollPanel
from openpilot.system.ui.widgets import Widget
from openpilot.selfdrive.ui.glass_panel import draw_glass_panel

ITEM_SPACING = 40
LINE_COLOR = rl.GRAY
LINE_PADDING = 40
# EPL 分组卡片：组与组之间的额外间距、卡片向行外的扩展
GROUP_GAP = 48
GROUP_PAD = 12


class LineSeparator(Widget):
  def __init__(self, height: int = 1):
    super().__init__()
    self._rect = rl.Rectangle(0, 0, 0, height)

  def set_parent_rect(self, parent_rect: rl.Rectangle) -> None:
    super().set_parent_rect(parent_rect)
    self._rect.width = parent_rect.width

  def _render(self, _):
    rl.draw_line(int(self._rect.x) + LINE_PADDING, int(self._rect.y),
                 int(self._rect.x + self._rect.width) - LINE_PADDING, int(self._rect.y),
                 LINE_COLOR)


def layout_rows(items: Sequence[Widget], top: float, spacing: int, scroll: float,
                group_break_ids: set[int], group_gap: int) -> tuple[list[float], list[tuple[float, float]]]:
  """算每行的 y 坐标，以及每个分组的 (top, bottom) 边界。

  - items 里的不可见项在 positions 里占位 0，不参与排布与分组；
  - group_break_ids 非空时，命中 id 的行是该分组的最后一行，其后的行多留 group_gap 间距。
  """
  positions: list[float] = []
  groups: list[tuple[float, float]] = []
  group_top: float | None = None
  cur = 0
  for idx, item in enumerate(items):
    if not item.is_visible:
      positions.append(0.0)
      continue
    y = top + cur + spacing * (idx != 0)
    cur += item.rect.height + spacing * (idx != 0)
    y += scroll
    positions.append(y)

    if isinstance(item, LineSeparator):
      continue
    if group_top is None:
      group_top = y
    if id(item) in group_break_ids:
      groups.append((group_top, y + item.rect.height))
      group_top = None
      cur += group_gap
  return positions, groups


class Scroller(Widget):
  def __init__(self, items: Sequence[Widget], spacing: int = ITEM_SPACING, line_separator: bool = False,
               pad_end: bool = True, group_breaks: Sequence[Widget] | None = None, group_gap: int = GROUP_GAP):
    super().__init__()
    self._items: list[Widget] = []
    self._spacing = spacing
    self._line_separator = LineSeparator() if line_separator else None
    self._pad_end = pad_end
    self._group_gap = group_gap
    # group_breaks: 这些 item 是各自分组卡片的最后一行（用 id 比较，Widget 不保证可哈希）
    self._group_break_ids = {id(w) for w in (group_breaks or ())}

    self.scroll_panel = GuiScrollPanel()

    for item in items:
      self.add_widget(item)

  def add_widget(self, item: Widget) -> None:
    self._items.append(item)
    item.set_touch_valid_callback(self.scroll_panel.is_touch_valid)

  def _render(self, _):
    # TODO: don't draw items that are not in the viewport
    visible_items = [item for item in self._items if item.is_visible]

    # Add line separator between items
    if self._line_separator is not None:
      l = len(visible_items)
      for i in range(1, len(visible_items)):
        visible_items.insert(l - i, self._line_separator)

    content_height = sum(item.rect.height for item in visible_items) + self._spacing * (len(visible_items))
    if self._group_break_ids:
      # 组间额外间距。按分组数近似：个别行可见性变化时影响有限，不影响滚动手感
      content_height += self._group_gap * max(0, len(self._group_break_ids) - 1)
    if not self._pad_end:
      content_height -= self._spacing
    scroll = self.scroll_panel.update(self._rect, rl.Rectangle(0, 0, self._rect.width, content_height))

    rl.begin_scissor_mode(int(self._rect.x), int(self._rect.y),
                          int(self._rect.width), int(self._rect.height))

    # 第一遍：排布可见项，记录每行的 y 与各分组的上下边界
    positions, groups = layout_rows(visible_items, self._rect.y, self._spacing, scroll,
                                    self._group_break_ids, self._group_gap)

    # EPL：分组玻璃卡先画在行下面
    for top, bottom in groups:
      draw_glass_panel(
        rl.Rectangle(self._rect.x - GROUP_PAD, top - GROUP_PAD,
                     self._rect.width + 2 * GROUP_PAD, bottom - top + 2 * GROUP_PAD),
        shadow=False,
      )

    # 第二遍：渲染各行
    for idx, item in enumerate(visible_items):
      if not item.is_visible:
        continue
      item.set_position(self._rect.x, positions[idx])
      item.set_parent_rect(self._rect)
      item.render()

    rl.end_scissor_mode()

  def show_event(self):
    super().show_event()
    # Reset to top
    self.scroll_panel.set_offset(0)
    for item in self._items:
      item.show_event()

  def hide_event(self):
    super().hide_event()
    for item in self._items:
      item.hide_event()
