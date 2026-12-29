"""EasyPilot 模型选择器的纯逻辑层（只依赖标准库，不 import openpilot）。

负责三件事：
  1. 解析/校验服务器下发的模型列表（catalog.json）——schema 见 docs/25；
  2. 校验本地安装：模型目录里的 manifest.json + 文件大小（sha256 在安装时已经算过）；
  3. 给 modeld / 设置页提供路径与状态判断。

模型列表里的相对 URL 一律相对于 catalog.json 的位置解析，所以整个发布目录
（models.json + models/<id>/*.pkl）可以整体搬到任何 URL 前缀下。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import dataclass, field
from urllib.parse import urljoin

DEFAULT_CATALOG_URL = "https://119.29.232.132:8787/epl/models.json"
PIPELINE = "openpilot-0.10"            # 实车 0.10.3 modeld 的 vision/policy 分体管线
STOCK_ID = "stock"                     # 官方内置模型的保留 id
VISION_PKL = "driving_vision_tinygrad.pkl"
POLICY_PKL = "driving_policy_tinygrad.pkl"
VISION_METADATA = "driving_vision_metadata.pkl"
POLICY_METADATA = "driving_policy_metadata.pkl"
# 0.10.x modeld 启动时必须同时拿到四件套，缺任何一个都只能回落官方内置模型。
REQUIRED_FILES = (VISION_PKL, POLICY_PKL, VISION_METADATA, POLICY_METADATA)
# 供旧调用/展示用的主文件名（0.10.x 以 vision 为主入口）。
MAIN_PKL = VISION_PKL
# resolve_model_paths() 返回字典的键与文件顺序一一对应。
MODEL_PATH_KEYS = ("vision_pkl", "policy_pkl", "vision_metadata", "policy_metadata")

SCHEMA = 1
MAX_MODELS = 64
MAX_FILES_PER_MODEL = 16
MAX_FILE_BYTES = 2 * 1024 ** 3         # 单文件 2 GB
MAX_TOTAL_BYTES = 4 * 1024 ** 3        # 单个模型 4 GB
MAX_NAME_LEN = 80
MAX_VERSION_LEN = 40
MAX_DESC_LEN = 500
MAX_DATE_LEN = 40
MAX_CAR_LEN = 64
MAX_CARS = 32
CATALOG_CACHE_NAME = "catalog.json"
STATE_NAME = "state.json"
CACHE_DIR_NAME = ".cache"

PARAM_FAVORITES = "EplModelFavorites"
PARAM_FILTER = "EplModelFilter"

MODEL_FILTER_ALL = 0
MODEL_FILTER_FAVORITE = 1
MODEL_FILTER_MATCH = 2
MODEL_FILTER_MAX = MODEL_FILTER_MATCH
MODEL_FILTER_LABELS = ("全部", "收藏", "匹配本车")

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class CatalogError(ValueError):
  """模型列表格式不合法。"""


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class ModelEntry:
    id: str
    name: str
    description: str = ""
    version: str = ""
    files: tuple[ModelFile, ...] = field(default_factory=tuple)
    updated_at: str = ""
    cars: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)


# --------------------------------------------------------------------------- 工具

def decode_str(value) -> str:
    """Params 的 get() 在不同版本可能给 str / bytes / int / None，统一成 str。"""
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", "replace").strip()
    return str(value).strip()


def safe_model_id(model_id) -> bool:
    model_id = decode_str(model_id)
    return bool(ID_RE.match(model_id)) and model_id != STOCK_ID


def default_root() -> str:
    """设备上是 /data/media/0/easypilot/models；PC/测试可用 EPL_MODELS_ROOT 覆盖。"""
    env = os.environ.get("EPL_MODELS_ROOT", "").strip()
    if env:
        return env
    try:
        from openpilot.system.hardware import HARDWARE
        realdata = HARDWARE.log_root().rstrip("/")
        return os.path.join(os.path.dirname(realdata), "easypilot", "models")
    except Exception:
        return "/data/media/0/easypilot/models"


def human_size(n: int) -> str:
    n = max(0, int(n or 0))
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n_f = n / 1024.0
        if n_f < 1024.0 or unit == "TB":
            return f"{n_f:.1f} {unit}"
        n = int(n_f)
    return f"{n} B"


def format_progress_pct(pct) -> str:
    try:
        p = int(pct)
    except (TypeError, ValueError):
        p = 0
    return f"{max(0, min(100, p))}%"


# --------------------------------------------------------------------------- catalog

def _parse_entry(raw, idx: int, base_url: str, seen_ids: set) -> ModelEntry:
    if not isinstance(raw, dict):
        raise CatalogError(f"models[{idx}] 必须是对象")

    model_id = decode_str(raw.get("id"))
    if not ID_RE.match(model_id):
        raise CatalogError(f"models[{idx}].id 不合法: {model_id!r}")
    if model_id == STOCK_ID:
        raise CatalogError(f"models[{idx}].id 不能使用保留名 {STOCK_ID}")
    if model_id in seen_ids:
        raise CatalogError(f"models[{idx}].id 重复: {model_id}")
    seen_ids.add(model_id)

    name = decode_str(raw.get("name"))
    if not name or len(name) > MAX_NAME_LEN:
        raise CatalogError(f"模型 {model_id} 的 name 为空或超过 {MAX_NAME_LEN} 字")
    version = decode_str(raw.get("version"))
    if len(version) > MAX_VERSION_LEN:
        raise CatalogError(f"模型 {model_id} 的 version 超过 {MAX_VERSION_LEN} 字")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise CatalogError(f"模型 {model_id} 的 description 必须是字符串")
    description = description.strip()
    if len(description) > MAX_DESC_LEN:
        raise CatalogError(f"模型 {model_id} 的 description 超过 {MAX_DESC_LEN} 字")

    # 可选元数据（向后兼容：老 catalog 没有这两个字段也能正常解析）
    raw_date = raw.get("updated_at", raw.get("date", ""))
    if raw_date is None:
        raw_date = ""
    if not isinstance(raw_date, str):
        raise CatalogError(f"模型 {model_id} 的 updated_at 必须是字符串")
    updated_at = raw_date.strip()
    if len(updated_at) > MAX_DATE_LEN:
        raise CatalogError(f"模型 {model_id} 的 updated_at 超过 {MAX_DATE_LEN} 字")

    raw_cars = raw.get("cars", [])
    if raw_cars is None:
        raw_cars = []
    if not isinstance(raw_cars, list):
        raise CatalogError(f"模型 {model_id} 的 cars 必须是数组")
    if len(raw_cars) > MAX_CARS:
        raise CatalogError(f"模型 {model_id} 的 cars 超过 {MAX_CARS} 个")
    cars: list[str] = []
    for cidx, rc in enumerate(raw_cars):
        car = decode_str(rc)
        if not car or len(car) > MAX_CAR_LEN:
            raise CatalogError(f"模型 {model_id} 的 cars[{cidx}] 为空或超过 {MAX_CAR_LEN} 字")
        car = car.upper()
        if car not in cars:
            cars.append(car)

    raw_files = raw.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise CatalogError(f"模型 {model_id} 没有 files")
    if len(raw_files) > MAX_FILES_PER_MODEL:
        raise CatalogError(f"模型 {model_id} 的文件超过 {MAX_FILES_PER_MODEL} 个")

    files: list[ModelFile] = []
    seen_files: set[str] = set()
    total = 0
    for fidx, rf in enumerate(raw_files):
        if not isinstance(rf, dict):
            raise CatalogError(f"模型 {model_id} 的 files[{fidx}] 必须是对象")
        fname = decode_str(rf.get("name"))
        if not FILE_RE.match(fname):
            raise CatalogError(f"模型 {model_id} 的文件名不合法: {fname!r}")
        if fname in seen_files:
            raise CatalogError(f"模型 {model_id} 的文件名重复: {fname}")
        seen_files.add(fname)

        raw_url = decode_str(rf.get("url"))
        if not raw_url:
            raise CatalogError(f"模型 {model_id} 的文件 {fname} 缺少 url")
        resolved = urljoin(base_url, raw_url)
        if not resolved.lower().startswith(("http://", "https://")):
            raise CatalogError(f"模型 {model_id} 的文件 {fname} 不是 http(s) URL: {raw_url!r}")

        sha = decode_str(rf.get("sha256")).lower()
        if not SHA256_RE.match(sha):
            raise CatalogError(f"模型 {model_id} 的文件 {fname} 的 sha256 不合法")
        size = rf.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise CatalogError(f"模型 {model_id} 的文件 {fname} 的 size 必须是正整数")
        if size > MAX_FILE_BYTES:
            raise CatalogError(f"模型 {model_id} 的文件 {fname} 超过 {human_size(MAX_FILE_BYTES)}")
        total += size
        files.append(ModelFile(name=fname, url=resolved, sha256=sha, size=size))

    if total > MAX_TOTAL_BYTES:
        raise CatalogError(f"模型 {model_id} 总大小超过 {human_size(MAX_TOTAL_BYTES)}")
    missing = [name for name in REQUIRED_FILES if name not in seen_files]
    if missing:
        raise CatalogError(f"模型 {model_id} 缺少 0.10.x 模型文件: {', '.join(missing)}")

    return ModelEntry(id=model_id, name=name, description=description,
                      version=version, files=tuple(files),
                      updated_at=updated_at, cars=tuple(cars))


def parse_catalog(data, base_url: str = DEFAULT_CATALOG_URL) -> list[ModelEntry]:
    """解析 catalog JSON；任何不合法都抛 CatalogError（不让坏条目混进 UI）。"""
    if not isinstance(data, dict):
        raise CatalogError("模型列表顶层必须是对象")
    schema = data.get("schema", SCHEMA)
    if schema != SCHEMA:
        raise CatalogError(f"不支持的模型列表版本: {schema!r}")
    pipeline = data.get("pipeline", PIPELINE)
    if pipeline != PIPELINE:
        raise CatalogError(f"模型列表不是 {PIPELINE} 管线: {pipeline!r}")
    raw_models = data.get("models")
    if not isinstance(raw_models, list) or not raw_models:
        raise CatalogError("models 必须是非空数组")
    if len(raw_models) > MAX_MODELS:
        raise CatalogError(f"models 条目超过 {MAX_MODELS} 个")

    seen: set[str] = set()
    return [_parse_entry(raw, i, base_url, seen) for i, raw in enumerate(raw_models)]


def load_catalog_cache(root: str) -> dict | None:
    """读取 <root>/catalog.json 缓存包：{catalog_url, fetched_at, data}。"""
    cache = read_json(os.path.join(root, CATALOG_CACHE_NAME))
    if not isinstance(cache, dict) or not isinstance(cache.get("data"), dict):
        return None
    return cache


def load_cached_catalog(root: str) -> list[ModelEntry]:
    """给 UI 用的宽松读法：缓存缺失/损坏/格式不对都返回空列表。"""
    cache = load_catalog_cache(root)
    if cache is None:
        return []
    try:
        return parse_catalog(cache["data"], decode_str(cache.get("catalog_url")) or DEFAULT_CATALOG_URL)
    except CatalogError:
        return []


# --------------------------------------------------------------------------- 收藏 / 筛选 / 元数据

def parse_favorites(raw) -> tuple[str, ...]:
    """Params 里的逗号分隔收藏 id -> 去重、只保留合法 id（保持顺序）。"""
    text = decode_str(raw)
    out: list[str] = []
    for part in text.split(","):
        mid = part.strip()
        if safe_model_id(mid) and mid not in out:
            out.append(mid)
    return tuple(out)


def format_favorites(ids) -> str:
    out: list[str] = []
    for mid in ids or ():
        mid = decode_str(mid)
        if safe_model_id(mid) and mid not in out:
            out.append(mid)
    return ",".join(out)


def is_favorite(raw, model_id) -> bool:
    return decode_str(model_id) in parse_favorites(raw)


def toggle_favorite(raw, model_id) -> str:
    """切换收藏状态，返回可直接写回 `EplModelFavorites` 的字符串。"""
    mid = decode_str(model_id)
    favs = list(parse_favorites(raw))
    if not safe_model_id(mid):
        return format_favorites(favs)
    if mid in favs:
        favs.remove(mid)
    else:
        favs.append(mid)
    return format_favorites(favs)


def normalize_updated_at(raw) -> str:
    """把 ISO 时间/日期规范成显示用 YYYY-MM-DD；认不出则原样返回。"""
    text = decode_str(raw)
    if not text:
        return ""
    head = text.split("T", 1)[0].split(" ", 1)[0]
    parts = head.split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        y, m, d = parts
        if len(y) == 4 and len(m) in (1, 2) and len(d) in (1, 2):
            return f"{y}-{int(m):02d}-{int(d):02d}"
    return text[:MAX_DATE_LEN]


def updated_text(entry: ModelEntry) -> str:
    date = normalize_updated_at(entry.updated_at)
    return f"更新 {date}" if date else ""


def car_match_label(entry: ModelEntry, current_car) -> str:
    """车型匹配标记：没有 cars 信息返回空串；当前车型未知也不乱标。"""
    car = decode_str(current_car).upper()
    if not entry.cars or not car:
        return ""
    return "匹配本车" if car in entry.cars else "不匹配"


def filter_entries(entries, mode, favorites_raw="", current_car=""):
    """按 全部/收藏/匹配本车 过滤；非法 mode 当全部。返回新列表不修改输入。"""
    try:
        mode = int(mode or 0)
    except (TypeError, ValueError):
        mode = MODEL_FILTER_ALL
    if mode < MODEL_FILTER_ALL or mode > MODEL_FILTER_MAX:
        mode = MODEL_FILTER_ALL
    entries = list(entries)
    if mode == MODEL_FILTER_ALL:
        return entries
    if mode == MODEL_FILTER_FAVORITE:
        favs = set(parse_favorites(favorites_raw))
        return [e for e in entries if e.id in favs]
    car = decode_str(current_car).upper()
    if not car:
        return []
    return [e for e in entries if car in e.cars]


# --------------------------------------------------------------------------- 本地文件

def model_dir(root: str, model_id: str) -> str:
    if not safe_model_id(model_id):
        raise ValueError(f"非法的模型 id: {model_id!r}")
    return os.path.join(root, decode_str(model_id))


def cache_dir(root: str, model_id: str) -> str:
    if not safe_model_id(model_id):
        raise ValueError(f"非法的模型 id: {model_id!r}")
    return os.path.join(root, CACHE_DIR_NAME, decode_str(model_id))


def manifest_path(root: str, model_id: str) -> str:
    return os.path.join(model_dir(root, model_id), "manifest.json")


def read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json_atomic(path: str, obj) -> None:
    """写临时文件 → fsync → os.replace；掉电时不会留下半个 JSON。"""
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sha256_file(path: str, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def verify_file(path: str, sha256: str, size: int) -> bool:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) != int(size):
            return False
        return sha256_file(path) == decode_str(sha256).lower()
    except OSError:
        return False


def build_manifest(entry: ModelEntry, installed_at: int) -> dict:
    return {
        "schema": SCHEMA,
        "id": entry.id,
        "name": entry.name,
        "version": entry.version,
        "installed_at": int(installed_at),
        "files": [{"name": f.name, "sha256": f.sha256, "size": f.size} for f in entry.files],
    }


def read_manifest(root: str, model_id: str) -> dict | None:
    try:
        m = read_json(manifest_path(root, model_id))
    except (ValueError, OSError):
        return None
    return m if isinstance(m, dict) else None


def is_installed(root: str, entry: ModelEntry) -> bool:
    """manifest 与列表条目一致（文件名/sha256/size 全对）且文件都在、大小对。

    sha256 在下载时校验过，这里不重复烧 CPU；如果文件被手动替换成同样大小，
    下次重新点安装会因为 manifest 的 sha 对不上列表而重新下载校验。
    """
    manifest = read_manifest(root, entry.id)
    if not manifest or manifest.get("id") != entry.id:
        return False
    mfiles = manifest.get("files")
    if not isinstance(mfiles, list) or len(mfiles) != len(entry.files):
        return False
    by_name = {}
    for mf in mfiles:
        if not isinstance(mf, dict):
            return False
        by_name[decode_str(mf.get("name"))] = mf
    directory = model_dir(root, entry.id)
    for f in entry.files:
        mf = by_name.get(f.name)
        if mf is None:
            return False
        if decode_str(mf.get("sha256")).lower() != f.sha256.lower():
            return False
        if mf.get("size") != f.size:
            return False
        path = os.path.join(directory, f.name)
        try:
            if not os.path.isfile(path) or os.path.getsize(path) != f.size:
                return False
        except OSError:
            return False
    return True


def resolve_active_dir(active_id, root: str | None = None) -> str | None:
    """EplModelActive → 自定义模型目录；内置/非法/目录缺失/四件套不全都返回 None。

    0.10.x modeld 启动时必须同时有 vision/policy 的 pkl 与 metadata，少任何一个
    都宁可回落官方内置模型，也不能让 modeld 半途起不来。
    """
    model_id = decode_str(active_id)
    if not model_id or model_id == STOCK_ID or not ID_RE.match(model_id):
        return None
    base = root or default_root()
    d = os.path.join(base, model_id)
    try:
        if os.path.isdir(d) and all(os.path.isfile(os.path.join(d, name)) for name in REQUIRED_FILES):
            return d
    except OSError:
        return None
    return None


def resolve_model_paths(active_id, root: str | None = None) -> dict[str, str] | None:
    """EplModelActive → 0.10.x modeld 四件套绝对路径；不可用时返回 None。"""
    d = resolve_active_dir(active_id, root)
    if d is None:
        return None
    return {key: os.path.join(d, name) for key, name in zip(MODEL_PATH_KEYS, REQUIRED_FILES)}


# --------------------------------------------------------------------------- 清理缓存

def _dir_stats(path: str) -> tuple[int, int]:
    """(文件数, 总字节)；不存在返回 (0, 0)；不跟随符号链接。"""
    files = 0
    total = 0
    try:
        if not os.path.isdir(path) or os.path.islink(path):
            return 0, 0
        for base, dirs, names in os.walk(path):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
            for name in names:
                p = os.path.join(base, name)
                try:
                    if not os.path.islink(p) and os.path.isfile(p):
                        files += 1
                        total += os.path.getsize(p)
                except OSError:
                    pass
    except OSError:
        pass
    return files, total


def unused_model_bytes(root: str, active_id) -> dict:
    """可清理空间统计：未使用模型目录（排除当前模型/stock/非模型文件）+ .cache。

    返回 {"files", "bytes", "models": [未使用 id], "cache_bytes"}。只读，不删除。
    """
    active = decode_str(active_id)
    cache_files, cache_bytes = _dir_stats(os.path.join(root, CACHE_DIR_NAME))
    files, total = cache_files, cache_bytes
    models: list[str] = []
    try:
        entries = sorted(os.listdir(root)) if os.path.isdir(root) else []
    except OSError:
        entries = []
    for name in entries:
        if name in (CACHE_DIR_NAME, CATALOG_CACHE_NAME, STATE_NAME, STOCK_ID, active):
            continue
        if not ID_RE.match(name):
            continue
        p = os.path.join(root, name)
        if os.path.islink(p) or not os.path.isdir(p):
            continue
        f, b = _dir_stats(p)
        models.append(name)
        files += f
        total += b
    return {"files": files, "bytes": total, "models": models, "cache_bytes": cache_bytes}


def clear_unused_models(root: str, active_id) -> dict:
    """删除未使用模型目录与 .cache 下载缓存；当前模型与目录外内容不动。

    返回 {"removed_models": [...], "files": n, "bytes": 释放字节数}。
    """
    st = unused_model_bytes(root, active_id)
    removed: list[str] = []
    freed = 0
    for name in st["models"]:
        p = os.path.join(root, name)
        _, size = _dir_stats(p)
        try:
            shutil.rmtree(p)
            removed.append(name)
            freed += size
        except OSError:
            pass
    cache_path = os.path.join(root, CACHE_DIR_NAME)
    if os.path.isdir(cache_path) and not os.path.islink(cache_path):
        try:
            shutil.rmtree(cache_path, ignore_errors=True)
            freed += st["cache_bytes"]
        except OSError:
            pass
    return {"removed_models": removed, "files": st["files"], "bytes": freed}
