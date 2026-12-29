"""NNLC（神经网络横向控制）纯逻辑：模型校验、内置/市场路径解析、市场缓存。

这个模块不依赖 openpilot/cereal，只做文件与 JSON 级别的事，方便在 PC 上
直接跑单元测试；控制回路用 `epl_nnlc_model.py` / `epl_nnlc_control.py`。

模型文件约定（与 sunnypilot NNLC JSON 一致）：
  - 18 个输入：v_ego、desired_lateral_accel、friction_input、roll，
    过去/未来 0.3~1.5s 的 desired_lateral_accel 与 roll；
  - 1 个输出：归一化横向扭矩（-1..1 空间）；
  - 若干层 _W/_b，激活函数 σ/sigmoid/identity。

内置模型：`opendbc_repo/opendbc/car/*/nnlc_weights/<CAR_FINGERPRINT>.json`
（本仓库只放比亚迪唐 `BYD_TANG_DMI_21.json`；其他车型没有内置文件就不可用，
用户可在 NNLC 市场下载同车型模型后使用）。

市场模型：`<root>/models/<id>.json` + `<id>.meta.json`；缓存目录
`<root>/catalog.json`，上传目录 `<root>/import/`。
"""

from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import re
import time

EXPECTED_INPUT_VARS = [
    "v_ego", "desired_lateral_accel", "friction_input", "roll",
    "desired_lateral_accel_tm03", "desired_lateral_accel_tm02", "desired_lateral_accel_tm01",
    "desired_lateral_accel_tp03", "desired_lateral_accel_tp06",
    "desired_lateral_accel_tp10", "desired_lateral_accel_tp15",
    "roll_tm03", "roll_tm02", "roll_tm01",
    "roll_tp03", "roll_tp06", "roll_tp10", "roll_tp15",
]
EXPECTED_INPUT_SIZE = len(EXPECTED_INPUT_VARS)
MAX_MODEL_BYTES = 256 * 1024
BUILTIN_ID = "builtin"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SAFE_CAR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class ModelValidationError(ValueError):
    """模型 JSON 不符合 NNLC 结构（上传/加载前校验失败）。"""


def default_root(root: str = "") -> str:
    """设备上是 /data/media/0/easypilot/nnlc；测试可用 EPL_NNLC_ROOT 覆盖。"""
    if root:
        return root
    env = os.environ.get("EPL_NNLC_ROOT", "").strip()
    if env:
        return env
    try:
        from .epl_models import default_root as models_root
    except Exception:
        try:
            from epl_models import default_root as models_root
        except Exception:
            models_root = None
    if models_root is not None:
        try:
            return os.path.join(os.path.dirname(models_root()), "nnlc")
        except Exception:
            pass
    return "/data/media/0/easypilot/nnlc"


def _repo_root_from_here() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    # 运行树：<repo>/selfdrive/controls/lib/epl_nnlc.py
    if os.path.basename(here) == "lib" and os.path.basename(os.path.dirname(here)) == "controls":
        return os.path.abspath(os.path.join(here, "..", "..", ".."))
    # 源码仓：<epl>/src/features/nnlc/epl_nnlc.py
    return os.path.abspath(os.path.join(here, "..", "..", "..", ".."))


def default_builtin_dir() -> str:
    env = os.environ.get("EPL_NNLC_BUILTIN_DIR", "").strip()
    if env:
        return env
    repo = _repo_root_from_here()
    candidate = os.path.join(repo, "opendbc_repo", "opendbc", "car")
    if os.path.isdir(candidate):
        return candidate
    return os.path.join(repo, "opendbc", "car")


def find_builtin_path(car_fingerprint: str, builtin_dir: str = "") -> str | None:
    """按车型指纹精确找内置 NNLC JSON；找不到返回 None（该车型不可用）。"""
    car = (car_fingerprint or "").strip()
    if not car or not SAFE_CAR.match(car):
        return None
    base = builtin_dir or default_builtin_dir()
    if not base:
        return None
    direct = os.path.join(base, car + ".json")
    if os.path.isfile(direct):
        return direct
    patterns = [
        os.path.join(base, "*", "nnlc_weights", car + ".json"),
        os.path.join(base, "car", "*", "nnlc_weights", car + ".json"),
    ]
    for pat in patterns:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


def parse_active(active: str) -> tuple[str, str]:
    """把 EplNnlcActive 解析成 ('builtin', '') 或 ('market', '<id>')。"""
    raw = (active or "").strip()
    if not raw or raw == BUILTIN_ID:
        return BUILTIN_ID, ""
    if raw.startswith("market:"):
        mid = raw[len("market:"):].strip()
        return ("market", mid) if mid else (BUILTIN_ID, "")
    # 兼容直接写 id 的旧调试值
    return ("market", raw) if SAFE_ID.match(raw) else (BUILTIN_ID, "")


