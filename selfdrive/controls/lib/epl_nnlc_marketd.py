"""EasyPilot NNLC 市场守护进程（manager 进程名 epl_nnlc_marketd，always_run）。

职责：
  - EplNnlcRefresh 变化 → 按当前车型拉市场模型列表，原子写 <root>/catalog.json；
  - EplNnlcLikeRequest 变化 → 点赞/取消点赞（EplNnlcLikeId / EplNnlcLikeWant）；
  - EplNnlcRequest 变化 → 按 EplNnlcWant 切到内置（builtin）或下载并使用市场模型；
  - EplNnlcUpload 变化 → 发布 <root>/import/ 里最新的 JSON 到当前车型市场。

网络 token 复用遥测设备 token（EplLogUploadToken）；没有则自动向同一后端
`/_register` 注册并保存到 EplNnlcToken。服务器地址复用 EplLogUploadUrl 覆盖项。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

try:
  from .epl_nnlc import (
    BUILTIN_ID, MAX_MODEL_BYTES, ModelValidationError, SAFE_ID, canonical_bytes, default_root, import_dir,
    imported_files, load_catalog, load_model_file, mark_uploaded, meta_path,
    model_path, parse_active, resolve_active, sha256_bytes, validate_model_dict,
    write_catalog_atomic,
  )
except ImportError:  # 平铺进 selfdrive/controls/lib 后的导入方式
  from epl_nnlc import (
    BUILTIN_ID, MAX_MODEL_BYTES, ModelValidationError, SAFE_ID, canonical_bytes, default_root, import_dir,
    imported_files, load_catalog, load_model_file, mark_uploaded, meta_path,
    model_path, parse_active, resolve_active, sha256_bytes, validate_model_dict,
    write_catalog_atomic,
  )

DEFAULT_SERVER_URL = "https://119.29.232.132:8787/epl"
TICK_INTERVAL_S = 1.0
HTTP_TIMEOUT_S = 20.0


def default_ca() -> str:
  path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca", "root.crt")
  return path if os.path.exists(path) else ""


def read_str(params, key: str, default: str = "") -> str:
  try:
    v = params.get(key)
  except Exception:
    return default
  if v is None:
    return default
  if isinstance(v, (bytes, bytearray)):
    return v.decode("utf-8", "replace").strip()
  return str(v).strip()


def read_int(params, key: str, default: int = 0) -> int:
  try:
    v = params.get(key)
    if v is None:
      return default
    if isinstance(v, (bytes, bytearray)):
      v = v.decode("utf-8", "replace")
    return int(v)
  except Exception:
    return default


def read_bool(params, key: str, default: bool = False) -> bool:
  raw = read_str(params, key, "")
  if not raw:
    try:
      fn = getattr(params, "get_bool", None)
      if fn is not None:
        return bool(fn(key))
    except Exception:
      pass
    return default
  return raw.lower() in ("1", "true", "yes", "on")


class MarketError(RuntimeError):
  pass


class MarketClient:
  """与 epl_backend `/nnlc/*` 路由对应的最小 HTTP 客户端。"""

  def __init__(self, base_url: str, token: str = "", device: str = "",
               ca: str = "", session=None, timeout: float = HTTP_TIMEOUT_S):
    self.base_url = (base_url or DEFAULT_SERVER_URL).rstrip("/")
    self.token = (token or "").strip()
    self.device = (device or "").strip()
    self.ca = ca or ""
    self.timeout = float(timeout)
    self._session = session
    self._registered = bool(self.token)

  def _session_obj(self):
    if self._session is None:
      import requests
      self._session = requests.Session()
    return self._session

  def _headers(self, auth: bool = True) -> dict:
    out = {"Accept": "application/json"}
    if auth and self.token:
      out["Authorization"] = "Bearer " + self.token
    return out

  def _verify(self):
    return self.ca if self.ca else True

  def _request(self, method: str, path: str, auth: bool = True, **kwargs):
    sess = self._session_obj()
    url = self.base_url + path
    try:
      resp = sess.request(method, url, headers=self._headers(auth),
                          verify=self._verify(), timeout=self.timeout, **kwargs)
    except Exception as exc:  # requests 的异常类型较多，统一转成 MarketError
      raise MarketError(f"网络请求失败: {exc}") from exc
    return resp

  @staticmethod
  def _error_text(resp) -> str:
    try:
      body = resp.json()
      if isinstance(body, dict) and body.get("error"):
        return str(body["error"])
    except Exception:
      pass
    try:
      return str(resp.text or "")[:160]
    except Exception:
      return ""

  def register(self) -> str:
    if not self.device or self.device == "unpaired":
      raise MarketError("缺少 DongleId，无法注册到 NNLC 市场")
    resp = self._request("POST", "/_register", auth=False,
                         json={"dongle_id": self.device, "device": "EasyPilot"})
    if resp.status_code != 200:
      raise MarketError("设备注册失败: " + (self._error_text(resp) or f"HTTP {resp.status_code}"))
    try:
      data = resp.json()
      token = str(data.get("token") or "").strip()
    except Exception:
      token = ""
    if not token:
      raise MarketError("设备注册响应缺少 token")
    self.token = token
    self._registered = True
    return token

  def ensure_token(self, required: bool = False) -> bool:
    if self.token:
      return True
    if not required:
      return False
    self.register()
    return True

  def list_models(self, car: str) -> dict:
    self.ensure_token(required=False)
    resp = self._request("GET", "/nnlc/models", params={"car": car})
    if resp.status_code != 200:
      raise MarketError("拉取 NNLC 市场列表失败: " + (self._error_text(resp) or f"HTTP {resp.status_code}"))
    try:
      data = resp.json()
    except Exception as exc:
      raise MarketError(f"市场列表不是 JSON: {exc}") from exc
    if not isinstance(data, dict):
      raise MarketError("市场列表格式错误")
    models = data.get("models")
    if not isinstance(models, list):
      models = []
    return {"models": models, "car": str(data.get("car") or car)}

  def download(self, model_id: str) -> bytes:
    if not SAFE_ID.match(str(model_id or "")):
      raise MarketError("模型 ID 非法")
    self.ensure_token(required=True)
    resp = self._request("GET", f"/nnlc/models/{model_id}/file")
    if resp.status_code != 200:
      raise MarketError("下载失败: " + (self._error_text(resp) or f"HTTP {resp.status_code}"))
    data = resp.content
    if len(data) > MAX_MODEL_BYTES:
      raise MarketError(f"模型文件过大: {len(data)} > {MAX_MODEL_BYTES}")
    return data

  def upload(self, payload: dict) -> dict:
    self.ensure_token(required=True)
    resp = self._request("POST", "/nnlc/models", json=payload)
    if resp.status_code not in (200, 201):
      raise MarketError("发布失败: " + (self._error_text(resp) or f"HTTP {resp.status_code}"))
    try:
      data = resp.json()
    except Exception as exc:
      raise MarketError(f"发布响应不是 JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}

  def like(self, model_id: str, like: bool) -> dict:
    self.ensure_token(required=True)
    resp = self._request("POST", f"/nnlc/models/{model_id}/like",
                         json={"like": bool(like)})
    if resp.status_code != 200:
      raise MarketError("点赞失败: " + (self._error_text(resp) or f"HTTP {resp.status_code}"))
    try:
      data = resp.json()
    except Exception as exc:
      raise MarketError(f"点赞响应不是 JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _write_atomic(path: str, data: bytes, mode: int = 0o644) -> None:
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = path + ".tmp"
  with open(tmp, "wb") as f:
    f.write(data)
    f.flush()
    try:
      os.fsync(f.fileno())
    except OSError:
      pass
  os.replace(tmp, path)
  try:
    os.chmod(path, mode)
  except OSError:
    pass


class NnlcMarketManager:
  def __init__(self, params, root: str = "", client=None,
               car_provider=None, save_token=None):
    self.params = params
    self.root = default_root(root)
    self.client = client or MarketClient(
      base_url=(read_str(params, "EplLogUploadUrl") or DEFAULT_SERVER_URL),
      token=(read_str(params, "EplNnlcToken") or read_str(params, "EplLogUploadToken")),
      device=(read_str(params, "DongleId") or "unpaired"),
      ca=(read_str(params, "EplLogUploadCa") or default_ca()),
    )
    self._car_provider = car_provider
    self._save_token = save_token or (lambda tok: params.put("EplNnlcToken", tok))
    self._last_refresh = read_int(params, "EplNnlcRefresh", 0)
    self._last_request = read_int(params, "EplNnlcRequest", 0)
    self._last_like = read_int(params, "EplNnlcLikeRequest", 0)
    self._last_upload = read_int(params, "EplNnlcUpload", 0)
    self._last_car = ""

  # ------------------------------------------------------------ 参数与车型

  def _set_notice(self, text: str) -> None:
    try:
      self.params.put("EplNnlcNotice", text)
    except Exception:
      pass

  def _set_error(self, text: str) -> None:
    try:
      self.params.put("EplNnlcError", text)
    except Exception:
      pass

  def current_car(self) -> str:
    if self._car_provider is not None:
      try:
        return str(self._car_provider() or "")
      except Exception:
        return ""
    try:
      raw = self.params.get("CarParamsPersistent")
      if raw:
        from cereal import car as car_mod
        from openpilot.common import messaging
        cp = messaging.log_from_bytes(raw, car_mod.CarParams)
        return str(cp.carFingerprint or "")
    except Exception:
      pass
    return ""

  def _sync_token(self) -> None:
    tok = str(getattr(self.client, "token", "") or "").strip()
    if tok and tok != read_str(self.params, "EplNnlcToken"):
      try:
        self._save_token(tok)
      except Exception:
        pass

  def _require_token(self) -> None:
    fn = getattr(self.client, "ensure_token", None)
    if fn is not None:
      fn(required=True)
    self._sync_token()

  def _optional_token(self) -> None:
    fn = getattr(self.client, "ensure_token", None)
    if fn is not None:
      try:
        fn(required=False)
      except Exception:
        pass
    self._sync_token()

  # ------------------------------------------------------------ 市场列表

  def _fetch_catalog(self, car: str) -> int:
    self._optional_token()
    data = self.client.list_models(car)
    models = []
    for m in data.get("models", []):
      if not isinstance(m, dict):
        continue
      if str(m.get("car") or "") != car:
        continue
      mid = str(m.get("id") or "")
      if not mid:
        continue
      models.append(m)
    write_catalog_atomic(self.root, {
      "schema": 1, "car": car, "fetched_at": int(time.time()), "models": models,
    })
    return len(models)

  # ------------------------------------------------------------ 请求处理

  def _handle_refresh(self, car: str) -> bool:
    req = read_int(self.params, "EplNnlcRefresh", 0)
    if req == self._last_refresh:
      return False
    self._last_refresh = req
    if not car:
      self._set_error("尚未读取到当前车型，无法刷新 NNLC 市场")
      return False
    try:
      n = self._fetch_catalog(car)
      self._set_error("")
      self._set_notice(f"NNLC 市场已刷新：{n} 个 {car} 模型")
      return True
    except Exception as exc:
      self._set_error(str(exc))
      return False

  def _update_cached_like(self, car: str, mid: str, liked: bool, likes: int) -> None:
    cache = load_catalog(self.root, car)
    changed = False
    for m in cache.get("models", []):
      if str(m.get("id") or "") == mid:
        m["liked"] = bool(liked)
        m["likes"] = int(likes)
        changed = True
        break
    if changed:
      cache["car"] = car
      cache.setdefault("fetched_at", int(time.time()))
      write_catalog_atomic(self.root, cache)

  def _handle_like(self, car: str) -> bool:
    req = read_int(self.params, "EplNnlcLikeRequest", 0)
    if req == self._last_like:
      return False
    self._last_like = req
    mid = read_str(self.params, "EplNnlcLikeId")
    want = read_str(self.params, "EplNnlcLikeWant").lower() in ("1", "true", "yes", "on")
    if not mid:
      self._set_error("未指定点赞的 NNLC 模型")
      return False
    try:
      self._require_token()
      data = self.client.like(mid, want)
      liked = bool(data.get("liked", want))
      likes = int(data.get("likes", 0))
      self._update_cached_like(car, mid, liked, likes)
      self._set_error("")
      self._set_notice("已点赞" if liked else "已取消点赞")
      return True
    except Exception as exc:
      self._set_error(str(exc))
      return False

  def _handle_upload(self, car: str) -> bool:
    req = read_int(self.params, "EplNnlcUpload", 0)
    if req == self._last_upload:
      return False
    self._last_upload = req
    if not car:
      self._set_error("尚未读取到当前车型，无法发布 NNLC 模型")
      return False
    files = imported_files(self.root)
    if not files:
      self._set_error(f"导入目录没有 JSON 文件：{import_dir(self.root)}")
      return False
    src = files[0]
    try:
      obj = load_model_file(src)
      name = os.path.splitext(os.path.basename(src))[0].strip() or "NNLC 模型"
      name = name[:48]
      self._require_token()
      data = self.client.upload({"car": car, "name": name, "description": "", "model": obj})
      mark_uploaded(self.root, src)
      self._set_error("")
      if data.get("duplicate"):
        self._set_notice(f"该模型已在市场存在：{name}")
      else:
        self._set_notice(f"已发布到 NNLC 市场：{name}")
      try:
        self._fetch_catalog(car)
      except Exception:
        pass
      return True
    except (ModelValidationError, MarketError) as exc:
      self._set_error(str(exc))
      return False
    except Exception as exc:
      self._set_error(f"发布失败: {exc}")
      return False

  def _install_payload(self, car: str, mid: str, entry: dict, data: bytes) -> str:
    expected = str(entry.get("sha256") or "")
    got = sha256_bytes(data)
    if expected and got != expected:
      raise MarketError(f"下载校验失败：SHA256 不匹配（期望 {expected[:12]}…，实际 {got[:12]}…）")
    try:
      obj = json.loads(data.decode("utf-8"))
    except Exception as exc:
      raise MarketError(f"下载文件不是合法 JSON: {exc}") from exc
    try:
      validate_model_dict(obj)
    except ModelValidationError as exc:
      raise MarketError(f"下载模型校验失败: {exc}") from exc
    if str(entry.get("car") or "") != car:
      raise MarketError("模型车型与当前车型不一致")
    path = model_path(self.root, mid)
    _write_atomic(path, data)
    meta = {
      "id": mid, "car": car, "name": str(entry.get("name") or mid),
      "description": str(entry.get("description") or ""),
      "sha256": got, "size": len(data),
      "downloads": int(entry.get("downloads", 0) or 0),
      "likes": int(entry.get("likes", 0) or 0),
      "uploaded_at": entry.get("uploaded_at", 0),
    }
    _write_atomic(meta_path(self.root, mid),
                  json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
    return path

  def _handle_select(self, car: str) -> bool:
    req = read_int(self.params, "EplNnlcRequest", 0)
    if req == self._last_request:
      return False
    self._last_request = req
    want = read_str(self.params, "EplNnlcWant") or BUILTIN_ID
    if not car:
      self._set_error("尚未读取到当前车型，无法切换 NNLC 模型")
      return False
    kind, mid = parse_active(want)
    if kind == BUILTIN_ID:
      info = resolve_active(car, self.root, active="builtin")
      if info.get("source") != "builtin":
        self._set_error(f"当前车型 {car} 没有内置 NNLC 模型")
        return False
      try:
        self.params.put("EplNnlcActive", "builtin")
      except Exception:
        pass
      self._set_error("")
      self._set_notice("已切换到内置 NNLC 模型")
      return True

    cache = load_catalog(self.root, car)
    entry = next((m for m in cache.get("models", []) if str(m.get("id") or "") == mid), None)
    if entry is None:
      try:
        self._fetch_catalog(car)
        cache = load_catalog(self.root, car)
        entry = next((m for m in cache.get("models", []) if str(m.get("id") or "") == mid), None)
      except Exception as exc:
        self._set_error(str(exc))
        return False
    if entry is None:
      self._set_error("市场列表里没有这个 NNLC 模型")
      return False

    path = model_path(self.root, mid)
    installed = False
    if os.path.isfile(path):
      try:
        load_model_file(path)
        with open(meta_path(self.root, mid), "r", encoding="utf-8") as mf:
          meta = json.load(mf)
        installed = (str(meta.get("car") or "") == car and
                     str(meta.get("sha256") or "") == str(entry.get("sha256") or ""))
      except Exception:
        installed = False

    if not installed:
      try:
        self.params.put("EplNnlcDownloading", mid)
        self.params.put("EplNnlcProgress", 0)
      except Exception:
        pass
      try:
        self._require_token()
        data = self.client.download(mid)
        self._install_payload(car, mid, entry, data)
      except Exception as exc:
        try:
          self.params.put("EplNnlcDownloading", "")
          self.params.put("EplNnlcProgress", 0)
        except Exception:
          pass
        self._set_error(str(exc))
        return False
      try:
        self.params.put("EplNnlcDownloading", "")
        self.params.put("EplNnlcProgress", 100)
      except Exception:
        pass
      # 下载成功顺便刷新下载量
      try:
        self._fetch_catalog(car)
      except Exception:
        pass

    try:
      self.params.put("EplNnlcActive", "market:" + mid)
    except Exception:
      pass
    self._set_error("")
    self._set_notice(f"已切换 NNLC 模型：{entry.get('name') or mid}")
    return True

  def tick(self) -> dict:
    os.makedirs(self.root, exist_ok=True)
    car = self.current_car()
    self._last_car = car
    out = {"refreshed": False, "liked": False, "uploaded": False,
           "selected": False, "error": "", "car": car}
    try:
      # 默认把空 active 明确成 builtin（有内置车型才写）
      if car and not read_str(self.params, "EplNnlcActive"):
        if resolve_active(car, self.root, active="builtin").get("source") == "builtin":
          self.params.put("EplNnlcActive", "builtin")
    except Exception:
      pass

    try:
      out["refreshed"] = self._handle_refresh(car)
    except Exception as exc:
      self._set_error(str(exc))
    try:
      out["liked"] = self._handle_like(car)
    except Exception as exc:
      self._set_error(str(exc))
    try:
      out["uploaded"] = self._handle_upload(car)
    except Exception as exc:
      self._set_error(str(exc))
    try:
      out["selected"] = self._handle_select(car)
    except Exception as exc:
      self._set_error(str(exc))
    out["error"] = read_str(self.params, "EplNnlcError")
    return out


def summary(params, root: str, car: str = "") -> dict:
  root = default_root(root)
  active = read_str(params, "EplNnlcActive") or BUILTIN_ID
  info = resolve_active(car, root, active=active) if car else {"source": "", "id": "", "name": ""}
  cache = load_catalog(root, car)
  files = imported_files(root)
  return {
    "car": car,
    "enabled": bool(read_bool(params, "EplNnlcEnabled", False)),
    "active": active,
    "resolved_source": info.get("source", ""),
    "resolved_id": info.get("id", ""),
    "resolved_name": info.get("name", ""),
    "downloading": read_str(params, "EplNnlcDownloading"),
    "progress": read_int(params, "EplNnlcProgress", 0),
    "error": read_str(params, "EplNnlcError"),
    "notice": read_str(params, "EplNnlcNotice"),
    "models": len(cache.get("models", [])),
    "import_files": [os.path.basename(p) for p in files],
    "root": root,
  }


def open_params():
  from openpilot.common.params import Params
  return Params()


def make_manager(params, root: str = "") -> NnlcMarketManager:
  return NnlcMarketManager(params, root=root)


def loop(manager, ticks: int = 0, interval: float = TICK_INTERVAL_S,
         sleep_fn=time.sleep, log_fn=print) -> int:
  done = 0
  while ticks <= 0 or done < ticks:
    try:
      manager.tick()
    except KeyboardInterrupt:
      break
    except Exception as exc:  # noqa: BLE001 - 守护进程不能因单拍异常退出
      try:
        log_fn(f"epl_nnlc_marketd: {exc!r}")
      except Exception:
        pass
    done += 1
    if ticks > 0 and done >= ticks:
      break
    try:
      sleep_fn(max(0.05, float(interval)))
    except KeyboardInterrupt:
      break
  return done


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(
    description="EasyPilot NNLC 市场守护进程（manager 进程内 always_run）",
  )
  ap.add_argument("--once", action="store_true", help="只跑一拍，打印 JSON 后退出")
  ap.add_argument("--root", default="", help="NNLC 根目录（默认 /data/media/0/easypilot/nnlc）")
  ap.add_argument("--interval", type=float, default=TICK_INTERVAL_S)
  ap.add_argument("--ticks", type=int, default=0)
  args = ap.parse_args(argv)

  params = open_params()
  root = args.root or default_root()
  manager = make_manager(params, root)
  car = manager.current_car()
  if args.once:
    out = manager.tick()
    print(json.dumps({"tick": out, "state": summary(params, root, car)}, ensure_ascii=False))
    return 0
  loop(manager, ticks=args.ticks, interval=args.interval)
  return 0


if __name__ == "__main__":
  sys.exit(main())
