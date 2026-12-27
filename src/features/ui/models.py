"""EasyPilot 设置 →「Models」面板。

模型列表来自服务器上的静态 JSON（默认大本营 /epl/models.json，可用 EplModelCatalogUrl 参数覆盖）；
下载 / 校验 / 切换全在 epl_model_managerd 里做，界面只读写 Params 并展示状态。

选中的模型在 modeld 下一次进入行车状态时生效：modeld 是 only_onroad 进程，
行车中切换不会打断当前已加载的模型。
"""

import os
import time

try:
  import raylib_nb as rl
except ImportError:                                # 0.10.x 的 UI 桩/老树只有 pyray（这里只用到 Rectangle）
  import pyray as rl

from openpilot.common.params import Params
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.list_view import button_item, text_item
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.system.ui.lib.multilang import tr, tr_noop
from openpilot.selfdrive.ui.ui_state import ui_state

STOCK_ID = "stock"
MAX_ROWS = 12

DESC = {
  "Models": tr_noop("选择模型后会在后台下载并校验 SHA256，完成后自动切换。"
                    "模型在 modeld 下一次进入行车状态时加载；行车中切换不会打断当前模型。"),
  "Refresh": tr_noop("从服务器重新拉取模型列表（默认 https://119.29.232.132:8787/epl/models.json，"
                     "可用参数 EplModelCatalogUrl 覆盖）。"),
  "Stock": tr_noop("切回 openpilot 自带的官方模型；已下载的模型文件会保留，方便再切回来。"),
  "ClearCache": tr_noop("删除未使用模型的目录和未完成的下载缓存（.cache），释放存储空间。"
                        "当前正在使用的模型不受影响；下载进行中时不可清理。"),
}


def _epl_models():
  """源树里模块在 src/features/models/，装进树后在 controls/lib/；都按树内路径统一导入。"""
  from openpilot.selfdrive.controls.lib import epl_models as em
  return em


class ModelsLayout(Widget):
  def __init__(self):
    super().__init__()
    self._params = Params()
    self._frame = 0
    self._note = ""
    self._entries = []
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

    try:
      self._root_path = _epl_models().default_root()
    except Exception:
      self._root_path = ""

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

    self._rows = []
    for i in range(MAX_ROWS):
      row = button_item(
        lambda i=i: self._row_title(i),
        lambda i=i: self._row_button(i),
        lambda i=i: self._row_desc(i),
        callback=lambda i=i: self._on_row(i),
        enabled=lambda i=i: self._row_enabled(i),
      )
      row.set_visible(False)
      self._rows.append(row)

    # 分组卡片：第一组 = 当前模型/状态/刷新；第二组 = 可用模型…/官方内置（stock 是组尾的 break）
    self._scroller = Scroller(
      [self._current, self._status, self._refresh_btn, self._cache, self._clear_btn]
      + self._rows + [self._stock],
      line_separator=True, spacing=0,
      group_breaks=[self._clear_btn, self._stock],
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
    self._installed = {}
    self._installed_at = 0.0

  def _entry(self, i: int):
    if 0 <= i < len(self._entries) and i < MAX_ROWS:
      return self._entries[i]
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
      return tr("正在下载 {name}：{pct}").format(
        name=self._name_of(self._downloading), pct=_pct(self._progress))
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
    if len(self._entries) > MAX_ROWS:
      text += tr("，仅显示前 {n} 个").format(n=MAX_ROWS)
    return text

  def _stock_button(self) -> str:
    if self._active in ("", STOCK_ID):
      return tr("当前")
    return tr("切换")

  def _row_title(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    return f"{e.name} ({e.version})" if e.version else e.name

  def _row_button(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    if self._active == e.id:
      return tr("当前")
    if self._downloading == e.id:
      return _pct(self._progress)
    if self._installed.get(e.id):
      return tr("切换")
    return tr("下载")

  def _row_desc(self, i: int) -> str:
    e = self._entry(i)
    if e is None:
      return ""
    try:
      size = _epl_models().human_size(e.total_size)
    except Exception:
      size = ""
    if e.description and size:
      return f"{e.description} · {size}"
    if e.description:
      return e.description
    return tr("大小 {s}").format(s=size) if size else ""

  def _row_enabled(self, i: int) -> bool:
    e = self._entry(i)
    if e is None:
      return False
    if self._active == e.id or self._downloading == e.id:
      return False
    return True

  # ------------------------------------------------------------ 刷新

  def _refresh(self) -> None:
    self._active = self._str_param("EplModelActive") or STOCK_ID
    self._downloading = self._str_param("EplModelDownloading")
    self._error = self._str_param("EplModelError")
    self._progress = self._int_param("EplModelProgress")
    self._reload_if_changed()

    now = time.monotonic()
    dirty = (self._downloading != self._prev_downloading) or (now - self._installed_at >= 3.0)
    if dirty:
      self._prev_downloading = self._downloading
      self._installed_at = now
      self._installed = {}
      try:
        em = _epl_models()
        for e in self._entries[:MAX_ROWS]:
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
      row.set_visible(i < len(self._entries) and i < MAX_ROWS)

  # ------------------------------------------------------------ 回调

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


def _pct(pct) -> str:
  try:
    p = int(pct)
  except (TypeError, ValueError):
    p = 0
  return f"{max(0, min(100, p))}%"