def model_path(root: str, model_id: str) -> str:
    safe = model_id if SAFE_ID.match(model_id or "") else "invalid"
    return os.path.join(root, "models", safe + ".json")


def meta_path(root: str, model_id: str) -> str:
    safe = model_id if SAFE_ID.match(model_id or "") else "invalid"
    return os.path.join(root, "models", safe + ".meta.json")


def _read_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _finite_number(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))


def _flat_numbers(value, label: str) -> list[float]:
    """接受 [[...], ...] 或 [...]，递归展开为一维 float 列表。"""
    out: list[float] = []
    stack = [value]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list) or isinstance(cur, tuple):
            for item in reversed(cur):
                stack.append(item)
        else:
            if not _finite_number(cur):
                raise ModelValidationError(f"{label}: 含非数值或非有限值")
            out.append(float(cur))
    return out


def _matrix_shape(value, label: str) -> tuple[int, int, list[float]]:
    if not isinstance(value, list) or not value:
        raise ModelValidationError(f"{label}: 不是二维矩阵")
    rows = len(value)
    cols = None
    flat: list[float] = []
    for i, row in enumerate(value):
        if not isinstance(row, list) or not row:
            raise ModelValidationError(f"{label}: 第 {i} 行不是数组")
        if cols is None:
            cols = len(row)
        elif len(row) != cols:
            raise ModelValidationError(f"{label}: 各行长度不一致")
        flat.extend(_flat_numbers(row, label))
    return rows, int(cols or 0), flat


def _bias_shape(value, label: str, out_dim: int) -> list[float]:
    flat = _flat_numbers(value, label)
    if len(flat) != out_dim:
        raise ModelValidationError(f"{label}: 长度 {len(flat)}，应为 {out_dim}")
    return flat


def validate_model_dict(obj) -> dict:
    """严格校验一个 NNLC 模型字典；通过返回原 dict，否则抛 ModelValidationError。"""
    if not isinstance(obj, dict):
        raise ModelValidationError("模型根节点必须是 JSON 对象")
    try:
        raw = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ModelValidationError(f"模型不是合法 JSON 数值: {exc}") from exc
    if len(raw) > MAX_MODEL_BYTES:
        raise ModelValidationError(f"模型过大（{len(raw)} > {MAX_MODEL_BYTES} 字节）")

    if obj.get("input_size") != EXPECTED_INPUT_SIZE:
        raise ModelValidationError(f"input_size 必须是 {EXPECTED_INPUT_SIZE}")
    if obj.get("output_size") != 1:
        raise ModelValidationError("output_size 必须是 1")
    if list(obj.get("input_vars") or []) != EXPECTED_INPUT_VARS:
        raise ModelValidationError("input_vars 与 NNLC 18 输入顺序不一致")

    mean = _flat_numbers(obj.get("input_mean"), "input_mean")
    std = _flat_numbers(obj.get("input_std"), "input_std")
    if len(mean) != EXPECTED_INPUT_SIZE:
        raise ModelValidationError(f"input_mean 长度必须是 {EXPECTED_INPUT_SIZE}")
    if len(std) != EXPECTED_INPUT_SIZE:
        raise ModelValidationError(f"input_std 长度必须是 {EXPECTED_INPUT_SIZE}")
    if any(abs(v) > 1e6 for v in mean + std):
        raise ModelValidationError("input_mean/input_std 数值过大")
    if any(v <= 1e-9 for v in std):
        raise ModelValidationError("input_std 必须为正数")

    layers = obj.get("layers")
    if not isinstance(layers, list) or not (1 <= len(layers) <= 8):
        raise ModelValidationError("layers 必须是 1..8 层的数组")

    in_dim = EXPECTED_INPUT_SIZE
    total_params = 0
    for idx, layer in enumerate(layers):
        if not isinstance(layer, dict):
            raise ModelValidationError(f"layers[{idx}] 不是对象")
        activation = layer.get("activation")
        if activation not in ("σ", "sigmoid", "identity"):
            raise ModelValidationError(f"layers[{idx}] 激活函数不支持: {activation!r}")
        w_keys = [k for k in layer.keys() if str(k).endswith("_W")]
        b_keys = [k for k in layer.keys() if str(k).endswith("_b")]
        if len(w_keys) != 1 or len(b_keys) != 1:
            raise ModelValidationError(f"layers[{idx}] 必须各有且只有一个 *_W 和 *_b")
        w_rows, w_cols, w_flat = _matrix_shape(layer[w_keys[0]], f"layers[{idx}].W")
        if w_cols != in_dim:
            raise ModelValidationError(
                f"layers[{idx}].W 输入维度 {w_cols} 与上一层输出 {in_dim} 不匹配")
        if w_rows <= 0 or w_rows > 256:
            raise ModelValidationError(f"layers[{idx}].W 输出维度异常: {w_rows}")
        _bias_shape(layer[b_keys[0]], f"layers[{idx}].b", w_rows)
        total_params += w_rows * w_cols + w_rows
        in_dim = w_rows
        if total_params > 200_000:
            raise ModelValidationError("模型参数总量过大")

    if in_dim != 1:
        raise ModelValidationError(f"最后一层输出维度应为 1，实际 {in_dim}")
    return obj


