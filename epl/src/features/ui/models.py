"""EasyPilot 设置 →「Models」面板。

模型列表来自 sunnypilot 公共模型源 driving_models_v25.json（默认 raw.githubusercontent.com，
可用 EplModelCatalogUrl 覆盖；下载文件走 HuggingFace，失败自动回退 hf-mirror.com）。
公共模型由移植的 modeld_v2（tinygrad）加载；下载 / 校验 / 切换全在 epl_model_managerd
里做，界面只读写 Params 并展示状态。

选中的模型在 modeld 下一次进入行车状态时生效：modeld/modeld_v2 都是 only_onroad 进程，
行车中切换不会打断当前已加载的模型。
"""

import math
import os
import time

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray（这里只用到 Rectangle）
  import pyray as rl

from openpilot.common.params import Params
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import (
  ItemAction, ListItem, button_item, multiple_button_item, text_item, toggle_item,
)
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.ui.ui_state import ui_state

STOCK_ID = "stock"
MAX_ROWS = 12
NNLC_ROWS = 6
NNLC_DESC = {
  "Enable": tr_noop("打开后横向控制使用 NNLC 神经网络模型（当前仅内置比亚迪唐 BYD_TANG_DMI_21）。"
                    "关闭则使用原 PID 扭矩控制器；没有当前车型模型的车型不可启用。"
                    "切换开关/模型后需在下次行车时生效。"),
  "Builtin": tr_noop("使用随固件内置的当前车型 NNLC 模型（比亚迪唐 BYD_TANG_DMI_21）。"
                     "市场模型不会覆盖内置模型，除非你在下方明确选择。"),
  "Market": tr_noop("从 EasyPilot 服务器按当前车型拉取用户发布的 NNLC 模型。"
                    "下载成功后自动切换，点左侧星标点赞/取消点赞；列表显示点赞量与下载量。"),
  "Upload": tr_noop("把导入目录里最新的 .json 作为当前车型模型发布到 NNLC 市场。"
                    "发布前会严格校验 18 输入/1 输出网络结构，发布后其他同车型用户可下载。"),
}

DESC = {
  "Models": tr_noop("选择模型后会在后台下载并校验 SHA256，完成后自动切换。"
                    "公共 v25 模型由移植的 modeld_v2 在进入行车状态时加载；"
                    "官方内置模型仍由原 modeld 加载。"),
  "Refresh": tr_noop("从 sunnypilot 公共源重新拉取 driving_models_v25.json（默认 "
                     "raw.githubusercontent.com；可用参数 EplModelCatalogUrl 覆盖）。"
                     "模型文件从 HuggingFace 下载，连接失败会自动尝试 hf-mirror.com。"),
  "Stock": tr_noop("切回 openpilot 自带的官方模型；已下载的模型文件会保留，方便再切回来。"),
  "ClearCache": tr_noop("删除未使用模型的目录和未完成的下载缓存（.cache），释放存储空间。"
                        "当前正在使用的模型不受影响；下载进行中时不可清理。"),
  "Filter": tr_noop("全部：显示公共模型列表；收藏：只显示星标收藏的模型；"
                    "20Hz：只显示 20Hz 模型。"
                    "筛选只影响显示，不会取消已下载的模型或改变当前选择。"),
  "Favorite": tr_noop("点模型左侧的星标收藏/取消收藏，收藏状态保存在本机。"),
}


