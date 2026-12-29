"""EasyPilot 模型选择器的纯逻辑层（只依赖标准库，不 import openpilot）。

模型列表来自 sunnypilot 公共仓库的 driving_models_v25.json（HuggingFace 分发）：
每个 bundle 是一个 SPTGPLN1 chunked pkl，由移植的 modeld_v2（tinygrad）加载。
本模块只负责解析/校验列表、校验本地安装（manifest + sha256）、给设置页和
modeld_v2 提供当前模型信息。

列表里的相对 URL 一律相对于列表文件位置解析；旧的自建四件套 0.10.x 管线
不再支持，由官方内置模型（stock）或 modeld_v2 二选一。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urljoin

DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/sunnypilot/sunnypilot-models/"
    "refs/heads/gh-pages/docs/driving_models_v25.json"
)
PIPELINE = "sunnypilot-2026"           # 移植的 modeld_v2（tinygrad + chunked pkl）管线
SELECTOR_VERSION = 21                  # 对应 v25 列表的 minimum_selector_version=21
STOCK_ID = "stock"                     # 官方内置模型的保留 id
MAIN_PKL = "driving_model_tinygrad.pkl"  # 仅作展示/测试用的默认文件名

SCHEMA = 1
MAX_MODELS = 256
MAX_FILE_BYTES = 2 * 1024 ** 3         # 单文件 2 GB
MAX_TOTAL_BYTES = 4 * 1024 ** 3        # 单个模型 4 GB
MAX_NAME_LEN = 80
MAX_VERSION_LEN = 40
MAX_DESC_LEN = 500
MAX_DATE_LEN = 40
MAX_CAR_LEN = 64
MAX_CARS = 32
MAX_OVERRIDES = 16
CATALOG_CACHE_NAME = "catalog.json"
STATE_NAME = "state.json"
CACHE_DIR_NAME = ".cache"

PARAM_FAVORITES = "EplModelFavorites"
PARAM_FILTER = "EplModelFilter"

MODEL_FILTER_ALL = 0
MODEL_FILTER_FAVORITE = 1
MODEL_FILTER_20HZ = 2
MODEL_FILTER_MATCH = MODEL_FILTER_20HZ      # 旧名保留，语义已改为 20Hz
MODEL_FILTER_MAX = MODEL_FILTER_20HZ
MODEL_FILTER_LABELS = ("全部", "收藏", "20Hz")

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class CatalogError(ValueError):
  """模型列表格式不合法 / 没有任何可用条目。"""


@dataclass(frozen=True)
class ModelFile:
    name: str
    url: str
    sha256: str
    size: int = 0  # 公共列表不提供 size；0 表示未知，下载前用 Range 探测

    @property
    def size_known(self) -> bool:
        return self.size > 0


@dataclass(frozen=True)
class ModelEntry:
    id: str
    name: str
    description: str = ""
    version: str = ""
    files: tuple[ModelFile, ...] = field(default_factory=tuple)
    updated_at: str = ""
    cars: tuple[str, ...] = field(default_factory=tuple)
    pipeline: str = PIPELINE
    is_20hz: bool = False
    generation: int = 0
    overrides: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def size_known(self) -> bool:
        return all(f.size_known for f in self.files)

    @property
    def artifact(self) -> str:
        return self.files[0].name if self.files else ""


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

def _int_field(raw, key, default=0) -> int:
    val = raw.get(key, default)
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str):
        try:
            return int(float(val.strip()))
        except (ValueError, OverflowError):
            return default
    return default


def _slug_id(short_name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", decode_str(short_name)).strip("._-")
    base = base[:48] or "model"
    if base.lower() == STOCK_ID:
        base = "model"
    return base


def _safe_model_id(short_name: str, sha: str, duplicated: bool) -> str:
    base = _slug_id(short_name)
    model_id = f"{base}-{sha[:6]}" if duplicated else base
    if len(model_id) > 63:
        model_id = model_id[:63].rstrip("._-")
    return model_id


def _parse_bundle(raw, idx: int, base_url: str, duplicated_names: set[str]) -> ModelEntry | None:
    """解析单个公共 bundle；不兼容/缺字段的条目直接跳过（公共列表会持续演进）。"""
    if not isinstance(raw, dict):
        return None
    if bool(raw.get("is_big")):
        return None  # 需要外接 GPU 的大模型，C3/车机不显示
    if _int_field(raw, "minimum_selector_version", 0) > SELECTOR_VERSION:
        return None

    runner = decode_str(raw.get("runner")).lower()
    if runner and runner != "tinygrad":
        return None

    short_name = decode_str(raw.get("short_name"))
    name = decode_str(raw.get("display_name")) or short_name
    if not name or len(name) > MAX_NAME_LEN:
        return None

    raw_models = raw.get("models")
    if not isinstance(raw_models, list) or len(raw_models) != 1 or not isinstance(raw_models[0], dict):
        return None
    model = raw_models[0]
    mtype = decode_str(model.get("type")).lower()
    if mtype and mtype != "chunked":
        return None
    artifact = model.get("artifact")
    if not isinstance(artifact, dict):
        return None
    fname = decode_str(artifact.get("file_name"))
    if not FILE_RE.match(fname):
        return None
    uri = artifact.get("download_uri")
    if not isinstance(uri, dict):
        return None
    raw_url = decode_str(uri.get("url"))
    if not raw_url:
        return None
    resolved = urljoin(base_url, raw_url)
    if not resolved.lower().startswith(("http://", "https://")):
        return None
    sha = decode_str(uri.get("sha256")).lower()
    if not SHA256_RE.match(sha):
        return None

    raw_size = uri.get("size")
    if raw_size is None or raw_size == "":
        size = 0
    elif isinstance(raw_size, bool) or not isinstance(raw_size, (int, float)) or int(raw_size) <= 0:
        size = 0
    else:
        size = int(raw_size)
    if size > MAX_FILE_BYTES:
        return None

    generation = max(0, _int_field(raw, "generation", 0))
    is_20hz = bool(raw.get("is_20hz"))

    raw_overrides = raw.get("overrides")
    overrides: list[tuple[str, str]] = []
    folder = ""
    if isinstance(raw_overrides, dict):
        for key, value in list(raw_overrides.items())[:MAX_OVERRIDES]:
            k = decode_str(key)
            v = decode_str(value)
            if k and v:
                overrides.append((k, v))
                if k == "folder" and not folder:
                    folder = v
    folder = folder[:MAX_DESC_LEN]
    description = folder[:MAX_DESC_LEN]

    version = f"g{generation}" if generation else ""
    if len(version) > MAX_VERSION_LEN:
        version = version[:MAX_VERSION_LEN]

    build_time = decode_str(raw.get("build_time"))
    if len(build_time) > MAX_DATE_LEN:
        build_time = build_time[:MAX_DATE_LEN]

    model_id = _safe_model_id(short_name or name, sha, (short_name or name) in duplicated_names)
    if not ID_RE.match(model_id) or model_id == STOCK_ID:
        return None
    return ModelEntry(
        id=model_id,
        name=name,
        description=description,
        version=version,
        files=(ModelFile(name=fname, url=resolved, sha256=sha, size=size),),
        updated_at=build_time,
        cars=(),
        pipeline=PIPELINE,
        is_20hz=is_20hz,
        generation=generation,
        overrides=tuple(overrides),
    )


def parse_catalog(data, base_url: str = DEFAULT_CATALOG_URL) -> list[ModelEntry]:
    """解析公共 driving_models_v25.json；跳过不兼容条目，全部不可用时抛 CatalogError。"""
    if not isinstance(data, dict):
        raise CatalogError("模型列表顶层必须是对象")
    raw_bundles = data.get("bundles")
    if not isinstance(raw_bundles, list) or not raw_bundles:
        raise CatalogError("bundles 必须是非空数组")
    if len(raw_bundles) > MAX_MODELS:
        raise CatalogError(f"bundles 条目超过 {MAX_MODELS} 个")

    short_names = [decode_str(b.get("short_name")) for b in raw_bundles if isinstance(b, dict)]
    counts = Counter(name for name in short_names if name)
    duplicated = {name for name, count in counts.items() if count > 1}

    entries: list[ModelEntry] = []
    seen_ids: set[str] = set()
    total = 0
    for idx, raw in enumerate(raw_bundles):
        entry = _parse_bundle(raw, idx, base_url, duplicated)
        if entry is None:
            continue
        model_id = entry.id
        if model_id in seen_ids:
            # 极小概率：short_name 重复且 sha 前缀相同，追加序号保证唯一。
            suffix = 2
            while f"{model_id}-{suffix}" in seen_ids or len(f"{model_id}-{suffix}") > 63:
                suffix += 1
            model_id = f"{model_id[:60]}-{suffix}"
            entry = ModelEntry(**{**entry.__dict__, "id": model_id})
        total += sum(f.size for f in entry.files)
        if total > MAX_TOTAL_BYTES:
            raise CatalogError(f"模型列表总大小超过 {human_size(MAX_TOTAL_BYTES)}")
        seen_ids.add(model_id)
        entries.append(entry)

    if not entries:
        raise CatalogError("bundles 中没有适用于本机的模型")
    return entries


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
    """公共 v25 列表不含车型标签，保留接口供 UI 调用（返回空串）。"""
    return ""


def filter_entries(entries, mode, favorites_raw="", current_car=""):
    """按 全部/收藏/20Hz 过滤；非法 mode 当全部。返回新列表不修改输入。"""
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
    return [e for e in entries if e.is_20hz]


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


def verify_file(path: str, sha256: str, size: int = 0) -> bool:
    """校验文件存在、sha256 匹配；size>0 时同时校验大小（0 表示大小未知）。"""
    try:
        if not os.path.isfile(path):
            return False
        actual = os.path.getsize(path)
        if size and size > 0 and actual != int(size):
            return False
        if actual <= 0:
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
        "pipeline": entry.pipeline,
        "artifact": entry.artifact,
        "is_20hz": bool(entry.is_20hz),
        "generation": int(entry.generation),
        "overrides": dict(entry.overrides),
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
    """manifest 与列表条目一致（管线/文件名/sha256/size）且文件都在。

    sha256 在下载时校验过，这里不重复烧 CPU；如果文件被手动替换，下次重新
    点安装会因为 manifest 的 sha 对不上列表而重新下载校验。
    """
    manifest = read_manifest(root, entry.id)
    if not manifest or manifest.get("id") != entry.id:
        return False
    if decode_str(manifest.get("pipeline")) != entry.pipeline:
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
        try:
            msize = int(mf.get("size", 0))
        except (TypeError, ValueError):
            return False
        if f.size > 0 and msize != f.size:
            return False
        if f.size == 0 and msize != 0:
            return False
        path = os.path.join(directory, f.name)
        try:
            if not os.path.isfile(path):
                return False
            actual = os.path.getsize(path)
            if actual <= 0 or (f.size > 0 and actual != f.size):
                return False
        except OSError:
            return False
    artifact = decode_str(manifest.get("artifact"))
    if artifact and entry.files and artifact != entry.files[0].name:
        return False
    return True


def active_bundle_info(active_id, root: str | None = None) -> dict | None:
    """EplModelActive → 当前公共模型信息；内置/非法/文件缺失都返回 None。

    modeld_v2 与设置页共用；只有 manifest 标记为 sunnypilot-2026 且模型文件
    存在的目录才会被启用，避免切到半残目录后 modeld_v2 起不来。
    """
    model_id = decode_str(active_id)
    if not model_id or model_id == STOCK_ID or not ID_RE.match(model_id):
        return None
    base = root or default_root()
    directory = os.path.join(base, model_id)
    manifest = read_manifest(base, model_id)
    if not manifest or manifest.get("id") != model_id:
        return None
    if decode_str(manifest.get("pipeline")) != PIPELINE:
        return None
    mfiles = manifest.get("files")
    if not isinstance(mfiles, list) or not mfiles:
        return None
    artifact = decode_str(manifest.get("artifact"))
    if not artifact:
        artifact = decode_str(mfiles[0].get("name")) if isinstance(mfiles[0], dict) else ""
    if not FILE_RE.match(artifact):
        return None
    path = os.path.join(directory, artifact)
    try:
        if not os.path.isfile(path) or os.path.getsize(path) <= 0:
            return None
    except OSError:
        return None
    overrides_raw = manifest.get("overrides")
    overrides = {}
    if isinstance(overrides_raw, dict):
        overrides = {decode_str(k): decode_str(v) for k, v in overrides_raw.items() if k and v}
    try:
        generation = int(manifest.get("generation", 0))
    except (TypeError, ValueError):
        generation = 0
    return {
        "id": model_id,
        "name": decode_str(manifest.get("name")) or model_id,
        "dir": directory,
        "artifact": artifact,
        "path": path,
        "is_20hz": bool(manifest.get("is_20hz")),
        "generation": generation,
        "overrides": overrides,
        "manifest": manifest,
    }


def resolve_active_dir(active_id, root: str | None = None) -> str | None:
    """EplModelActive → 可用的公共模型目录；不可用时返回 None（回落官方内置）。"""
    info = active_bundle_info(active_id, root)
    return info["dir"] if info else None


def active_is_chunked(active_id, root: str | None = None) -> bool:
    """当前选中的是否是 modeld_v2 加载的公共 chunked 模型。"""
    return active_bundle_info(active_id, root) is not None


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
