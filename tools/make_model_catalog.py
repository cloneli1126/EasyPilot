#!/usr/bin/env python3
"""从模型发布目录生成 models.json（设备端模型选择器的列表文件）。

发布目录布局（整个目录原样传到服务器 <models_dir>，默认 /var/lib/epl-logs/_models）：

    <publish-dir>/
      models.json                  ← 本脚本生成
      models/
        <id>/
          model.json               ← 可选：{"name": "...", "version": "...", "description": "..."}
          driving_vision_tinygrad.pkl    ← 必需：0.10.x 实车 vision 模型
          driving_policy_tinygrad.pkl    ← 必需：0.10.x 实车 policy 模型
          driving_vision_metadata.pkl    ← 必需：vision metadata
          driving_policy_metadata.pkl    ← 必需：policy metadata

规则：
  * 子目录名就是模型 id（字母数字开头，只含字母数字 . _ -，最长 64；`stock` 是保留名）；
  * 四件套必须齐全，缺任何一个都拒绝生成（0.10.x modeld 启动时需要同时加载它们）；
  * 目录里所有 *.pkl 都会进列表，四件套按固定顺序排在最前，其余按文件名排；
  * 文件 URL 写成相对路径 models/<id>/<file>，设备按 models.json 所在位置解析，
    所以发布目录可以挂在任意 URL 前缀下；
  * 生成后会用设备端同一套规则（src/features/models/epl_models.parse_catalog）校验一遍，
    不合格直接报错退出，不会写出设备拒绝的列表。

用法：
    python tools/make_model_catalog.py <publish-dir>
    python tools/make_model_catalog.py <publish-dir> --check   # 只检查是否最新，不写文件

退出码：0 成功/最新；1 出错或 --check 发现不一致。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "src", "features", "models"))

import epl_models as em  # noqa: E402

CATALOG_NAME = "models.json"
META_NAME = "model.json"


def _read_meta(model_path: str) -> dict:
  path = os.path.join(model_path, META_NAME)
  if not os.path.isfile(path):
    return {}
  try:
    with open(path, "r", encoding="utf-8") as f:
      meta = json.load(f)
  except (OSError, ValueError) as exc:
    raise em.CatalogError(f"{path} 不是合法 JSON：{exc}") from exc
  if not isinstance(meta, dict):
    raise em.CatalogError(f"{path} 顶层必须是对象")
  return meta


def scan(publish_dir: str) -> dict:
  """扫描发布目录，返回 models.json 的数据结构（不含顶层 updated_at）。

  每个模型条目自带：
    * updated_at：model.json 的 updated_at/date 优先，否则取四件套最新 mtime（UTC 日期）；
    * cars：model.json 的 cars（车型指纹数组，可省略；设备端用来显示「匹配本车」）。
  """
  models_dir = os.path.join(publish_dir, "models")
  if not os.path.isdir(models_dir):
    raise em.CatalogError(f"找不到目录：{models_dir}")

  entries = []
  for model_id in sorted(os.listdir(models_dir)):
    if model_id.startswith(".") or model_id.startswith("_"):
      continue
    model_path = os.path.join(models_dir, model_id)
    if not os.path.isdir(model_path):
      continue
    if not em.ID_RE.match(model_id):
      raise em.CatalogError(f"模型目录名不合法：{model_id!r}")
    if model_id == em.STOCK_ID:
      raise em.CatalogError(f"模型目录不能叫保留名 {em.STOCK_ID}")

    meta = _read_meta(model_path)
    name = em.decode_str(meta.get("name")) or model_id
    version = em.decode_str(meta.get("version"))
    description = meta.get("description", "")
    if not isinstance(description, str):
      raise em.CatalogError(f"模型 {model_id} 的 description 必须是字符串")

    files = []
    names = []
    newest_mtime = 0.0
    for fname in sorted(os.listdir(model_path)):
      if fname.startswith(".") or not fname.endswith(".pkl"):
        continue
      if not os.path.isfile(os.path.join(model_path, fname)):
        continue
      if not em.FILE_RE.match(fname):
        raise em.CatalogError(f"模型 {model_id} 里有不合法的文件名：{fname!r}")
      names.append(fname)
    missing = [name for name in em.REQUIRED_FILES if name not in names]
    if missing:
      raise em.CatalogError(f"模型 {model_id} 缺少 0.10.x 模型文件: {', '.join(missing)}")
    # 四件套按固定顺序排在最前，其余按名字排
    required = {name: i for i, name in enumerate(em.REQUIRED_FILES)}
    names.sort(key=lambda n: (required.get(n, len(required)), n))

    for fname in names:
      path = os.path.join(model_path, fname)
      try:
        size = os.path.getsize(path)
        sha = em.sha256_file(path)
        newest_mtime = max(newest_mtime, os.path.getmtime(path))
      except OSError as exc:
        raise em.CatalogError(f"读取 {path} 失败：{exc}") from exc
      if size <= 0:
        raise em.CatalogError(f"{path} 是空文件")
      files.append({
        "name": fname,
        "url": f"models/{model_id}/{fname}",
        "sha256": sha,
        "size": size,
      })

    updated_at = em.decode_str(meta.get("updated_at", meta.get("date", "")))
    if not updated_at:
      updated_at = time.strftime("%Y-%m-%d", time.gmtime(newest_mtime or 0))
    cars = meta.get("cars", [])
    if cars is None:
      cars = []
    entries.append({
      "id": model_id,
      "name": name,
      "version": version,
      "description": description.strip(),
      "updated_at": updated_at,
      "cars": cars,
      "files": files,
    })

  data = {
    "schema": em.SCHEMA,
    "pipeline": em.PIPELINE,
    "models": entries,
  }
  # 用设备端同一套规则自检：schema/大小上限/文件名/主文件/URL 全都过一遍
  em.parse_catalog(data, base_url="https://example.invalid/epl/models.json")
  return data


def _same_models(a: dict, b: dict) -> bool:
  return (a.get("schema") == b.get("schema")
          and a.get("pipeline") == b.get("pipeline")
          and a.get("models") == b.get("models"))


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(
    description="从模型发布目录生成 models.json（设备端模型列表）",
    formatter_class=argparse.RawDescriptionHelpFormatter,
    epilog="布局：<publish-dir>/models/<id>/ 下放 driving_{vision,policy}_{tinygrad,metadata}.pkl（+ 可选 model.json 元数据）",
  )
  ap.add_argument("publish_dir", help="模型发布目录（里面有 models/ 子目录）")
  ap.add_argument("--check", action="store_true",
                  help="只检查现有 models.json 是否与目录一致，不写文件；不一致退出码 1")
  args = ap.parse_args(argv)

  publish_dir = os.path.abspath(args.publish_dir)
  catalog_path = os.path.join(publish_dir, CATALOG_NAME)

  try:
    data = scan(publish_dir)
  except em.CatalogError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    return 1

  if args.check:
    try:
      with open(catalog_path, "r", encoding="utf-8") as f:
        old = json.load(f)
    except (OSError, ValueError) as exc:
      print(f"OUTDATED: 读不到 {catalog_path}（{exc}）")
      return 1
    if not isinstance(old, dict) or not _same_models(old, data):
      print(f"OUTDATED: {catalog_path} 与发布目录不一致，请重新运行本脚本")
      return 1
    print(f"OK: {catalog_path} 是最新的（{len(data['models'])} 个模型）")
    return 0

  out = dict(data)
  out["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
  # 保持字段顺序：schema, pipeline, updated_at, models
  ordered = {
    "schema": out["schema"],
    "pipeline": out["pipeline"],
    "updated_at": out["updated_at"],
    "models": out["models"],
  }
  tmp = catalog_path + f".tmp.{os.getpid()}"
  try:
    with open(tmp, "w", encoding="utf-8") as f:
      json.dump(ordered, f, ensure_ascii=False, indent=2)
      f.write("\n")
      f.flush()
      os.fsync(f.fileno())
    os.replace(tmp, catalog_path)
  except OSError as exc:
    try:
      os.remove(tmp)
    except OSError:
      pass
    print(f"ERROR: 写 {catalog_path} 失败：{exc}", file=sys.stderr)
    return 1

  print(f"wrote {catalog_path}（{len(ordered['models'])} 个模型）")
  for m in ordered["models"]:
    total = sum(f["size"] for f in m["files"])
    ver = f" v{m['version']}" if m["version"] else ""
    print(f"  {m['id']}{ver}: {m['name']} — {len(m['files'])} 个文件 / {em.human_size(total)}")
  return 0


if __name__ == "__main__":
  sys.exit(main())
