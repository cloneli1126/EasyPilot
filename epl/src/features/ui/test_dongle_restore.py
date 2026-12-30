"""DongleId 恢复功能测试：输入校验 + 设备页接线 + 持久化注册行为。"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import dongle_restore as DR  # noqa: E402

DEFAULT_TREE = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))


def _read(path):
  with open(path, encoding="utf-8") as f:
    return f.read()


def _tree():
  if len(sys.argv) > 1:
    return os.path.abspath(sys.argv[1])
  return os.environ.get("EPL_TREE") or os.environ.get("EP_TREE") or DEFAULT_TREE


class TestNormalize(unittest.TestCase):
  def test_accepts_real_and_legacy_ids(self):
    self.assertEqual(DR.normalize_dongle_id("cb38263377b873ee"), "cb38263377b873ee")
    self.assertEqual(DR.normalize_dongle_id("  DONGLE_ID_123 \n"), "DONGLE_ID_123")
    self.assertEqual(DR.normalize_dongle_id("DEV_OK"), "DEV_OK")
    self.assertEqual(DR.normalize_dongle_id("a.b-c_1"), "a.b-c_1")

  def test_rejects_empty_short_long_reserved(self):
    for bad in ("", "   ", "abc", "UnregisteredDevice", "unknown", "UNKNOWN", "unpaired", "N/A", "x" * 65):
      with self.assertRaises(ValueError, msg=bad):
        DR.normalize_dongle_id(bad)

  def test_rejects_illegal_chars_and_leading_punct(self):
    for bad in ("abc def", "abc/def", "abc:def", "中文设备", ".abc123", "-abc123", "_abc123", "abc$def"):
      with self.assertRaises(ValueError, msg=bad):
        DR.normalize_dongle_id(bad)

  def test_current_and_format(self):
    self.assertEqual(DR.current_dongle_id(b" cb38263377b873ee \n"), "cb38263377b873ee")
    self.assertEqual(DR.current_dongle_id(None), "")
    self.assertEqual(DR.format_current(""), "未设置")
    self.assertEqual(DR.format_current(b"abc123"), "abc123")


class TestWiring(unittest.TestCase):
  def test_params_and_registration_behavior(self):
    tree = _tree()
    keys = _read(os.path.join(tree, "common", "params_keys.h"))
    self.assertIn('{"DongleId", {PERSISTENT, STRING}}', keys)
    reg = _read(os.path.join(tree, "system", "athena", "registration.py"))
    self.assertIn('dongle_id: str | None = params.get("DongleId")', reg)
    self.assertIn('elif dongle_id is None:', reg)
    self.assertIn('params.put("DongleId", dongle_id)', reg)
    # 已有 DongleId 时直接返回，不请求后端生成新 ID
    self.assertIn("if dongle_id is None and Path(Paths.persist_root()+\"/comma/dongle_id\").is_file():", reg)

  def test_device_panel_wiring(self):
    tree = _tree()
    panel_path = os.path.join(tree, "selfdrive", "ui", "layouts", "settings", "device.py")
    panel = _read(panel_path)
    for needle in (
      "from openpilot.system.ui.widgets.keyboard import Keyboard",
      "normalize_dongle_id",
      'self._params.put("DongleId", new_id)',
      'for key in ("EplLogUploadToken", "EplNnlcToken"):',
      'self._params.remove(key)',
      "if ui_state.engaged or not ui_state.is_offroad():",
      "Dongle ID 已保存，请重启设备后生效",
      "输入旧设备生成的 Dongle ID，保存后需重启设备生效",
    ):
      self.assertIn(needle, panel, needle)
    # 源文件与运行树一致
    self.assertEqual(_read(os.path.join(HERE, "device.py")), panel)
    self.assertEqual(_read(os.path.join(HERE, "dongle_restore.py")),
                     _read(os.path.join(tree, "selfdrive", "ui", "layouts", "settings", "dongle_restore.py")))


if __name__ == "__main__":
  # 可选的树路径参数不能在 unittest.main() 前留在 argv 里，转存到 env 供测试读取
  os.environ["EPL_TREE"] = _tree()
  sys.argv = [sys.argv[0]]
  unittest.main()
