"""P2-8 外部存储（辅助口 USB 驱动器）检测、挂载与格式化。

与 C3 / sunnypilot 的 ExternalStorageControl 行为对齐：
  * 设备固定为辅助口 `/dev/sdg`（分区 `/dev/sdg1`）；
  * 只有带 `LABEL="openpilot"` 的 ext4 分区才允许挂载到 `/mnt/external_realdata`；
  * 无驱动器 -> 查看；检测到合法分区未挂载 -> 挂载；已挂载 -> 卸载；
  * 有驱动器但文件系统/标签不对 -> 格式化（会清空盘，UI 需二次确认）；
  * 默认没有插入驱动器，不执行任何命令、不改变系统行为。
"""

import os
import shutil
import subprocess
import threading

MOUNT_POINT = "/mnt/external_realdata"
DEVICE = "/dev/sdg"
PARTITION = "/dev/sdg1"
EXPECTED_LABEL = "openpilot"
EXPECTED_FS = "ext4"

STATE_NO_DRIVE = "no_drive"
STATE_NEEDS_FORMAT = "needs_format"
STATE_MOUNTED = "mounted"
STATE_DRIVE_DETECTED = "drive_detected"
STATE_BUSY = "busy"

ACTION_CHECK = "check"
ACTION_MOUNT = "mount"
ACTION_UNMOUNT = "unmount"
ACTION_FORMAT = "format"


def resolve_state(is_mounted: bool, has_drive: bool, has_fs: bool, has_label: bool) -> str:
  if not has_drive:
    return STATE_NO_DRIVE
  if not has_fs or not has_label:
    return STATE_NEEDS_FORMAT
  return STATE_MOUNTED if is_mounted else STATE_DRIVE_DETECTED


def action_for_state(state: str) -> str:
  return {
    STATE_NO_DRIVE: ACTION_CHECK,
    STATE_DRIVE_DETECTED: ACTION_MOUNT,
    STATE_MOUNTED: ACTION_UNMOUNT,
    STATE_NEEDS_FORMAT: ACTION_FORMAT,
  }.get(state, ACTION_CHECK)


def button_text(state: str, busy: bool = False) -> str:
  if busy:
    return "处理中"
  return {
    STATE_NO_DRIVE: "查看",
    STATE_DRIVE_DETECTED: "挂载",
    STATE_MOUNTED: "卸载",
    STATE_NEEDS_FORMAT: "格式化",
  }.get(state, "查看")


def format_bytes(n: int) -> str:
  size = float(n)
  for unit in ("B", "K", "M", "G", "T"):
    if size < 1024.0 or unit == "T":
      return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}B"
    size /= 1024.0
  return f"{int(n)}B"


def describe_state(state: str, usage: str = "", busy: bool = False) -> str:
  if busy:
    return "正在处理外部存储，请稍候…"
  if state == STATE_NO_DRIVE:
    return (f"外部存储：未检测到驱动器（{DEVICE}）。请将标有 {EXPECTED_LABEL} 的 ext4 U 盘"
            f"插入辅助口，插入后点「查看」。")
  if state == STATE_NEEDS_FORMAT:
    return (f"外部存储：检测到 {DEVICE}，但不是带 {EXPECTED_LABEL} 标签的 {EXPECTED_FS} 分区。"
            "点「格式化」会清空整个驱动器，仅用于空白或确认无数据的 U 盘。")
  if state == STATE_MOUNTED:
    extra = f"，已用 {usage}" if usage else ""
    return f"外部存储：已挂载到 {MOUNT_POINT}{extra}。点击「卸载」后可安全拔出。"
  if state == STATE_DRIVE_DETECTED:
    return f"外部存储：检测到合法的 {EXPECTED_LABEL} 驱动器，点击「挂载」挂载到 {MOUNT_POINT}。"
  return "外部存储：状态未知，点击「查看」刷新。"


def build_mount_command() -> str:
  return (
    "sudo mount -o remount,rw / && "
    f"sudo mkdir -p {MOUNT_POINT} && "
    f"grep -q '{PARTITION} {MOUNT_POINT}' /etc/fstab || "
    f"echo '{PARTITION} {MOUNT_POINT} ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab && "
    "sudo systemctl daemon-reexec && "
    f"sudo mount {MOUNT_POINT} && "
    f"sudo chown -R comma:comma {MOUNT_POINT} && "
    f"sudo chmod -R 775 {MOUNT_POINT} && "
    "sudo mount -o remount,ro /"
  )


def build_unmount_command() -> str:
  return f"sudo umount {MOUNT_POINT}"


def build_format_command() -> str:
  return (
    f"sudo umount {MOUNT_POINT} >/dev/null 2>&1 || true; "
    f"sudo wipefs -a {DEVICE} && "
    f"sudo parted -s {DEVICE} mklabel gpt mkpart primary ext4 0% 100% && "
    f"sudo mkfs.ext4 -F -L {EXPECTED_LABEL} {PARTITION}"
  )


