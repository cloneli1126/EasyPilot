#!/usr/bin/env python3
"""公共 v25 模型列表解析 / 本地安装校验 / active bundle 的纯逻辑测试。

跑法：python src/features/models/test_models.py
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import epl_models as me  # noqa: E402

BASE = "https://raw.githubusercontent.com/sunnypilot/sunnypilot-models/refs/heads/gh-pages/docs/driving_models_v25.json"
SHA_A = hashlib.sha256(b"aaa").hexdigest()
SHA_B = hashlib.sha256(b"bbb").hexdigest()
SHA_C = hashlib.sha256(b"ccc").hexdigest()


def bundle(short_name="M1", display_name="一号模型", file_name="driving_m1_tinygrad.pkl",
           sha=SHA_A, url="https://huggingface.co/sunny/models/resolve/main/a.pkl",
           generation=12, is_20hz=True, overrides=None, **extra):
    raw = {
        "short_name": short_name,
        "display_name": display_name,
        "generation": generation,
        "build_time": "2026-10-13T06:59:15Z",
        "environment": "release",
        "minimum_selector_version": 21,
        "runner": "tinygrad",
        "is_20hz": is_20hz,
        "overrides": {"folder": "Default"} if overrides is None else overrides,
        "models": [{
            "type": "chunked",
            "artifact": {
                "file_name": file_name,
                "download_uri": {"url": url, "sha256": sha},
            },
        }],
    }
    raw.update(extra)
    return raw


def raw_catalog(bundles=None):
    return {"tinygrad_ref": "5d186bdb", "bundles": bundles if bundles is not None else [bundle()]}


class CatalogParseTest(unittest.TestCase):
    def test_valid_bundle(self):
        entries = me.parse_catalog(raw_catalog(), BASE)
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e.id, "M1")
        self.assertEqual(e.name, "一号模型")
        self.assertEqual(e.version, "g12")
        self.assertEqual(e.description, "Default")
        self.assertEqual(e.pipeline, me.PIPELINE)
        self.assertTrue(e.is_20hz)
        self.assertEqual(e.generation, 12)
        self.assertEqual(e.artifact, "driving_m1_tinygrad.pkl")
        self.assertEqual(e.total_size, 0)
        self.assertFalse(e.size_known)
        self.assertEqual(e.files[0].size, 0)
        self.assertEqual(e.files[0].url, "https://huggingface.co/sunny/models/resolve/main/a.pkl")
        self.assertEqual(e.files[0].sha256, SHA_A)
        self.assertEqual(dict(e.overrides), {"folder": "Default"})
        self.assertEqual(e.updated_at, "2026-10-13T06:59:15Z")

    def test_relative_url_resolved_and_optional_size(self):
        raw = bundle(url="models/m1/driving_m1_tinygrad.pkl")
        raw["models"][0]["artifact"]["download_uri"]["size"] = 1024
        e = me.parse_catalog(raw_catalog([raw]), BASE)[0]
        self.assertEqual(e.files[0].url,
                         "https://raw.githubusercontent.com/sunnypilot/sunnypilot-models/refs/heads/gh-pages/docs/models/m1/driving_m1_tinygrad.pkl")
        self.assertEqual(e.files[0].size, 1024)
        self.assertEqual(e.total_size, 1024)
        self.assertTrue(e.size_known)

    def test_string_numeric_selector_and_generation(self):
        # 真实公共列表里 minimum_selector_version / generation 是字符串
        raw = bundle(generation="12", minimum_selector_version="21")
        e = me.parse_catalog(raw_catalog([raw]), BASE)[0]
        self.assertEqual(e.generation, 12)
        self.assertEqual(e.version, "g12")
        raw_too_new = bundle(short_name="NEW", minimum_selector_version="22")
        raw_ok = bundle(short_name="OK", minimum_selector_version="21")
        self.assertEqual([x.id for x in me.parse_catalog(raw_catalog([raw_too_new, raw_ok]), BASE)], ["OK"])
        self.assertEqual([x.id for x in me.parse_catalog(raw_catalog([
            bundle(short_name="BAD", minimum_selector_version="not-a-number"),
        ]), BASE)], ["BAD"])

    def test_skips_incompatible_but_keeps_usable(self):
        bundles = [
            bundle(short_name="BIG", is_big=True),
            bundle(short_name="NEW", minimum_selector_version=22),
            bundle(short_name="ORT", runner="onnx"),
            bundle(short_name="M1", display_name="可用"),
        ]
        entries = me.parse_catalog(raw_catalog(bundles), BASE)
        self.assertEqual([e.name for e in entries], ["可用"])

    def test_rejects_bad_shapes_and_empty(self):
        cases = [
            ("not dict", []),
            ("no bundles", {}),
            ("empty bundles", raw_catalog([])),
            ("too many", raw_catalog([bundle()] * (me.MAX_MODELS + 1))),
            ("only incompatible", raw_catalog([bundle(is_big=True)])),
        ]
        for label, data in cases:
            with self.subTest(label), self.assertRaises(me.CatalogError):
                me.parse_catalog(data, BASE)

    def test_bad_entries_are_skipped(self):
        cases = [
            ("empty name", {"short_name": "", "display_name": ""}),
            ("bad file", {"file_name": "../x.pkl"}),
            ("bad sha", {"sha": "xyz"}),
            ("ftp url", {"url": "ftp://x/y.pkl"}),
            ("no models", {"models": []}),
            ("wrong type", {"models": [{"type": "onnx", "artifact": {}}]}),
            ("huge size", {"size": 10 ** 15}),
        ]
        for label, patch in cases:
            raw = bundle()
            if "models" in patch:
                raw["models"] = patch["models"]
            elif "size" in patch:
                raw["models"][0]["artifact"]["download_uri"]["size"] = patch["size"]
            elif "file_name" in patch:
                raw["models"][0]["artifact"]["file_name"] = patch["file_name"]
            elif "sha" in patch:
                raw["models"][0]["artifact"]["download_uri"]["sha256"] = patch["sha"]
            elif "url" in patch:
                raw["models"][0]["artifact"]["download_uri"]["url"] = patch["url"]
            else:
                raw.update(patch)
            with self.subTest(label):
                with self.assertRaises(me.CatalogError):
                    me.parse_catalog(raw_catalog([raw]), BASE)

    def test_duplicate_short_name_gets_stable_unique_ids(self):
        bundles = [
            bundle(short_name="PM", display_name="PM Planplus", sha=SHA_A),
            bundle(short_name="PM", display_name="PM", sha=SHA_B),
            bundle(short_name="UNIQ", display_name="唯一", sha=SHA_C),
        ]
        entries = me.parse_catalog(raw_catalog(bundles), BASE)
        self.assertEqual(len({e.id for e in entries}), 3)
        self.assertEqual(entries[2].id, "UNIQ")
        self.assertTrue(entries[0].id.startswith("PM-"))
        self.assertTrue(entries[1].id.startswith("PM-"))
        # 顺序变化时重复条目的 id 仍只由 short_name+sha 决定
        rev = me.parse_catalog(raw_catalog(list(reversed(bundles))), BASE)
        self.assertEqual({e.name: e.id for e in entries}, {e.name: e.id for e in rev})


class LocalStateTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl_models_test_")
        self.entry = me.parse_catalog(raw_catalog(), BASE)[0]
        self.payload = b"aaa"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _install(self, entry=None, data=None, manifest=None):
        entry = entry or self.entry
        data = self.payload if data is None else data
        d = me.model_dir(self.root, entry.id)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, entry.files[0].name), "wb") as fh:
            fh.write(data)
        me.write_json_atomic(me.manifest_path(self.root, entry.id),
                             manifest or me.build_manifest(entry, 123))

    def test_manifest_install_verify(self):
        self.assertFalse(me.is_installed(self.root, self.entry))
        self._install()
        self.assertTrue(me.is_installed(self.root, self.entry))
        manifest = me.read_manifest(self.root, self.entry.id)
        self.assertEqual(manifest["pipeline"], me.PIPELINE)
        self.assertEqual(manifest["artifact"], self.entry.artifact)
        self.assertTrue(manifest["is_20hz"])
        self.assertEqual(manifest["generation"], 12)
        self.assertEqual(manifest["overrides"], {"folder": "Default"})
        self.assertEqual(manifest["files"][0]["size"], 0)

    def test_installed_rejects_size_pipeline_and_missing(self):
        self._install()
        # 列表后来带上了 size，而 manifest 记录 size=0 → 需要重新下载
        raw = bundle()
        raw["models"][0]["artifact"]["download_uri"]["size"] = 3
        sized = me.parse_catalog(raw_catalog([raw]), BASE)[0]
        self.assertFalse(me.is_installed(self.root, sized))
        # 管线不符
        m = me.build_manifest(self.entry, 1)
        m["pipeline"] = "old"
        self._install(manifest=m)
        self.assertFalse(me.is_installed(self.root, self.entry))
        # 文件丢失/被清空 → 不算已安装
        self._install()
        with open(os.path.join(me.model_dir(self.root, "M1"), self.entry.artifact), "wb") as fh:
            fh.write(b"")
        self.assertFalse(me.is_installed(self.root, self.entry))

    def test_verify_file_unknown_size(self):
        p = os.path.join(self.root, "x.bin")
        with open(p, "wb") as fh:
            fh.write(b"aaa")
        self.assertTrue(me.verify_file(p, SHA_A, 0))
        self.assertTrue(me.verify_file(p, SHA_A, 3))
        self.assertFalse(me.verify_file(p, SHA_A, 4))
        self.assertFalse(me.verify_file(p, SHA_B, 0))
        self.assertFalse(me.verify_file(p + ".missing", SHA_A, 0))

    def test_active_bundle_info(self):
        self.assertIsNone(me.active_bundle_info("", self.root))
        self.assertIsNone(me.active_bundle_info("stock", self.root))
        self.assertIsNone(me.active_bundle_info("../x", self.root))
        self.assertIsNone(me.active_bundle_info("M1", self.root))
        self.assertFalse(me.active_is_chunked("M1", self.root))

        self._install()
        info = me.active_bundle_info("M1", self.root)
        self.assertIsNotNone(info)
        self.assertEqual(info["id"], "M1")
        self.assertEqual(info["artifact"], self.entry.artifact)
        self.assertEqual(info["path"], os.path.join(me.model_dir(self.root, "M1"), self.entry.artifact))
        self.assertTrue(info["is_20hz"])
        self.assertEqual(info["generation"], 12)
        self.assertEqual(info["overrides"], {"folder": "Default"})
        self.assertTrue(me.active_is_chunked("M1", self.root))
        self.assertEqual(me.resolve_active_dir(b"M1", self.root), me.model_dir(self.root, "M1"))

        # manifest 管线不对 / 文件缺失 / artifact 路径穿越 → 回落 None
        m = me.read_manifest(self.root, "M1")
        m["pipeline"] = "old"
        me.write_json_atomic(me.manifest_path(self.root, "M1"), m)
        self.assertIsNone(me.active_bundle_info("M1", self.root))

        self._install()
        os.remove(os.path.join(me.model_dir(self.root, "M1"), self.entry.artifact))
        self.assertIsNone(me.active_bundle_info("M1", self.root))

        m = me.build_manifest(self.entry, 1)
        m["artifact"] = "../evil.pkl"
        self._install(manifest=m)
        self.assertIsNone(me.active_bundle_info("M1", self.root))

    def test_cached_catalog_lenient(self):
        self.assertEqual(me.load_cached_catalog(self.root), [])
        me.write_json_atomic(os.path.join(self.root, me.CATALOG_CACHE_NAME),
                             {"schema": 1, "catalog_url": BASE, "fetched_at": 1,
                              "data": raw_catalog()})
        self.assertEqual([e.id for e in me.load_cached_catalog(self.root)], ["M1"])

        me.write_json_atomic(os.path.join(self.root, me.CATALOG_CACHE_NAME),
                             {"schema": 1, "catalog_url": BASE, "data": {"bundles": "bad"}})
        self.assertEqual(me.load_cached_catalog(self.root), [])
        with open(os.path.join(self.root, me.CATALOG_CACHE_NAME), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(me.load_cached_catalog(self.root), [])

    def test_atomic_write_and_default_root_env(self):
        p = os.path.join(self.root, "deep", "state.json")
        me.write_json_atomic(p, {"a": 1})
        self.assertEqual(me.read_json(p), {"a": 1})
        self.assertEqual(os.listdir(os.path.dirname(p)), ["state.json"])
        old = os.environ.get("EPL_MODELS_ROOT")
        try:
            os.environ["EPL_MODELS_ROOT"] = "/tmp/x-models"
            self.assertEqual(me.default_root(), "/tmp/x-models")
        finally:
            if old is None:
                os.environ.pop("EPL_MODELS_ROOT", None)
            else:
                os.environ["EPL_MODELS_ROOT"] = old

    def test_model_dir_rejects_traversal(self):
        for bad in ("..", "../x", "stock", "", "a/b"):
            with self.subTest(bad), self.assertRaises(ValueError):
                me.model_dir(self.root, bad)

    def test_small_formatters(self):
        self.assertEqual(me.human_size(0), "0 B")
        self.assertEqual(me.human_size(1536), "1.5 KB")
        self.assertEqual(me.human_size(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(me.format_progress_pct(150), "100%")
        self.assertEqual(me.format_progress_pct("bad"), "0%")
        self.assertEqual(me.normalize_updated_at("2026-10-13T06:59:15Z"), "2026-10-13")
        self.assertEqual(me.updated_text(self.entry), "更新 2026-10-13")
        self.assertEqual(me.car_match_label(self.entry, "byd_tang_dmi_21"), "")


class FavoritesFilterTest(unittest.TestCase):
    def _entries(self):
        bundles = [
            bundle(short_name="M1", display_name="一号", is_20hz=True),
            bundle(short_name="M2", display_name="二号", is_20hz=False),
            bundle(short_name="M3", display_name="三号", is_20hz=True),
        ]
        return me.parse_catalog(raw_catalog(bundles), BASE)

    def test_favorites_toggle_and_parse(self):
        raw = ""
        self.assertEqual(me.parse_favorites(raw), ())
        raw = me.toggle_favorite(raw, "M1")
        self.assertEqual(raw, "M1")
        raw = me.toggle_favorite(raw, "stock")
        self.assertEqual(raw, "M1")
        raw = me.toggle_favorite(raw, "M2")
        self.assertEqual(raw, "M1,M2")
        self.assertTrue(me.is_favorite(raw, "M2"))
        raw = me.toggle_favorite(raw, "M1")
        self.assertEqual(raw, "M2")
        self.assertEqual(me.parse_favorites(" M2,bad id,M2,,M1 "), ("M2", "M1"))
        self.assertEqual(me.parse_favorites(b"M1,M3"), ("M1", "M3"))

    def test_filter_entries(self):
        entries = self._entries()
        self.assertEqual([e.id for e in me.filter_entries(entries, 0)], ["M1", "M2", "M3"])
        self.assertEqual([e.id for e in me.filter_entries(entries, 1, "M3,M1")], ["M1", "M3"])
        self.assertEqual([e.id for e in me.filter_entries(entries, 2)], ["M1", "M3"])
        self.assertEqual(me.MODEL_FILTER_LABELS, ("全部", "收藏", "20Hz"))
        self.assertEqual(len(me.filter_entries(entries, "bad")), 3)
        self.assertEqual(len(me.filter_entries(entries, 99)), 3)


class CacheCleanupTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl_models_cache_")
        self.addCleanup(shutil.rmtree, self.root, True)

    def _write(self, rel, data: bytes):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def _populate(self):
        self._write(os.path.join("M1", me.MAIN_PKL), b"active")
        self._write(os.path.join("M1", "manifest.json"), b"{}")
        self._write(os.path.join("M2", "a.bin"), b"unused-1")
        self._write(os.path.join("M2", "sub", "b.bin"), b"unused-22")
        self._write(os.path.join(me.CACHE_DIR_NAME, "M3", "part"), b"cache-123")
        self._write(os.path.join("stock", "keep"), b"stock")
        self._write("catalog.json", b"{}")
        self._write("state.json", b"{}")
        self._write(os.path.join("bad name", "keep"), b"bad")

    def test_unused_and_clear(self):
        self._populate()
        info = me.unused_model_bytes(self.root, "M1")
        self.assertEqual(info["models"], ["M2"])
        self.assertEqual(info["cache_bytes"], len(b"cache-123"))
        self.assertEqual(info["bytes"], len(b"unused-1") + len(b"unused-22") + len(b"cache-123"))
        self.assertEqual(info["files"], 3)

        res = me.clear_unused_models(self.root, "M1")
        self.assertEqual(res["removed_models"], ["M2"])
        self.assertEqual(res["bytes"], len(b"unused-1") + len(b"unused-22") + len(b"cache-123"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "M2")))
        self.assertFalse(os.path.exists(os.path.join(self.root, me.CACHE_DIR_NAME)))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "M1", me.MAIN_PKL)))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "stock", "keep")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "catalog.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "state.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "bad name", "keep")))
        self.assertEqual(me.unused_model_bytes(self.root, "M1")["bytes"], 0)

    def test_missing_root_is_safe(self):
        missing = os.path.join(self.root, "nope")
        self.assertEqual(me.unused_model_bytes(missing, "M1")["bytes"], 0)
        self.assertEqual(me.clear_unused_models(missing, "M1")["removed_models"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
