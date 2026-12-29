#!/usr/bin/env python3
"""NNLC 市场守护进程测试：刷新、下载、内置切换、点赞、发布、错误回退。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

import epl_nnlc as nn
from epl_nnlc_marketd import NnlcMarketManager, summary

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
CAR_FP = "BYD_TANG_DMI_21"
BUILTIN_JSON = os.path.join(REPO, "opendbc_repo", "opendbc", "car", "byd",
                            "nnlc_weights", CAR_FP + ".json")


class FakeParams:
  def __init__(self, **kw):
    self.d = {}
    for k, v in kw.items():
      self.d[k] = str(v)

  def get(self, key):
    return self.d.get(key)

  def put(self, key, value):
    self.d[key] = value if isinstance(value, str) else str(value)

  def get_bool(self, key):
    return str(self.get(key) or "").lower() in ("1", "true", "yes", "on")


class FakeClient:
  def __init__(self, models=None):
    self.token = ""
    self.models = models if models is not None else []
    self.downloads = []
    self.uploads = []
    self.likes = []
    self.list_calls = 0
    self.fail_download = ""

  def ensure_token(self, required=False):
    self.token = "tok"
    return True

  def list_models(self, car):
    self.list_calls += 1
    return {"car": car,
            "models": [{k: v for k, v in m.items() if not k.startswith("_")}
                       for m in self.models if m.get("car") == car]}

  def download(self, mid):
    self.downloads.append(mid)
    if self.fail_download:
      raise RuntimeError(self.fail_download)
    entry = next(m for m in self.models if m["id"] == mid)
    return entry["_bytes"]

  def upload(self, payload):
    self.uploads.append(payload)
    data = nn.canonical_bytes(payload["model"])
    entry = {"id": "new%d" % len(self.models), "car": payload["car"],
             "name": payload["name"], "sha256": nn.sha256_bytes(data),
             "size": len(data), "downloads": 0, "likes": 0,
             "liked": False, "author": "设备 abcdef", "_bytes": data}
    self.models.append(entry)
    return {"ok": True, "duplicate": False, "model": {k: v for k, v in entry.items() if k != "_bytes"}}

  def like(self, mid, like):
    self.likes.append((mid, like))
    entry = next(m for m in self.models if m["id"] == mid)
    entry["liked"] = bool(like)
    entry["likes"] = 1 if like else 0
    return {"ok": True, "liked": bool(like), "likes": entry["likes"]}


class NnlcMarketdTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_nnlc_marketd_")
    self.root = os.path.join(self.tmp, "nnlc")
    self._old_env = os.environ.get("EPL_NNLC_BUILTIN_DIR")
    os.environ["EPL_NNLC_BUILTIN_DIR"] = os.path.join(REPO, "opendbc_repo", "opendbc", "car")
    with open(BUILTIN_JSON, "r", encoding="utf-8") as f:
      self.raw = json.load(f)
    self.data = nn.canonical_bytes(self.raw)
    self.sha = nn.sha256_bytes(self.data)
    self.models = [
      {"id": "m1", "car": CAR_FP, "name": "自定义唐", "description": "测试模型",
       "sha256": self.sha, "size": len(self.data), "downloads": 2, "likes": 3,
       "liked": False, "author": "设备 abcdef", "_bytes": self.data},
      {"id": "m2", "car": "OTHER_CAR", "name": "别的车", "sha256": "x",
       "size": 0, "downloads": 0, "likes": 0, "_bytes": b"{}"},
    ]

  def tearDown(self):
    if self._old_env is None:
      os.environ.pop("EPL_NNLC_BUILTIN_DIR", None)
    else:
      os.environ["EPL_NNLC_BUILTIN_DIR"] = self._old_env
    shutil.rmtree(self.tmp, ignore_errors=True)

  def make(self, **params):
    base = dict(EplNnlcRequest=0, EplNnlcRefresh=0, EplNnlcLikeRequest=0,
                EplNnlcUpload=0, EplNnlcActive="builtin", EplNnlcEnabled="0")
    base.update(params)
    p = FakeParams(**base)
    c = FakeClient([dict(m) for m in self.models])
    return p, c, NnlcMarketManager(p, root=self.root, client=c,
                                   car_provider=lambda: CAR_FP)

  def test_refresh_filters_car_and_writes_cache(self):
    p, c, mgr = self.make()
    p.put("EplNnlcRefresh", "1")
    out = mgr.tick()
    self.assertTrue(out["refreshed"])
    cache = nn.load_catalog(self.root, CAR_FP)
    self.assertEqual(cache["car"], CAR_FP)
    self.assertEqual([m["id"] for m in cache["models"]], ["m1"])
    self.assertIn("1 个", p.get("EplNnlcNotice"))

  def test_select_market_downloads_validates_and_switches(self):
    p, c, mgr = self.make()
    p.put("EplNnlcRefresh", "1")
    mgr.tick()
    p.put("EplNnlcWant", "market:m1")
    p.put("EplNnlcRequest", "1")
    out = mgr.tick()
    self.assertTrue(out["selected"])
    self.assertEqual(p.get("EplNnlcActive"), "market:m1")
    self.assertEqual(c.downloads, ["m1"])
    self.assertTrue(os.path.isfile(nn.model_path(self.root, "m1")))
    with open(nn.meta_path(self.root, "m1"), encoding="utf-8") as mf:
      meta = json.load(mf)
    self.assertEqual(meta["car"], CAR_FP)
    self.assertEqual(meta["sha256"], self.sha)
    self.assertEqual(p.get("EplNnlcDownloading"), "")
    self.assertEqual(str(p.get("EplNnlcProgress")), "100")
    info = nn.resolve_active(CAR_FP, self.root, active="market:m1")
    self.assertEqual(info["source"], "market")
    # 再次切同一模型不应重复下载
    p.put("EplNnlcRequest", "2")
    mgr.tick()
    self.assertEqual(c.downloads, ["m1"])

  def test_select_market_falls_back_to_builtin(self):
    p, _, mgr = self.make()
    p.put("EplNnlcWant", "builtin")
    p.put("EplNnlcRequest", "1")
    out = mgr.tick()
    self.assertTrue(out["selected"])
    self.assertEqual(p.get("EplNnlcActive"), "builtin")
    self.assertEqual(os.environ.get("EPL_NNLC_BUILTIN_DIR"),
                     os.path.join(REPO, "opendbc_repo", "opendbc", "car"))

  def test_download_sha_mismatch_keeps_old_active(self):
    p, c, mgr = self.make()
    p.put("EplNnlcRefresh", "1")
    mgr.tick()
    cache = nn.load_catalog(self.root, CAR_FP)
    cache["models"][0]["sha256"] = "bad"
    nn.write_catalog_atomic(self.root, cache)
    p.put("EplNnlcWant", "market:m1")
    p.put("EplNnlcRequest", "1")
    mgr.tick()
    self.assertEqual(p.get("EplNnlcActive"), "builtin")
    self.assertIn("SHA256", p.get("EplNnlcError"))
    self.assertFalse(os.path.exists(nn.model_path(self.root, "m1")))

  def test_like_updates_catalog(self):
    p, c, mgr = self.make()
    p.put("EplNnlcRefresh", "1")
    mgr.tick()
    p.put("EplNnlcLikeId", "m1")
    p.put("EplNnlcLikeWant", "1")
    p.put("EplNnlcLikeRequest", "1")
    out = mgr.tick()
    self.assertTrue(out["liked"])
    self.assertEqual(c.likes, [("m1", True)])
    cache = nn.load_catalog(self.root, CAR_FP)
    self.assertTrue(cache["models"][0]["liked"])
    self.assertEqual(cache["models"][0]["likes"], 1)

  def test_upload_latest_import_and_move_done(self):
    p, c, mgr = self.make()
    imp = nn.import_dir(self.root)
    os.makedirs(imp, exist_ok=True)
    src = os.path.join(imp, "我的唐模型.json")
    shutil.copyfile(BUILTIN_JSON, src)
    p.put("EplNnlcUpload", "1")
    out = mgr.tick()
    self.assertTrue(out["uploaded"])
    self.assertEqual(len(c.uploads), 1)
    up = c.uploads[0]
    self.assertEqual(up["car"], CAR_FP)
    self.assertEqual(up["name"], "我的唐模型")
    self.assertTrue(os.path.isfile(BUILTIN_JSON))  # 没动内置文件
    self.assertEqual(nn.imported_files(self.root), [])
    done = os.path.join(imp, ".done")
    self.assertTrue(any("我的唐模型.json" in n for n in os.listdir(done)))

  def test_upload_without_import_file_reports_error(self):
    p, c, mgr = self.make()
    p.put("EplNnlcUpload", "1")
    mgr.tick()
    self.assertIn("导入目录没有 JSON", p.get("EplNnlcError"))
    self.assertEqual(c.uploads, [])

  def test_summary_reports_state(self):
    p, _, _ = self.make(EplNnlcActive="builtin", EplNnlcEnabled="1")
    s = summary(p, self.root, CAR_FP)
    self.assertEqual(s["resolved_source"], "builtin")
    self.assertTrue(s["enabled"])
    self.assertEqual(s["active"], "builtin")


if __name__ == "__main__":
  unittest.main(verbosity=2)