def is_safe_format_device(device: str, root_source: str) -> bool:
  """只允许格式化辅助口固定的 `/dev/sdg`，且它不是根文件系统所在设备。"""
  if device != DEVICE:
    return False
  root = (root_source or "").strip()
  if not root:
    return False
  # findmnt 可能输出 /dev/sda1 等；按设备名与分区名比较。
  return root != device and not root.startswith(device)


def _run_cmd(cmd: str, timeout: float = 5.0) -> tuple[int, str, str]:
  try:
    p = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout or "", p.stderr or ""
  except Exception as e:
    return 127, "", str(e)


def probe_backend(run_cmd=None, path_exists=os.path.exists, is_mount=None,
                  disk_usage=shutil.disk_usage, device: str = DEVICE,
                  partition: str = PARTITION, mount_point: str = MOUNT_POINT) -> tuple[str, str]:
  """探测外部存储状态；任何命令/读取失败都回退 no_drive，不抛异常。"""
  run = run_cmd or _run_cmd
  exists = path_exists
  mounted_fn = is_mount or os.path.ismount

  try:
    is_mounted = bool(mounted_fn(mount_point))
    has_drive = bool(exists(device))
    has_fs = False
    has_label = False
    if has_drive:
      rc, out, _ = run(f"blkid -o value -s TYPE {partition}", timeout=2.0)
      has_fs = rc == 0 and out.strip().strip('"') == EXPECTED_FS
      rc, out, _ = run(f"blkid -o value -s LABEL {partition}", timeout=2.0)
      has_label = rc == 0 and out.strip().strip('"') == EXPECTED_LABEL
    state = resolve_state(is_mounted, has_drive, has_fs, has_label)
    usage = ""
    if state == STATE_MOUNTED:
      try:
        du = disk_usage(mount_point)
        usage = f"{format_bytes(du.used)} / {format_bytes(du.total)}"
      except Exception:
        usage = ""
    return state, usage
  except Exception:
    return STATE_NO_DRIVE, ""


class ExternalStorageManager:
  """设置页控制器：默认后台线程执行挂载/卸载/格式化，避免卡住 UI。"""

  def __init__(self, run_cmd=None, probe=None, background: bool = True):
    self._run_cmd = run_cmd or _run_cmd
    self._probe = probe or (lambda: probe_backend(run_cmd=self._run_cmd))
    self._background = background
    self.state = STATE_NO_DRIVE
    self.usage = ""
    self.busy = False
    self._lock = threading.Lock()

  def refresh(self) -> None:
    with self._lock:
      if self.busy:
        return
    try:
      state, usage = self._probe()
    except Exception:
      state, usage = STATE_NO_DRIVE, ""
    with self._lock:
      if not self.busy:
        self.state, self.usage = state, usage

  def button_text(self) -> str:
    return button_text(self.state, self.busy)

  def description(self) -> str:
    return describe_state(self.state, self.usage, self.busy)

  def action(self) -> str | None:
    with self._lock:
      if self.busy:
        return None
      state = self.state
    action = action_for_state(state)
    if action == ACTION_CHECK:
      self.refresh()
      return action
    if action == ACTION_MOUNT:
      self._start(ACTION_MOUNT, build_mount_command(), timeout=15.0)
      return action
    if action == ACTION_UNMOUNT:
      self._start(ACTION_UNMOUNT, build_unmount_command(), timeout=8.0)
      return action
    # 格式化必须由 UI 二次确认后调用 confirm_format()
    return action

  def confirm_format(self, root_source: str | None = None) -> bool:
    with self._lock:
      if self.busy or self.state != STATE_NEEDS_FORMAT:
        return False
    if root_source is None:
      rc, out, _ = self._run_cmd("findmnt -n -o SOURCE /", timeout=2.0)
      root_source = out.strip() if rc == 0 else ""
    if not is_safe_format_device(DEVICE, root_source):
      return False
    cmd = build_format_command() + " && " + build_mount_command()
    self._start(ACTION_FORMAT, cmd, timeout=60.0)
    return True

  def _start(self, action: str, cmd: str, timeout: float) -> None:
    with self._lock:
      if self.busy:
        return
      self.busy = True
    if not self._background:
      self._work(action, cmd, timeout)
      return
    t = threading.Thread(target=self._work, args=(action, cmd, timeout), daemon=True)
    t.start()

  def _work(self, action: str, cmd: str, timeout: float) -> None:
    try:
      self._run_cmd(cmd, timeout=timeout)
    except Exception:
      pass
    state, usage = STATE_NO_DRIVE, ""
    try:
      state, usage = self._probe()
    except Exception:
      pass
    with self._lock:
      self.state, self.usage = state, usage
      self.busy = False
