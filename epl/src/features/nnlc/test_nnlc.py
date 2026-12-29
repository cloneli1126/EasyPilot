#!/usr/bin/env python3
"""NNLC 纯逻辑测试：模型校验、内置唐权重、active 解析、市场缓存/导入目录。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest

import epl_nnlc as nn
from epl_nnlc_model import NNTorqueModel

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
CAR_FP = "BYD_TANG_DMI_21"
BUILTIN_DIR = os.path.join(REPO, "opendbc_repo", "opendbc", "car")
BUILTIN_JSON = os.path.join(BUILTIN_DIR, "byd", "nnlc_weights", CAR_FP + ".json")


class NnlcValidationTest(unittest.TestCase):
  def test_runtime_tree_layout_finds_builtin(self):
    """装进 <tree>/selfdrive/controls/lib 后，路径上跳层级不能错。"""
    old = nn.__file__
    try:
      # 用临时树模拟：<repo>/selfdrive/controls/lib/epl_nnlc.py → repo 根
      fake_repo = os.path.join(REPO, "selfdrive", "controls", "lib")
      nn.__file__ = os.path.join(fake_repo, "epl_nnlc.py")
      resolved = nn._repo_root_from_here()
      self.assertEqual(os.path.normcase(resolved), os.path.normcase(REPO))
    finally:
      nn.__file__ = old

  def test_tang_builtin_valid_and_loadable(self):
    self.assertTrue(os.path.isfile(BUILTIN_JSON), BUILTIN_JSON)
    obj = nn.load_model_file(BUILTIN_JSON)
    self.assertEqual(obj["input_size"], 18)
    self.assertEqual(obj["input_vars"], nn.EXPECTED_INPUT_VARS)
    self.assertEqual(obj["layers"][-1]["dense_4_W"].__len__(), 1)

  def test_rejects_bad_schema(self):
    with open(BUILTIN_JSON, "r", encoding="utf-8") as f:
      good = json.load(f)
    bad = json.loads(json.dumps(good))
    bad["input_size"] = 9
    with self.assertRaises(nn.ModelValidationError):
      nn.validate_model_dict(bad)

    bad = json.loads(json.dumps(good))
    bad["layers"][0]["activation"] = "relu"
    with self.assertRaises(nn.ModelValidationError):
      nn.validate_model_dict(bad)

    bad = json.loads(json.dumps(good))
    bad["layers"][1]["dense_2_W"] = bad["layers"][1]["dense_2_W"][:-1]
    with self.assertRaises(nn.ModelValidationError):
      nn.validate_model_dict(bad)

    bad = json.loads(json.dumps(good))
    bad["input_std"][0] = 0
    with self.assertRaises(nn.ModelValidationError):
      nn.validate_model_dict(bad)

    bad = json.loads(json.dumps(good))
    bad["input_mean"][0] = float("nan")
    with self.assertRaises(nn.ModelValidationError):
      nn.validate_model_dict(bad)

  def test_model_evaluate_finite(self):
    model = NNTorqueModel(BUILTIN_JSON)
    out = model.evaluate([15.0, 0.4, 0.1, 0.0] + [0.2] * 7 + [0.0] * 7)
    self.assertIsInstance(out, float)
    self.assertNotEqual(out, float("inf"))
    self.assertNotEqual(out, float("nan"))
    self.assertGreater(out, -3.0)
    self.assertLess(out, 3.0)

  def test_model_evaluate_extend_short_input(self):
    model = NNTorqueModel(BUILTIN_JSON)
    out = model.evaluate([10.0, 0.2, 0.0])
    self.assertIsInstance(out, float)


class NnlcPathsTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.mkdtemp(prefix="epl_nnlc_test_")
    self.root = os.path.join(self.tmp, "nnlc")
    os.makedirs(os.path.join(self.root, "models"), exist_ok=True)
    with open(BUILTIN_JSON, "r", encoding="utf-8") as f:
      self.raw = json.load(f)

  def tearDown(self):
    shutil.rmtree(self.tmp, ignore_errors=True)

  def test_builtin_and_unavailable_cars(self):
    path = nn.find_builtin_path(CAR_FP, BUILTIN_DIR)
    self.assertEqual(path, BUILTIN_JSON)
    self.assertIsNone(nn.find_builtin_path("OTHER_CAR", BUILTIN_DIR))
    self.assertIsNone(nn.find_builtin_path("../bad", BUILTIN_DIR))
    info = nn.resolve_active(CAR_FP, self.root, active="", builtin_dir=BUILTIN_DIR)
    self.assertEqual(info["source"], "builtin")
    self.assertEqual(info["id"], "builtin")
    empty = nn.resolve_active("OTHER_CAR", self.root, active="builtin", builtin_dir=BUILTIN_DIR)
    self.assertEqual(empty["source"], "")

  def _install_market(self, mid, car=CAR_FP, **overwrite):
    payload = dict(self.raw)
    payload.update(overwrite)
    path = nn.model_path(self.root, mid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
      f.write(nn.canonical_bytes(payload))
    meta = {"id": mid, "car": car, "name": "唐自定义", "sha256": "x", "size": 1}
    with open(nn.meta_path(self.root, mid), "w", encoding="utf-8") as f:
      json.dump(meta, f, ensure_ascii=False)

  def test_market_active_and_fallback(self):
    self._install_market("abc123")
    info = nn.resolve_active(CAR_FP, self.root, active="market:abc123", builtin_dir=BUILTIN_DIR)
    self.assertEqual(info["source"], "market")
    self.assertEqual(info["name"], "唐自定义")
    # 类型不符：回退内置
    self._install_market("wrongcar", car="OTHER_CAR")
    info = nn.resolve_active(CAR_FP, self.root, active="market:wrongcar", builtin_dir=BUILTIN_DIR)
    self.assertEqual(info["source"], "builtin")
    # 损坏：回退内置
    with open(nn.model_path(self.root, "abc123"), "w", encoding="utf-8") as f:
      f.write("{broken")
    info = nn.resolve_active(CAR_FP, self.root, active="market:abc123", builtin_dir=BUILTIN_DIR)
    self.assertEqual(info["source"], "builtin")
    # 没内置的车型：非法市场文件 = 不可用
    info = nn.resolve_active("OTHER_CAR", self.root, active="market:abc123", builtin_dir=BUILTIN_DIR)
    self.assertEqual(info["source"], "")

  def test_import_files_newest_first_and_mark_done(self):
    imp = nn.import_dir(self.root)
    os.makedirs(imp, exist_ok=True)
    a = os.path.join(imp, "a.json")
    b = os.path.join(imp, "b.json")
    for p, t in ((a, 100), (b, 200)):
      with open(p, "w", encoding="utf-8") as f:
        f.write("{}")
      os.utime(p, (t, t))
    with open(os.path.join(imp, "note.txt"), "w") as f:
      f.write("x")
    files = nn.imported_files(self.root)
    self.assertEqual([os.path.basename(p) for p in files], ["b.json", "a.json"])
    dst = nn.mark_uploaded(self.root, b)
    self.assertTrue(os.path.isfile(dst))
    self.assertFalse(os.path.exists(b))
    self.assertEqual([os.path.basename(p) for p in nn.imported_files(self.root)], ["a.json"])

  def test_catalog_car_mismatch(self):
    nn.write_catalog_atomic(self.root, {"car": CAR_FP, "fetched_at": 1, "models": [{"id": "x"}]})
    self.assertEqual(len(nn.load_catalog(self.root, CAR_FP)["models"]), 1)
    self.assertEqual(nn.load_catalog(self.root, "OTHER_CAR")["models"], [])

  def test_parse_active(self):
    self.assertEqual(nn.parse_active(""), ("builtin", ""))
    self.assertEqual(nn.parse_active("builtin"), ("builtin", ""))
    self.assertEqual(nn.parse_active("market:abc"), ("market", "abc"))
    self.assertEqual(nn.parse_active("../bad"), ("builtin", ""))
    self.assertEqual(nn.parse_active("bareid"), ("market", "bareid"))

  def test_canonical_bytes_stable(self):
    a = nn.canonical_bytes({"b": 1, "a": [2, 3]})
    b = nn.canonical_bytes({"a": [2, 3], "b": 1})
    self.assertEqual(a, b)
    self.assertEqual(len(nn.sha256_bytes(a)), 64)


if __name__ == "__main__":
  unittest.main(verbosity=2)
