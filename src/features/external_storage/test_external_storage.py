"""P2-8 外部存储纯逻辑与控制器测试（不依赖 openpilot / 设备）。"""

import collections
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(HERE, "..", "ui", "external_storage.py")


def load():
  spec = importlib.util.spec_from_file_location("external_storage", MOD)
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


ES = load()


def test_resolve_state():
  assert ES.resolve_state(False, False, False, False) == ES.STATE_NO_DRIVE
  assert ES.resolve_state(False, True, False, True) == ES.STATE_NEEDS_FORMAT
  assert ES.resolve_state(False, True, True, False) == ES.STATE_NEEDS_FORMAT
  assert ES.resolve_state(False, True, True, True) == ES.STATE_DRIVE_DETECTED
  assert ES.resolve_state(True, True, True, True) == ES.STATE_MOUNTED


def test_actions_and_buttons():
  assert ES.action_for_state(ES.STATE_NO_DRIVE) == ES.ACTION_CHECK
  assert ES.action_for_state(ES.STATE_DRIVE_DETECTED) == ES.ACTION_MOUNT
  assert ES.action_for_state(ES.STATE_MOUNTED) == ES.ACTION_UNMOUNT
  assert ES.action_for_state(ES.STATE_NEEDS_FORMAT) == ES.ACTION_FORMAT
  assert ES.button_text(ES.STATE_NO_DRIVE) == "查看"
  assert ES.button_text(ES.STATE_DRIVE_DETECTED) == "挂载"
  assert ES.button_text(ES.STATE_MOUNTED) == "卸载"
  assert ES.button_text(ES.STATE_NEEDS_FORMAT) == "格式化"
  assert ES.button_text(ES.STATE_MOUNTED, busy=True) == "处理中"


def test_describe_and_format_bytes():
  assert "未检测到驱动器" in ES.describe_state(ES.STATE_NO_DRIVE)
  assert "清空" in ES.describe_state(ES.STATE_NEEDS_FORMAT)
  desc = ES.describe_state(ES.STATE_MOUNTED, "1.0G / 2.0G")
  assert ES.MOUNT_POINT in desc and "1.0G / 2.0G" in desc
  assert "正在处理" in ES.describe_state(ES.STATE_MOUNTED, busy=True)
  assert ES.format_bytes(0) == "0B"
  assert ES.format_bytes(1024) == "1.0K"
  assert ES.format_bytes(1024 ** 3) == "1.0G"


def test_probe_no_drive():
  state, usage = ES.probe_backend(
    run_cmd=lambda *a, **k: (1, "", ""),
    path_exists=lambda p: False,
    is_mount=lambda p: False,
  )
  assert state == ES.STATE_NO_DRIVE and usage == ""


def test_probe_drive_detected_and_mounted():
  def run(cmd, timeout=5.0):
    if "TYPE" in cmd:
      return 0, "ext4\n", ""
    if "LABEL" in cmd:
      return 0, '"openpilot"\n', ""
    return 1, "", ""

  state, _ = ES.probe_backend(
    run_cmd=run,
    path_exists=lambda p: p == ES.DEVICE,
    is_mount=lambda p: False,
  )
  assert state == ES.STATE_DRIVE_DETECTED

  Usage = collections.namedtuple("Usage", "total used free")
  state, usage = ES.probe_backend(
    run_cmd=run,
    path_exists=lambda p: p == ES.DEVICE,
    is_mount=lambda p: p == ES.MOUNT_POINT,
    disk_usage=lambda p: Usage(2 * 1024 ** 3, 1024 ** 3, 1024 ** 3),
  )
  assert state == ES.STATE_MOUNTED
  assert usage == "1.0G / 2.0G"


def test_probe_needs_format_and_failure():
  def run_bad_label(cmd, timeout=5.0):
    if "TYPE" in cmd:
      return 0, "ext4", ""
    return 0, "other", ""

  state, _ = ES.probe_backend(
    run_cmd=run_bad_label,
    path_exists=lambda p: True,
    is_mount=lambda p: False,
  )
  assert state == ES.STATE_NEEDS_FORMAT

  def boom(*a, **k):
    raise RuntimeError("probe failure")

  state, usage = ES.probe_backend(
    run_cmd=boom,
    path_exists=lambda p: True,
    is_mount=lambda p: False,
  )
  assert state == ES.STATE_NO_DRIVE and usage == ""


def test_commands_are_guarded():
  assert "mount" in ES.build_mount_command() and ES.MOUNT_POINT in ES.build_mount_command()
  assert ES.PARTITION in ES.build_mount_command()
  assert "umount" in ES.build_unmount_command()
  fmt = ES.build_format_command()
  assert "wipefs" in fmt and "mkfs.ext4" in fmt and "-L openpilot" in fmt
  assert ES.is_safe_format_device("/dev/sdg", "/dev/sda1") is True
  assert ES.is_safe_format_device("/dev/sda", "/dev/sda1") is False
  assert ES.is_safe_format_device("/dev/sdg", "/dev/sdg1") is False
  assert ES.is_safe_format_device("/dev/sdg", "") is False


def test_manager_sync_mount_unmount_and_format():
  calls = []
  probe_states = [ES.STATE_MOUNTED, ES.STATE_DRIVE_DETECTED, ES.STATE_MOUNTED]

  def run(cmd, timeout=5.0):
    calls.append(cmd)
    if cmd.startswith("findmnt -n -o SOURCE /"):
      return 0, "/dev/sda1\n", ""
    return 0, "", ""

  def probe():
    state = probe_states.pop(0) if probe_states else ES.STATE_NO_DRIVE
    return state, "1.0G / 2.0G" if state == ES.STATE_MOUNTED else ""
  mgr = ES.ExternalStorageManager(run_cmd=run, probe=probe, background=False)
  mgr.state = ES.STATE_DRIVE_DETECTED
  assert mgr.action() == ES.ACTION_MOUNT
  assert any("sudo mount" in c for c in calls)
  assert mgr.state == ES.STATE_MOUNTED

  # 卸载
  mgr.state = ES.STATE_MOUNTED
  assert mgr.action() == ES.ACTION_UNMOUNT
  assert any("sudo umount" in c for c in calls)

  # 格式化必须先确认，且拒绝根设备
  mgr.state = ES.STATE_NEEDS_FORMAT
  before = len(calls)
  assert mgr.action() == ES.ACTION_FORMAT
  assert len(calls) == before  # action 本身不执行命令
  assert mgr.confirm_format(root_source="/dev/sdg1") is False
  assert len(calls) == before
  assert mgr.confirm_format() is True  # findmnt 返回 /dev/sda1
  assert any("wipefs" in c and "mkfs.ext4" in c for c in calls)


def test_manager_no_drive_check_only():
  probe_calls = []
  mgr = ES.ExternalStorageManager(
    run_cmd=lambda *a, **k: (1, "", ""),
    probe=lambda: (probe_calls.append(1) or (ES.STATE_NO_DRIVE, "")),
    background=False,
  )
  assert mgr.action() == ES.ACTION_CHECK
  assert probe_calls == [1]


def main():
  tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
  failed = 0
  for name, fn in tests:
    try:
      fn()
      print(f"ok   {name}")
    except AssertionError as e:
      failed += 1
      print(f"FAIL {name}: {e}")
    except Exception as e:
      failed += 1
      print(f"ERROR {name}: {e!r}")
  print(f"\n{len(tests) - failed}/{len(tests)} passed")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
