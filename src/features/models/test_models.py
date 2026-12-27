#!/usr/bin/env python3
"""模型列表解析 / 本地安装校验 / 路径解析的纯逻辑测试。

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

BASE = "https://example.test/epl/models.json"
SHA_A = hashlib.sha256(b"aaa").hexdigest()
SHA_B = hashlib.sha256(b"bb").hexdigest()
SHA_C = hashlib.sha256(b"c").hexdigest()
SHA_D = hashlib.sha256(b"dd").hexdigest()
SAMPLE_DATA = (b"aaa", b"bb", b"c", b"dd")


def raw_catalog(models=None, **top):
    files = [
        {"name": "driving_vision_tinygrad.pkl",
         "url": "models/m1/driving_vision_tinygrad.pkl", "sha256": SHA_A, "size": 3},
        {"name": "driving_policy_tinygrad.pkl",
         "url": "models/m1/driving_policy_tinygrad.pkl", "sha256": SHA_B, "size": 2},
        {"name": "driving_vision_metadata.pkl",
         "url": "models/m1/driving_vision_metadata.pkl", "sha256": SHA_C, "size": 1},
        {"name": "driving_policy_metadata.pkl",
         "url": "models/m1/driving_policy_metadata.pkl", "sha256": SHA_D, "size": 2},
    ]
    cat = {
        "schema": 1,
        "pipeline": "openpilot-0.10",
        "models": models if models is not None else [
            {
                "id": "m1",
                "name": "一号模型",
                "description": "说明",
                "version": "2026-12",
                "files": files,
            },
        ],
    }
    cat.update(top)
    return cat


class CatalogParseTest(unittest.TestCase):
    def test_valid_and_resolves_relative_url(self):
        entries = me.parse_catalog(raw_catalog(), BASE)
        self.assertEqual(len(entries), 1)
        e = entries[0]
        self.assertEqual(e.id, "m1")
        self.assertEqual(e.name, "一号模型")
        self.assertEqual(e.version, "2026-12")
        self.assertEqual(e.total_size, 8)
        self.assertEqual(e.files[0].name, me.MAIN_PKL)
        self.assertEqual(e.files[0].name, "driving_vision_tinygrad.pkl")
        self.assertEqual([f.name for f in e.files], list(me.REQUIRED_FILES))
        self.assertEqual(e.files[0].url,
                         "https://example.test/epl/models/m1/driving_vision_tinygrad.pkl")
        self.assertEqual(e.files[0].sha256, SHA_A)

    def test_absolute_file_url_kept(self):
        cat = raw_catalog()
        cat["models"][0]["files"][0]["url"] = "https://cdn.test/x.pkl"
        e = me.parse_catalog(cat, BASE)[0]
        self.assertEqual(e.files[0].url, "https://cdn.test/x.pkl")

    def test_rejects_bad_shapes(self):
        cases = [
            ("not dict", []),
            ("wrong schema", raw_catalog(schema=2)),
            ("wrong pipeline", raw_catalog(pipeline="openpilot-1.0")),
            ("empty models", raw_catalog(models=[])),
            ("too many models", raw_catalog(models=[raw_catalog()["models"][0]] * (me.MAX_MODELS + 1))),
        ]
        for label, data in cases:
            with self.subTest(label), self.assertRaises(me.CatalogError):
                me.parse_catalog(data, BASE)

    def test_rejects_bad_entry(self):
        def mutate(fn):
            cat = raw_catalog()
            fn(cat["models"][0])
            return cat

        cases = [
            ("bad id", mutate(lambda m: m.update(id="../evil"))),
            ("stock id reserved", mutate(lambda m: m.update(id="stock"))),
            ("empty name", mutate(lambda m: m.update(name=""))),
            ("missing files", mutate(lambda m: m.update(files=[]))),
            ("missing required pkl", mutate(lambda m: m.update(files=[
                {"name": "driving_vision_tinygrad.pkl", "url": "x", "sha256": SHA_A, "size": 3}]))),
            ("bad file name", mutate(lambda m: m["files"][0].update(name="../driving_vision_tinygrad.pkl"))),
            ("bad sha", mutate(lambda m: m["files"][0].update(sha256="xyz"))),
            ("bool size", mutate(lambda m: m["files"][0].update(size=True))),
            ("zero size", mutate(lambda m: m["files"][0].update(size=0))),
            ("ftp url", mutate(lambda m: m["files"][0].update(url="ftp://x/y.pkl"))),
        ]
        for label, data in cases:
            with self.subTest(label), self.assertRaises(me.CatalogError):
                me.parse_catalog(data, BASE)

    def test_duplicate_ids_and_files(self):
        cat = raw_catalog()
        cat["models"].append(json.loads(json.dumps(cat["models"][0])))
        with self.assertRaises(me.CatalogError):
            me.parse_catalog(cat, BASE)

        cat = raw_catalog()
        cat["models"][0]["files"].append(dict(cat["models"][0]["files"][0]))
        with self.assertRaises(me.CatalogError):
            me.parse_catalog(cat, BASE)


class LocalStateTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="epl_models_test_")
        self.entry = me.parse_catalog(raw_catalog(), BASE)[0]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_install_manifest_and_verify(self):
        d = me.model_dir(self.root, self.entry.id)
        os.makedirs(d)
        for f, data in zip(self.entry.files, SAMPLE_DATA):
            with open(os.path.join(d, f.name), "wb") as fh:
                fh.write(data)
        self.assertFalse(me.is_installed(self.root, self.entry))
        me.write_json_atomic(me.manifest_path(self.root, self.entry.id),
                             me.build_manifest(self.entry, 123))
        self.assertTrue(me.is_installed(self.root, self.entry))

        # 文件被改短 → 不再算已安装
        with open(os.path.join(d, self.entry.files[0].name), "wb") as fh:
            fh.write(b"aa")
        self.assertFalse(me.is_installed(self.root, self.entry))

    def test_manifest_sha_mismatch_not_installed(self):
        d = me.model_dir(self.root, self.entry.id)
        os.makedirs(d)
        for f, data in zip(self.entry.files, SAMPLE_DATA):
            with open(os.path.join(d, f.name), "wb") as fh:
                fh.write(data)
        m = me.build_manifest(self.entry, 1)
        m["files"][0]["sha256"] = "0" * 64
        me.write_json_atomic(me.manifest_path(self.root, self.entry.id), m)
        self.assertFalse(me.is_installed(self.root, self.entry))

    def test_verify_file(self):
        p = os.path.join(self.root, "x.bin")
        with open(p, "wb") as fh:
            fh.write(b"aaa")
        self.assertTrue(me.verify_file(p, SHA_A, 3))
        self.assertFalse(me.verify_file(p, SHA_A, 4))
        self.assertFalse(me.verify_file(p, SHA_B, 3))
        self.assertFalse(me.verify_file(p + ".missing", SHA_A, 3))

    def test_cached_catalog_lenient(self):
        self.assertEqual(me.load_cached_catalog(self.root), [])
        me.write_json_atomic(os.path.join(self.root, me.CATALOG_CACHE_NAME),
                             {"schema": 1, "catalog_url": BASE, "fetched_at": 1,
                              "data": raw_catalog()})
        entries = me.load_cached_catalog(self.root)
        self.assertEqual([e.id for e in entries], ["m1"])

        me.write_json_atomic(os.path.join(self.root, me.CATALOG_CACHE_NAME),
                             {"schema": 1, "catalog_url": BASE, "data": {"models": "bad"}})
        self.assertEqual(me.load_cached_catalog(self.root), [])

        with open(os.path.join(self.root, me.CATALOG_CACHE_NAME), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(me.load_cached_catalog(self.root), [])

    def test_atomic_write_leaves_no_tmp(self):
        p = os.path.join(self.root, "deep", "state.json")
        me.write_json_atomic(p, {"a": 1})
        self.assertEqual(me.read_json(p), {"a": 1})
        self.assertEqual(os.listdir(os.path.dirname(p)), ["state.json"])

    def test_resolve_active_dir(self):
        self.assertIsNone(me.resolve_active_dir("", self.root))
        self.assertIsNone(me.resolve_active_dir("stock", self.root))
        self.assertIsNone(me.resolve_active_dir("../x", self.root))
        self.assertIsNone(me.resolve_active_dir("m1", self.root))
        d = me.model_dir(self.root, "m1")
        os.makedirs(d)
        # 四件套任何一件缺失都不能激活（modeld 会同时打开它们）
        for i, name in enumerate(me.REQUIRED_FILES):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x")
            if i < len(me.REQUIRED_FILES) - 1:
                self.assertIsNone(me.resolve_active_dir("m1", self.root))
        self.assertEqual(me.resolve_active_dir("m1", self.root), d)
        self.assertEqual(me.resolve_active_dir(b"m1", self.root), d)
        # 少任何一个文件都回落 None
        for name in me.REQUIRED_FILES:
            os.remove(os.path.join(d, name))
            self.assertIsNone(me.resolve_active_dir("m1", self.root))
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x")

    def test_resolve_model_paths(self):
        self.assertIsNone(me.resolve_model_paths("stock", self.root))
        self.assertIsNone(me.resolve_model_paths("m1", self.root))
        d = me.model_dir(self.root, "m1")
        os.makedirs(d)
        for name in me.REQUIRED_FILES:
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x")
        paths = me.resolve_model_paths("m1", self.root)
        self.assertEqual(set(paths), set(me.MODEL_PATH_KEYS))
        for key, name in zip(me.MODEL_PATH_KEYS, me.REQUIRED_FILES):
            self.assertEqual(paths[key], os.path.join(d, name))

    def test_default_root_env(self):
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
        self._write(os.path.join("m1", me.MAIN_PKL), b"active")
        self._write(os.path.join("m1", "manifest.json"), b"{}")
        self._write(os.path.join("m2", "a.bin"), b"unused-1")
        self._write(os.path.join("m2", "sub", "b.bin"), b"unused-22")
        self._write(os.path.join(me.CACHE_DIR_NAME, "m3", "part"), b"cache-123")
        self._write(os.path.join("stock", "keep"), b"stock")
        self._write("catalog.json", b"{}")
        self._write("state.json", b"{}")
        self._write(os.path.join("bad name", "keep"), b"bad")

    def test_unused_model_bytes(self):
        self._populate()
        info = me.unused_model_bytes(self.root, "m1")
        self.assertEqual(info["models"], ["m2"])
        self.assertEqual(info["cache_bytes"], len(b"cache-123"))
        self.assertEqual(info["bytes"], len(b"unused-1") + len(b"unused-22") + len(b"cache-123"))
        self.assertEqual(info["files"], 3)

    def test_clear_keeps_active_and_metadata(self):
        self._populate()
        res = me.clear_unused_models(self.root, "m1")
        self.assertEqual(res["removed_models"], ["m2"])
        self.assertEqual(res["bytes"], len(b"unused-1") + len(b"unused-22") + len(b"cache-123"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "m2")))
        self.assertFalse(os.path.exists(os.path.join(self.root, me.CACHE_DIR_NAME)))
        # 当前模型、stock、catalog/state、非模型目录都保留
        self.assertTrue(os.path.isfile(os.path.join(self.root, "m1", me.MAIN_PKL)))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "stock", "keep")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "catalog.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "state.json")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, "bad name", "keep")))
        self.assertEqual(me.unused_model_bytes(self.root, "m1")["bytes"], 0)

    def test_missing_root_is_safe(self):
        missing = os.path.join(self.root, "nope")
        self.assertEqual(me.unused_model_bytes(missing, "m1")["bytes"], 0)
        self.assertEqual(me.clear_unused_models(missing, "m1")["removed_models"], [])


class FavoritesFilterMetadataTest(unittest.TestCase):
    def _entries(self):
        base = raw_catalog()["models"][0]
        m1 = dict(base, id="m1", name="一号", updated_at="2026-11-20T08:30:00Z",
                  cars=["BYD_TANG_DMI_21", "BYD_HAN"])
        m2 = dict(base, id="m2", name="二号", updated_at="2026-12-01",
                  cars=["BYD_SONG_PLUS"])
        m3 = dict(base, id="m3", name="三号")
        return me.parse_catalog(raw_catalog([m1, m2, m3]), BASE)

    def test_optional_metadata_parsed(self):
        entries = self._entries()
        self.assertEqual(entries[0].updated_at, "2026-11-20T08:30:00Z")
        self.assertEqual(entries[0].cars, ("BYD_TANG_DMI_21", "BYD_HAN"))
        self.assertEqual(entries[2].updated_at, "")
        self.assertEqual(entries[2].cars, ())
        self.assertEqual(me.normalize_updated_at(entries[0].updated_at), "2026-11-20")
        self.assertEqual(me.updated_text(entries[0]), "更新 2026-11-20")
        self.assertEqual(me.updated_text(entries[2]), "")
        self.assertEqual(me.car_match_label(entries[0], "byd_tang_dmi_21"), "匹配本车")
        self.assertEqual(me.car_match_label(entries[0], "BYD_SONG_PLUS"), "不匹配")
        self.assertEqual(me.car_match_label(entries[2], "BYD_TANG_DMI_21"), "")
        self.assertEqual(me.car_match_label(entries[0], ""), "")

    def test_bad_metadata_rejected(self):
        cat = raw_catalog()
        cat["models"][0]["updated_at"] = 123
        with self.assertRaises(me.CatalogError):
            me.parse_catalog(cat, BASE)
        cat = raw_catalog()
        cat["models"][0]["cars"] = "BYD_TANG"
        with self.assertRaises(me.CatalogError):
            me.parse_catalog(cat, BASE)
        cat = raw_catalog()
        cat["models"][0]["cars"] = [""]
        with self.assertRaises(me.CatalogError):
            me.parse_catalog(cat, BASE)

    def test_favorites_toggle_and_parse(self):
        raw = ""
        self.assertEqual(me.parse_favorites(raw), ())
        raw = me.toggle_favorite(raw, "m1")
        self.assertEqual(raw, "m1")
        raw = me.toggle_favorite(raw, "stock")  # 保留 id 不允许收藏
        self.assertEqual(raw, "m1")
        raw = me.toggle_favorite(raw, "m2")
        self.assertEqual(raw, "m1,m2")
        self.assertTrue(me.is_favorite(raw, "m2"))
        raw = me.toggle_favorite(raw, "m1")
        self.assertEqual(raw, "m2")
        self.assertFalse(me.is_favorite(raw, "m1"))
        # 解析去重 / 丢弃非法值
        self.assertEqual(me.parse_favorites(" m2,bad id,m2,,m1 "), ("m2", "m1"))
        self.assertEqual(me.parse_favorites(b"m1,m3"), ("m1", "m3"))

    def test_filter_entries_all_favorite_match(self):
        entries = self._entries()
        self.assertEqual([e.id for e in me.filter_entries(entries, 0)], ["m1", "m2", "m3"])
        self.assertEqual([e.id for e in me.filter_entries(entries, 1, "m3,m1")], ["m1", "m3"])
        self.assertEqual([e.id for e in me.filter_entries(entries, 2, "", "BYD_TANG_DMI_21")], ["m1"])
        self.assertEqual([e.id for e in me.filter_entries(entries, 2, "", "BYD_SONG_PLUS")], ["m2"])
        self.assertEqual(me.filter_entries(entries, 2, "", ""), [])
        # 非法 mode 当全部；旧 catalog 无 cars 也不崩
        self.assertEqual(len(me.filter_entries(entries, "bad")), 3)
        self.assertEqual(len(me.filter_entries(entries, 99)), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