class StarAction(ItemAction):
  """模型行右侧的 星标 + 主按钮 组合操作。

  星标独立于主按钮：即使当前模型正在使用/下载中（主按钮置灰），也能收藏。
  """

  STAR_W = 84
  BUTTON_W = 250
  GAP = 12
  BUTTON_H = 100
  STAR_R = 25

  def __init__(self, is_fav, on_fav, text, on_main, main_enabled):
    super().__init__(width=self.STAR_W + self.GAP + self.BUTTON_W, enabled=True)
    self._is_fav = is_fav
    self._on_fav = on_fav
    self._text_fn = text
    self._on_main = on_main
    self._main_enabled = main_enabled
    self._font = gui_app.font(FontWeight.MEDIUM)

  def _star_center(self):
    return rl.Vector2(self._rect.x + self.STAR_W / 2,
                      self._rect.y + self._rect.height / 2)

  def _star_rect(self):
    h = self.STAR_W
    return rl.Rectangle(self._rect.x, self._rect.y + (self._rect.height - h) / 2,
                        self.STAR_W, h)

  def _button_rect(self):
    return rl.Rectangle(self._rect.x + self.STAR_W + self.GAP,
                        self._rect.y + (self._rect.height - self.BUTTON_H) / 2,
                        self.BUTTON_W, self.BUTTON_H)

  def _draw_star(self, center, color):
    pts = []
    for i in range(10):
      r = self.STAR_R if i % 2 == 0 else self.STAR_R * 0.45
      ang = -math.pi / 2 + i * math.pi / 5
      pts.append(rl.Vector2(center.x + r * math.cos(ang), center.y + r * math.sin(ang)))
    for i in range(10):
      rl.draw_triangle(center, pts[i], pts[(i + 1) % 10], color)

  def _render(self, rect):
    fav = bool(self._is_fav())
    enabled = bool(self._main_enabled())
    center = self._star_center()
    rl.draw_circle_v(center, 34, rl.Color(255, 255, 255, 18))
    self._draw_star(center, rl.Color(255, 196, 0, 255) if fav else rl.Color(135, 140, 150, 255))

    btn = self._button_rect()
    bg = rl.Color(57, 57, 57, 255) if enabled else rl.Color(57, 57, 57, 120)
    rl.draw_rectangle_rounded(btn, 0.5, 12, bg)
    text = self._text_fn()
    size = measure_text_cached(self._font, text, 35)
    color = rl.Color(228, 228, 228, 255) if enabled else rl.Color(150, 150, 150, 160)
    rl.draw_text_ex(self._font, text,
                    rl.Vector2(btn.x + (btn.width - size.x) / 2,
                               btn.y + (btn.height - size.y) / 2),
                    35, 0, color)
    return None

  def _handle_mouse_release(self, mouse_pos):
    if rl.check_collision_point_rec(mouse_pos, self._star_rect()):
      self._on_fav()
    elif self._main_enabled() and rl.check_collision_point_rec(mouse_pos, self._button_rect()):
      self._on_main()


def _epl_models():
  """源树里模块在 src/features/models/，装进树后在 controls/lib/；都按树内路径统一导入。"""
  from openpilot.selfdrive.controls.lib import epl_models as em
  return em


def _epl_nnlc():
  from openpilot.selfdrive.controls.lib import epl_nnlc as nn
  return nn


class ModelsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._frame = 0
    self._note = ""
    self._entries = []
    self._filtered = []
    self._visible = []
    self._page = 0
    self._favorites = ""
    self._filter_mode = 0
    self._car = ""
    self._installed = {}
    self._catalog_mtime = -1.0
    self._installed_at = 0.0
    self._prev_downloading = ""
    self._active = STOCK_ID
    self._downloading = ""
    self._error = ""
    self._progress = 0
    self._cache_info = {"files": 0, "bytes": 0, "models": [], "cache_bytes": 0}
    self._clearing = False
    self._clearing_at = 0.0
    self._prev_cache_bytes = -1

    # NNLC 状态（模型列表与市场独立；市场缓存 catalog.json 由 epl_nnlc_marketd 写）
    self._nnlc_car = ""
    self._nnlc_models = []
    self._nnlc_visible = []
    self._nnlc_page = 0
    self._nnlc_catalog_mtime = -1.0
    self._nnlc_catalog_car = ""
    self._nnlc_active = "builtin"
    self._nnlc_enabled = False
    self._nnlc_error = ""
    self._nnlc_notice = ""
    self._nnlc_downloading = ""
    self._nnlc_progress = 0
    self._nnlc_import_files = []
    self._nnlc_resolved = {"source": "", "id": "", "name": ""}
    self._nnlc_reloading = False
    self._nnlc_reloading_at = 0.0

    try:
      self._root_path = _epl_models().default_root()
    except Exception:
      self._root_path = ""
    try:
      self._nnlc_root = _epl_nnlc().default_root()
    except Exception:
      self._nnlc_root = os.path.join(os.path.dirname(self._root_path), "nnlc") if self._root_path else ""

    self._current = text_item(lambda: tr("当前模型"), lambda: self._current_text(), lambda: tr(DESC["Models"]))
    self._status = text_item(lambda: tr("状态"), lambda: self._status_text())
    # 注意别叫 self._refresh：会盖掉下面的 _refresh() 方法
    self._refresh_btn = button_item(lambda: tr("模型列表"), lambda: tr("刷新"),
                                    lambda: tr(DESC["Refresh"]), callback=self._on_refresh)
    self._cache = text_item(lambda: tr("可清理缓存"), lambda: self._cache_text())
    self._clear_btn = button_item(lambda: tr("模型缓存"), lambda: tr("清理"),
                                  lambda: tr(DESC["ClearCache"]), callback=self._on_clear_cache,
                                  enabled=lambda: self._cache_clearable())
    self._stock = button_item(lambda: tr("官方内置模型"), lambda: self._stock_button(),
                              lambda: tr(DESC["Stock"]), callback=self._on_stock,
                              enabled=lambda: self._active not in ("", STOCK_ID))
    self._filter_item = multiple_button_item(
      lambda: tr("模型筛选"), lambda: tr(DESC["Filter"]),
      buttons=[lambda s=s: tr(s) for s in _model_filter_labels()], button_width=150,
      callback=self._on_filter, selected_index=0, icon="settings.png")

    self._rows = []
    for i in range(MAX_ROWS):
      action = StarAction(
        is_fav=lambda i=i: self._row_fav(i),
        on_fav=lambda i=i: self._on_fav(i),
        text=lambda i=i: self._row_button(i),
        on_main=lambda i=i: self._on_row(i),
        main_enabled=lambda i=i: self._row_enabled(i),
      )
      row = ListItem(
        title=lambda i=i: self._row_title(i),
        description=lambda i=i: self._row_desc(i),
        action_item=action,
      )
      row.set_visible(False)
      self._rows.append(row)

    self._page_item = multiple_button_item(
      lambda: tr("模型分页"),
      lambda: tr("第 {p}/{n} 页").format(p=self._page + 1, n=max(1, self._total_pages())),
      buttons=[lambda: tr("上一页"), lambda: tr("下一页")], button_width=180,
      callback=self._on_page, selected_index=0, icon="settings.png")

    # NNLC 区块：当前/状态/启用/内置/刷新/发布 + 市场行（星标=点赞）+ 分页
    self._nnlc_current = text_item(
      lambda: tr("NNLC 模型"), lambda: self._nnlc_current_text(),
      lambda: tr("当前实际使用的 NNLC 模型：市场模型优先，缺失时回退内置唐模型。"))
    self._nnlc_status = text_item(lambda: tr("NNLC 状态"), lambda: self._nnlc_status_text())
    self._nnlc_toggle = toggle_item(
      lambda: tr("启用 NNLC"), lambda: tr(NNLC_DESC["Enable"]),
      initial_state=False, callback=self._on_nnlc_toggle,
      enabled=lambda: self._nnlc_resolved.get("source", "") != "")
    self._nnlc_builtin_btn = button_item(
      lambda: tr("NNLC 内置模型"), lambda: self._nnlc_builtin_button(),
      lambda: tr(NNLC_DESC["Builtin"]), callback=self._on_nnlc_builtin,
      enabled=lambda: self._nnlc_builtin_available() and self._nnlc_active != "builtin")
    self._nnlc_refresh_btn = button_item(
      lambda: tr("NNLC 市场"), lambda: tr("刷新"),
      lambda: tr(NNLC_DESC["Market"]), callback=self._on_nnlc_refresh)
    self._nnlc_upload_btn = button_item(
      lambda: tr("发布本地 NNLC"), lambda: tr("发布"),
      lambda: self._nnlc_upload_desc(), callback=self._on_nnlc_upload,
      enabled=lambda: bool(self._nnlc_import_files) and not self._nnlc_downloading)
    self._nnlc_rows = []
    for i in range(NNLC_ROWS):
      action = StarAction(
        is_fav=lambda i=i: self._nnlc_row_liked(i),
        on_fav=lambda i=i: self._on_nnlc_like(i),
        text=lambda i=i: self._nnlc_row_button(i),
        on_main=lambda i=i: self._on_nnlc_row(i),
        main_enabled=lambda i=i: self._nnlc_row_enabled(i),
      )
      row = ListItem(
        title=lambda i=i: self._nnlc_row_title(i),
        description=lambda i=i: self._nnlc_row_desc(i),
        action_item=action,
      )
      row.set_visible(False)
      self._nnlc_rows.append(row)
    self._nnlc_page_item = multiple_button_item(
      lambda: tr("NNLC 分页"),
      lambda: tr("第 {p}/{n} 页").format(p=self._nnlc_page + 1, n=max(1, self._nnlc_total_pages())),
      buttons=[lambda: tr("上一页"), lambda: tr("下一页")], button_width=180,
      callback=self._on_nnlc_page, selected_index=0, icon="settings.png")

    # 分组卡片：第一组 = 当前模型/状态/刷新/缓存；第二组 = 筛选/模型列表/分页/官方内置；
    # 第三组 = NNLC 设置/市场/发布
    self._scroller = Scroller(
      [self._current, self._status, self._refresh_btn, self._cache, self._clear_btn,
       self._filter_item] + self._rows + [self._page_item, self._stock,
       self._nnlc_current, self._nnlc_status, self._nnlc_toggle,
       self._nnlc_builtin_btn, self._nnlc_refresh_btn, self._nnlc_upload_btn]
      + self._nnlc_rows + [self._nnlc_page_item],
      line_separator=True, spacing=0,
      group_breaks=[self._clear_btn, self._stock, self._nnlc_current],
    )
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

  # ------------------------------------------------------------ 列表缓存

  def _catalog_mtime_now(self) -> float:
    if not self._root_path:
      return 0.0
    try:
      return os.path.getmtime(os.path.join(self._root_path, "catalog.json"))
    except OSError:
      return 0.0

  def _reload_if_changed(self) -> None:
    mtime = self._catalog_mtime_now()
    if mtime == self._catalog_mtime:
      return
    self._catalog_mtime = mtime
    self._note = ""
    try:
      self._entries = _epl_models().load_cached_catalog(self._root_path)
    except Exception:
      self._entries = []
    self._page = 0
    self._recompute_visible()
    self._installed = {}
    self._installed_at = 0.0

  def _current_car_fingerprint(self) -> str:
    try:
      cp = getattr(ui_state, "CP", None)
      if cp is not None:
        return str(getattr(cp, "carFingerprint", "") or "")
    except Exception:
      pass
    try:
      raw = self._params.get("CarParamsPersistent")
      if raw:
        from cereal import car
        from openpilot.common import messaging
        cp = messaging.log_from_bytes(raw, car.CarParams)
        return str(cp.carFingerprint or "")
    except Exception:
      pass
    return ""

  def _recompute_visible(self) -> None:
    self._favorites = self._str_param("EplModelFavorites")
    try:
      mode = int(self._str_param("EplModelFilter") or 0)
    except ValueError:
      mode = 0
    self._filter_mode = max(0, min(2, mode))
    self._car = self._current_car_fingerprint()
    try:
      em = _epl_models()
      self._filtered = em.filter_entries(self._entries, self._filter_mode, self._favorites, self._car)
    except Exception:
      self._filtered = list(self._entries)
    pages = max(1, int(math.ceil(len(self._filtered) / float(MAX_ROWS))))
    self._page = max(0, min(self._page, pages - 1))
    start = self._page * MAX_ROWS
    self._visible = self._filtered[start:start + MAX_ROWS]

  def _total_pages(self) -> int:
    return max(1, int(math.ceil(len(self._filtered) / float(MAX_ROWS))))

  def _entry(self, i: int):
    if 0 <= i < len(self._visible) and i < MAX_ROWS:
      return self._visible[i]
    return None

  def _name_of(self, model_id: str) -> str:
    for e in self._entries:
      if e.id == model_id:
        return e.name
    return model_id

  # ------------------------------------------------------------ 文案

  def _current_text(self) -> str:
    active = self._active
    if not active or active == STOCK_ID:
      return tr("官方内置")
    try:
      if _epl_models().resolve_active_dir(active, self._root_path) is None:
        return tr("{id}（文件缺失，当前使用官方内置）").format(id=active)
    except Exception:
      pass
    return self._name_of(active)

  def _status_text(self) -> str:
    if self._error:
      return self._error
    # 下载进度比「正在刷新列表…」的提示更新鲜，优先显示
    if self._downloading:
      name = self._name_of(self._downloading)
      if self._progress <= 0:
        return tr("正在下载 {name}…").format(name=name)
      return tr("正在下载 {name}：{pct}").format(name=name, pct=_pct(self._progress))
    if self._clearing:
      return tr("正在清理缓存…")
    if self._note:
      return self._note
    try:
      cache = _epl_models().load_catalog_cache(self._root_path)
    except Exception:
      cache = None
    if cache is None:
      return tr("尚无模型列表，点「刷新」获取")
    fetched = int(cache.get("fetched_at", 0) or 0)
    when = time.strftime("%m-%d %H:%M", time.localtime(fetched)) if fetched else ""
    text = tr("已获取 {n} 个模型（{t}）").format(n=len(self._entries), t=when)
    if self._filter_mode != 0:
      text += tr("，筛选后 {n} 个").format(n=len(self._filtered))
    pages = self._total_pages()
    if pages > 1:
      text += tr("，第 {p}/{n} 页").format(p=self._page + 1, n=pages)
    return text

  def _stock_button(self) -> str:
    if self._active in ("", STOCK_ID):
      return tr("当前")
    return tr("切换")

  def _row_fav(self, i: int) -> bool:
    e = self._entry(i)
    if e is None:
      return False
    try:
      return _epl_models().is_favorite(self._favorites, e.id)
    except Exception:
      return False

  def _row_title(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    title = f"{e.name} ({e.version})" if e.version else e.name
    if self._row_fav(i):
      title = "★ " + title
    try:
      match = _epl_models().car_match_label(e, self._car)
    except Exception:
      match = ""
    if match:
      title += f" · {match}"
    return title

  def _row_button(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    if self._active == e.id:
      return tr("当前")
    if self._downloading == e.id:
      return _pct(self._progress) if self._progress > 0 else tr("下载中")
    if self._installed.get(e.id):
      return tr("切换")
    return tr("下载")

  def _row_desc(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    parts = []
    if e.description:
      parts.append(e.description)
    if e.total_size > 0:
      try:
        parts.append(_epl_models().human_size(e.total_size))
      except Exception:
        pass
    try:
      updated = _epl_models().updated_text(e)
    except Exception:
      updated = ""
    if updated:
      parts.append(updated)
    return " · ".join(parts)

  def _row_enabled(self, i: int) -> bool:
    e = self._entry(i)
    if e is None:
      return False
    if self._active == e.id or self._downloading == e.id:
      return False
    return True

  # ------------------------------------------------------------ NNLC 状态与市场

  def _nnlc_catalog_mtime_now(self) -> float:
    if not self._nnlc_root:
      return 0.0
    try:
      return os.path.getmtime(os.path.join(self._nnlc_root, "catalog.json"))
    except OSError:
      return 0.0

  def _reload_nnlc_catalog(self) -> None:
    mtime = self._nnlc_catalog_mtime_now()
    if mtime == self._nnlc_catalog_mtime:
      return
    self._nnlc_catalog_mtime = mtime
    try:
      cache = _epl_nnlc().load_catalog(self._nnlc_root, self._nnlc_car)
      self._nnlc_models = list(cache.get("models") or [])
    except Exception:
      self._nnlc_models = []
    self._nnlc_page = 0
    self._nnlc_recompute_visible()

  def _nnlc_recompute_visible(self) -> None:
    pages = max(1, int(math.ceil(len(self._nnlc_models) / float(NNLC_ROWS))))
    self._nnlc_page = max(0, min(self._nnlc_page, pages - 1))
    start = self._nnlc_page * NNLC_ROWS
    self._nnlc_visible = self._nnlc_models[start:start + NNLC_ROWS]

  def _nnlc_total_pages(self) -> int:
    return max(1, int(math.ceil(len(self._nnlc_models) / float(NNLC_ROWS))))

  def _nnlc_entry(self, i: int):
    if 0 <= i < len(self._nnlc_visible) and i < NNLC_ROWS:
      return self._nnlc_visible[i]
    return None

  def _nnlc_builtin_available(self) -> bool:
    try:
      return _epl_nnlc().find_builtin_path(self._nnlc_car) is not None
    except Exception:
      return False

  def _nnlc_current_text(self) -> str:
    info = self._nnlc_resolved
    if info.get("source"):
      return str(info.get("name") or info.get("id") or tr("未知"))
    if self._nnlc_active.startswith("market:"):
      return tr("{id}（文件缺失，当前无可用 NNLC 模型）").format(
        id=self._nnlc_active[len("market:"):])
    return tr("无（当前车型 {car} 没有可用模型）").format(car=self._nnlc_car or "未知")

  def _nnlc_status_text(self) -> str:
    if self._nnlc_downloading:
      mid = self._nnlc_downloading
      name = next((str(m.get("name") or mid) for m in self._nnlc_models
                   if str(m.get("id") or "") == mid), mid)
      if self._nnlc_progress <= 0:
        return tr("正在下载 NNLC 模型 {name}…").format(name=name)
      return tr("正在下载 NNLC 模型 {name}：{pct}").format(
        name=name, pct=_pct(self._nnlc_progress))
    if self._nnlc_error:
      return self._nnlc_error
    if self._nnlc_notice:
      return self._nnlc_notice
    if not self._nnlc_car:
      return tr("尚未获取当前车型")
    if not self._nnlc_resolved.get("source"):
      return tr("当前车型暂无 NNLC 模型；可在下方市场查找同车型模型")
    state = tr("已启用") if self._nnlc_enabled else tr("未启用")
    return tr("{state} · {car} · 市场 {n} 个模型").format(
      state=state, car=self._nnlc_car, n=len(self._nnlc_models))

  def _nnlc_builtin_button(self) -> str:
    if not self._nnlc_builtin_available():
      return tr("无内置")
    if self._nnlc_active == "builtin" and self._nnlc_resolved.get("source") == "builtin":
      return tr("当前")
    return tr("使用内置")

  def _nnlc_upload_desc(self) -> str:
    base = tr(NNLC_DESC["Upload"])
    if self._nnlc_import_files:
      return tr("{base} 待发布：{name}").format(base=base, name=self._nnlc_import_files[0])
    return tr("{base} 导入目录：{path}").format(base=base, path=os.path.join(self._nnlc_root, "import"))

  def _nnlc_is_installed(self, mid: str) -> bool:
    try:
      path = _epl_nnlc().model_path(self._nnlc_root, mid)
      meta = os.path.join(self._nnlc_root, "models", mid + ".meta.json")
      if not (os.path.isfile(path) and os.path.isfile(meta)):
        return False
      import json as _json
      with open(meta, "r", encoding="utf-8") as f:
        m = _json.load(f)
      return str(m.get("car") or "") == self._nnlc_car
    except Exception:
      return False

  def _nnlc_row_liked(self, i: int) -> bool:
    e = self._nnlc_entry(i)
    return bool(e.get("liked")) if isinstance(e, dict) else False

  def _nnlc_row_title(self, i: int) -> str:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict):
      return ""
    name = str(e.get("name") or e.get("id") or "")
    if self._nnlc_active == "market:" + str(e.get("id") or ""):
      name = "● " + name
    return name

  def _nnlc_row_button(self, i: int) -> str:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict):
      return ""
    mid = str(e.get("id") or "")
    if self._nnlc_active == "market:" + mid and self._nnlc_resolved.get("source") == "market":
      return tr("当前")
    if self._nnlc_downloading == mid:
      return _pct(self._nnlc_progress) if self._nnlc_progress > 0 else tr("下载中")
    if self._nnlc_is_installed(mid):
      return tr("使用")
    return tr("下载")

  def _nnlc_row_desc(self, i: int) -> str:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict):
      return ""
    parts = [tr("赞 {n}").format(n=int(e.get("likes", 0) or 0)),
             tr("下载 {n}").format(n=int(e.get("downloads", 0) or 0))]
    author = str(e.get("author") or "")
    if author:
      parts.append(author)
    if e.get("description"):
      parts.append(str(e.get("description"))[:80])
    return " · ".join(parts)

  def _nnlc_row_enabled(self, i: int) -> bool:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict):
      return False
    mid = str(e.get("id") or "")
    if self._nnlc_downloading:
      return False
    if self._nnlc_active == "market:" + mid and self._nnlc_resolved.get("source") == "market":
      return False
    return True

  # ------------------------------------------------------------ 刷新

  def _refresh(self) -> None:
    self._active = self._str_param("EplModelActive") or STOCK_ID
    self._downloading = self._str_param("EplModelDownloading")
    self._error = self._str_param("EplModelError")
    self._progress = self._int_param("EplModelProgress")
    self._reload_if_changed()
    self._recompute_visible()
    try:
      self._filter_item.action_item.set_selected_button(self._filter_mode)
    except Exception:
      pass

    # NNLC 状态
    self._nnlc_car = self._car
    self._nnlc_enabled = self._str_param("EplNnlcEnabled").lower() in ("1", "true", "yes", "on")
    self._nnlc_active = self._str_param("EplNnlcActive") or "builtin"
    self._nnlc_error = self._str_param("EplNnlcError")
    self._nnlc_notice = self._str_param("EplNnlcNotice")
    self._nnlc_downloading = self._str_param("EplNnlcDownloading")
    self._nnlc_progress = self._int_param("EplNnlcProgress")
    try:
      self._nnlc_import_files = [os.path.basename(p)
                                 for p in _epl_nnlc().imported_files(self._nnlc_root)]
    except Exception:
      self._nnlc_import_files = []
    try:
      self._nnlc_resolved = _epl_nnlc().resolve_active(
        self._nnlc_car, self._nnlc_root, active=self._nnlc_active)
    except Exception:
      self._nnlc_resolved = {"source": "", "id": "", "name": ""}
    if self._nnlc_car != getattr(self, "_nnlc_catalog_car", ""):
      self._nnlc_catalog_car = self._nnlc_car
      self._nnlc_catalog_mtime = -1.0
      self._nnlc_page = 0
    self._reload_nnlc_catalog()
    self._nnlc_recompute_visible()
    try:
      self._nnlc_toggle.action_item.set_state(bool(self._nnlc_enabled))
    except Exception:
      pass

    now = time.monotonic()
    dirty = (self._downloading != self._prev_downloading) or (now - self._installed_at >= 3.0)
    if dirty:
      self._prev_downloading = self._downloading
      self._installed_at = now
      self._installed = {}
      try:
        em = _epl_models()
        for e in self._visible[:MAX_ROWS]:
          self._installed[e.id] = em.is_installed(self._root_path, e)
      except Exception:
        self._installed = {}
      try:
        self._cache_info = _epl_models().unused_model_bytes(self._root_path, self._active)
      except Exception:
        self._cache_info = {"files": 0, "bytes": 0, "models": [], "cache_bytes": 0}
      cache_bytes = int(self._cache_info.get("bytes", 0) or 0)
      if self._clearing and (cache_bytes < self._prev_cache_bytes or now - self._clearing_at > 5.0):
        self._clearing = False
      self._prev_cache_bytes = cache_bytes

    for i, row in enumerate(self._rows):
      row.set_visible(i < len(self._visible) and i < MAX_ROWS)
    try:
      self._page_item.set_visible(self._total_pages() > 1)
    except Exception:
      pass
    for i, row in enumerate(self._nnlc_rows):
      row.set_visible(i < len(self._nnlc_visible) and i < NNLC_ROWS)
    try:
      self._nnlc_page_item.set_visible(self._nnlc_total_pages() > 1)
    except Exception:
      pass

  # ------------------------------------------------------------ 回调

  def _on_filter(self, index: int) -> None:
    index = max(0, min(index, 2))
    try:
      self._params.put("EplModelFilter", index)
    except Exception:
      pass
    self._page = 0
    self._refresh()

  def _on_page(self, index: int) -> None:
    if index == 0:
      self._page = max(0, self._page - 1)
    else:
      self._page = min(self._total_pages() - 1, self._page + 1)
    self._refresh()

  def _on_fav(self, i: int) -> None:
    e = self._entry(i)
    if e is None:
      return
    try:
      raw = _epl_models().toggle_favorite(self._favorites, e.id)
    except Exception:
      return
    try:
      self._params.put("EplModelFavorites", raw)
    except Exception:
      return
    self._refresh()

  def _select(self, model_id: str) -> None:
    try:
      # 先写 Want 再 +1 Request：守护进程看到序号变化时读到的就是新目标
      self._params.put("EplModelWant", model_id)
      self._params.put("EplModelRequest", self._int_param("EplModelRequest") + 1)
    except Exception:
      pass
    self._refresh()

  def _on_row(self, i: int) -> None:
    e = self._entry(i)
    if e is None or not self._row_enabled(i):
      return
    self._select(e.id)

  def _on_stock(self) -> None:
    if self._active in ("", STOCK_ID):
      return
    self._select(STOCK_ID)

  def _on_refresh(self) -> None:
    try:
      self._params.put("EplModelRefresh", self._int_param("EplModelRefresh") + 1)
    except Exception:
      pass
    self._note = tr("正在刷新模型列表…")
    self._error = ""
    self._refresh()

  def _cache_text(self) -> str:
    info = self._cache_info
    total = int(info.get("bytes", 0) or 0)
    if total <= 0:
      return tr("可清理：0 MB")
    try:
      size = _epl_models().human_size(total)
    except Exception:
      size = f"{total / (1024.0 * 1024.0):.1f} MB"
    n_models = len(info.get("models", []))
    return tr("可清理：{s}（{n} 个未使用模型）").format(s=size, n=n_models)

  def _cache_clearable(self) -> bool:
    return (not self._downloading) and int(self._cache_info.get("bytes", 0) or 0) > 0

  def _on_clear_cache(self) -> None:
    if not self._cache_clearable():
      return
    try:
      self._params.put("EplModelClearCache", self._int_param("EplModelClearCache") + 1)
    except Exception:
      return
    self._clearing = True
    self._clearing_at = time.monotonic()
    self._error = ""
    self._refresh()

  # ------------------------------------------------------------ NNLC 回调

  def _on_nnlc_toggle(self, state: bool) -> None:
    if state and self._nnlc_resolved.get("source", "") == "":
      try:
        self._nnlc_toggle.action_item.set_state(False)
      except Exception:
        pass
      return
    try:
      self._params.put("EplNnlcEnabled", "1" if state else "0")
    except Exception:
      pass
    self._nnlc_enabled = bool(state)
    self._refresh()

  def _nnlc_select(self, want: str) -> None:
    try:
      self._params.put("EplNnlcWant", want)
      self._params.put("EplNnlcRequest", self._int_param("EplNnlcRequest") + 1)
    except Exception:
      pass
    self._nnlc_notice = ""
    self._nnlc_error = ""
    self._refresh()

  def _on_nnlc_builtin(self) -> None:
    if self._nnlc_active == "builtin" and self._nnlc_resolved.get("source") == "builtin":
      return
    self._nnlc_select("builtin")

  def _on_nnlc_refresh(self) -> None:
    try:
      self._params.put("EplNnlcRefresh", self._int_param("EplNnlcRefresh") + 1)
    except Exception:
      pass
    self._nnlc_notice = ""
    self._nnlc_error = ""
    self._refresh()

  def _on_nnlc_upload(self) -> None:
    if not self._nnlc_import_files or self._nnlc_downloading:
      return
    try:
      self._params.put("EplNnlcUpload", self._int_param("EplNnlcUpload") + 1)
    except Exception:
      pass
    self._nnlc_notice = ""
    self._nnlc_error = ""
    self._refresh()

  def _on_nnlc_page(self, index: int) -> None:
    if index == 0:
      self._nnlc_page = max(0, self._nnlc_page - 1)
    else:
      self._nnlc_page = min(self._nnlc_total_pages() - 1, self._nnlc_page + 1)
    self._nnlc_recompute_visible()
    self._refresh()

  def _on_nnlc_like(self, i: int) -> None:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict):
      return
    mid = str(e.get("id") or "")
    if not mid:
      return
    want = not bool(e.get("liked"))
    try:
      self._params.put("EplNnlcLikeId", mid)
      self._params.put("EplNnlcLikeWant", "1" if want else "0")
      self._params.put("EplNnlcLikeRequest", self._int_param("EplNnlcLikeRequest") + 1)
    except Exception:
      return
    self._nnlc_notice = ""
    self._nnlc_error = ""
    self._refresh()

  def _on_nnlc_row(self, i: int) -> None:
    e = self._nnlc_entry(i)
    if not isinstance(e, dict) or not self._nnlc_row_enabled(i):
      return
    mid = str(e.get("id") or "")
    if not mid:
      return
    self._nnlc_select("market:" + mid)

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


def _model_filter_labels():
  try:
    return _epl_models().MODEL_FILTER_LABELS
  except Exception:
    return ("全部", "收藏", "20Hz")


def _pct(pct) -> str:
  try:
    p = int(pct)
  except (TypeError, ValueError):
    p = 0
  return f"{max(0, min(100, p))}%"