def canonical_bytes(obj) -> bytes:
    """服务端/设备端统一的落盘与 SHA256 编码（紧凑、键排序）。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_model_file(path: str) -> dict:
    if not os.path.isfile(path):
        raise ModelValidationError("模型文件不存在")
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        raise ModelValidationError(f"无法读取模型文件: {exc}") from exc
    if size <= 0 or size > MAX_MODEL_BYTES:
        raise ModelValidationError(f"模型文件大小异常: {size}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise ModelValidationError(f"模型 JSON 解析失败: {exc}") from exc
    return validate_model_dict(obj)


def entry_car_matches(entry: dict, car_fingerprint: str) -> bool:
    return str(entry.get("car") or "") == str(car_fingerprint or "")


def _meta_matches_car(root: str, model_id: str, car_fingerprint: str) -> bool:
    path = meta_path(root, model_id)
    if not os.path.isfile(path):
        return False
    try:
        meta = _read_json(path)
    except (OSError, ValueError):
        return False
    return str(meta.get("car") or "") == str(car_fingerprint or "") and \
        str(meta.get("id") or "") == model_id


def resolve_active(car_fingerprint: str, root: str = "", active: str = "",
                   builtin_dir: str = "") -> dict:
    """解析当前实际可用的 NNLC 模型。

    返回:
      {"source": "market"|"builtin"|"", "id": str, "path": str, "name": str}
    用户选了市场模型但文件缺失/损坏/车型不符时，回退到内置模型（若有）。
    """
    root = default_root(root)
    kind, mid = parse_active(active)
    if kind == "market" and mid and SAFE_ID.match(mid):
        path = model_path(root, mid)
        if os.path.isfile(path) and _meta_matches_car(root, mid, car_fingerprint):
            try:
                load_model_file(path)
                meta = _read_json(meta_path(root, mid))
                return {"source": "market", "id": mid, "path": path,
                        "name": str(meta.get("name") or mid)}
            except (ModelValidationError, OSError, ValueError):
                pass

    builtin = find_builtin_path(car_fingerprint, builtin_dir)
    if builtin:
        try:
            load_model_file(builtin)
            return {"source": "builtin", "id": BUILTIN_ID, "path": builtin,
                    "name": "%s（内置）" % car_fingerprint}
        except ModelValidationError:
            pass
    return {"source": "", "id": "", "path": "", "name": ""}


def catalog_path(root: str) -> str:
    return os.path.join(root, "catalog.json")


def load_catalog(root: str, car_fingerprint: str = "") -> dict:
    """读市场缓存；car 不匹配或无缓存时返回空结构。"""
    path = catalog_path(root)
    try:
        data = _read_json(path)
    except (OSError, ValueError):
        return {"car": car_fingerprint, "fetched_at": 0, "models": []}
    if not isinstance(data, dict):
        return {"car": car_fingerprint, "fetched_at": 0, "models": []}
    if car_fingerprint and str(data.get("car") or "") != car_fingerprint:
        return {"car": car_fingerprint, "fetched_at": 0, "models": []}
    models = data.get("models")
    data["models"] = models if isinstance(models, list) else []
    return data


def write_catalog_atomic(root: str, payload: dict) -> None:
    os.makedirs(root, exist_ok=True)
    path = catalog_path(root)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def import_dir(root: str) -> str:
    return os.path.join(root, "import")


def imported_files(root: str) -> list[str]:
    """导入目录里待发布的 JSON，按修改时间从新到旧。"""
    base = import_dir(root)
    if not os.path.isdir(base):
        return []
    out = []
    for name in os.listdir(base):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(base, name)
        if os.path.isfile(path):
            try:
                out.append((os.path.getmtime(path), path))
            except OSError:
                continue
    return [p for _, p in sorted(out, key=lambda x: x[0], reverse=True)]


def mark_uploaded(root: str, src_path: str) -> str:
    """把已上传的导入文件移到 import/.done/，避免重复发布。"""
    done = os.path.join(import_dir(root), ".done")
    os.makedirs(done, exist_ok=True)
    base = os.path.basename(src_path)
    dst = os.path.join(done, "%d_%s" % (int(time.time()), base))
    try:
        os.replace(src_path, dst)
        return dst
    except OSError:
        return ""
