"""EasyPilot 数据采集器内核 —— 纯标准库，不依赖 openpilot / cereal。

把设备上"事后能看懂发生了什么"的数据镜像到独立目录，供网页导出（见
epl_fileserver.py）。采集项：

    routes/<route>/<seg>/rlog.zst, qlog.zst   openpilot 可回放的行车数据（不采视频）
    boot/<id>.zst                             每次启动的 bootlog（realdata/boot）
    log/swaglog*                              运行日志（/data/log，logmessaged 写）
    epl/*.jsonl                               功能日志（epl_telemetry 写）
    crash/tombstone*, *.crash                 崩溃日志（/var/crash，tombstoned/apport 写）
    params/CarParams, CarParamsPersistent     车型参数快照（/data/params/d，排障时看车型/扭矩表）
    meta.json                                 快照摘要（时间、计数、限额）

采集方式是**只读镜像**：不改源文件、按 (大小, mtime) 去重、写临时文件后原子替换。
正在录制的 segment（目录里有 rlog.lock）先跳过，等封口后再拷。

配额：超过 max_bytes 时从最老的 segment 开始删（先删 routes）；任何时候都保证
最新的 segment 留着。
"""

import os
import shutil
import socket
import time

ROUTE_FILES = ("rlog.zst", "qlog.zst")
"""segment 目录里要拷的两个文件；qcamera.ts / fcamera.hevc 等视频一律不碰。"""

LOCK_NAME = "rlog.lock"
"""loggerd 正在写这个 segment 时会创建的锁文件 —— 有锁就先不拷。"""

DEFAULT_PORT = 27190
DEFAULT_MAX_BYTES = 512 * 1024 * 1024      # 采集目录总配额
DEFAULT_KEEP_ROUTES = 8                    # 最多留多少条 route
DEFAULT_KEEP_BOOT = 8
DEFAULT_KEEP_LOG_FILES = 30
DEFAULT_KEEP_EPL = 60
DEFAULT_KEEP_CRASH = 10
DEFAULT_KEEP_CALIB = 5                     # 原地标定会话（每场几个小文件）最多留几场

PARAM_FILES = ("CarParams", "CarParamsPersistent")
"""要镜像的参数文件（/data/params/d 下就是同名文件，内容是 capnp 序列化字节）。"""

TETHER_FALLBACK_IP = "192.168.43.1"
"""设备回退地址：USB/热点网络共享时车机的固定 IP（与 1.0 wifi_manager 一致）。"""


# --------------------------------------------------------------------------- 小工具

def _seg_index(name: str) -> int:
    """segment 目录名 `<route>--<n>` 的 n；解析不了返回 -1（排在前面）。"""
    tail = name.rsplit("--", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return -1


def _file_stat(path: str):
    try:
        st = os.stat(path)
        return st.st_size, st.st_mtime
    except OSError:
        return None


def copy_if_changed(src: str, dst: str) -> bool:
    """把 src 原子地拷到 dst；目标已一样（大小相同且不旧）时不动它。返回是否真拷了。"""
    try:
        st_src = os.stat(src)
    except OSError:
        return False
    try:
        st_dst = os.stat(dst)
        if st_dst.st_size == st_src.st_size and int(st_dst.st_mtime) >= int(st_src.st_mtime):
            return False
    except OSError:
        pass

    parent = os.path.dirname(dst)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        return False
    tmp = dst + ".part"
    try:
        shutil.copyfile(src, tmp)
        try:
            shutil.copystat(src, tmp)
        except OSError:
            pass
        os.replace(tmp, dst)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def _list_dir(directory: str, prefix: str = "", suffix: str = "") -> list:
    """目录里名字匹配 prefix/suffix 的文件，按文件名排序；返回 [(name, path)]。"""
    out = []
    try:
        names = os.listdir(directory)
    except OSError:
        return out
    for name in sorted(names):
        if prefix and not name.startswith(prefix):
            continue
        if suffix and not name.endswith(suffix):
            continue
        path = os.path.join(directory, name)
        if os.path.isfile(path):
            out.append((name, path))
    return out


def list_route_dirs(realdata: str) -> list:
    """realdata 下的 route 目录（排除 boot 之类），按名字（= 时间）从旧到新。"""
    out = []
    try:
        names = os.listdir(realdata)
    except OSError:
        return out
    for name in sorted(names):
        if name.startswith(".") or name == "boot":
            continue
        path = os.path.join(realdata, name)
        if os.path.isdir(path):
            out.append((name, path))
    return out


def list_segments(route_path: str) -> list:
    """一条 route 里的 segment 目录列表，按段号从旧到新；返回 [(seg_name, path)]。"""
    out = []
    try:
        names = os.listdir(route_path)
    except OSError:
        return out
    for name in names:
        path = os.path.join(route_path, name)
        if os.path.isdir(path):
            out.append((name, path))
    out.sort(key=lambda t: (_seg_index(t[0]), t[0]))
    return out


def list_export_files(root: str) -> list:
    """导出目录下所有可下载文件：[(relpath(posix), abspath, size)]，跳过隐藏/临时文件。"""
    out = []
    if not os.path.isdir(root):
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith(".") or name.endswith(".part"):
                continue
            path = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            out.append((rel, path, size))
    out.sort(key=lambda t: t[0])
    return out


def dir_stats(root: str) -> dict:
    """采集目录的摘要计数：文件数、总字节、segment 数、各分类数量。"""
    stats = {"files": 0, "bytes": 0, "segments": 0, "boot": 0, "logs": 0, "epl": 0, "calib": 0}
    segs = set()
    for rel, _path, size in list_export_files(root):
        stats["files"] += 1
        stats["bytes"] += size
        head = rel.split("/", 1)[0]
        if head == "routes":
            parts = rel.split("/")
            if len(parts) >= 3:
                segs.add((parts[1], parts[2]))
        elif head == "boot":
            stats["boot"] += 1
        elif head == "log":
            stats["logs"] += 1
        elif head == "epl":
            stats["epl"] += 1
        elif head == "calib":
            stats["calib"] += 1
    stats["segments"] = len(segs)
    return stats


def _tree_bytes(root: str) -> int:
    return dir_stats(root)["bytes"]


# --------------------------------------------------------------------------- 网络小工具

def local_ip() -> str:
    """本机在局域网里的地址；拿不到就退回 USB 网络共享的固定地址。"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return TETHER_FALLBACK_IP


def collector_url(port: int = DEFAULT_PORT, ip: str = "") -> str:
    """给用户看/编二维码的完整地址（同一局域网内直连，不设 token）。"""
    return f"http://{ip or local_ip()}:{int(port)}/"


# --------------------------------------------------------------------------- 采集器

class Collector:
    """把一个采集快照（routes + boot + swaglog + epl + crash + params）镜像到 `root`。"""

    def __init__(self, realdata: str, root: str, swaglog_root: str = "", epl_root: str = "",
                 crash_root: str = "", params_dir: str = "",
                 max_bytes: int = DEFAULT_MAX_BYTES, keep_routes: int = DEFAULT_KEEP_ROUTES,
                 keep_boot: int = DEFAULT_KEEP_BOOT, keep_logs: int = DEFAULT_KEEP_LOG_FILES,
                 keep_epl: int = DEFAULT_KEEP_EPL, keep_crash: int = DEFAULT_KEEP_CRASH,
                 keep_calib: int = DEFAULT_KEEP_CALIB) -> None:
        self.realdata = realdata
        self.root = root
        self.swaglog_root = swaglog_root
        self.epl_root = epl_root
        self.crash_root = crash_root
        self.params_dir = params_dir
        self.max_bytes = max_bytes
        self.keep_routes = keep_routes
        self.keep_boot = keep_boot
        self.keep_logs = keep_logs
        self.keep_epl = keep_epl
        self.keep_crash = keep_crash
        self.keep_calib = keep_calib

    # ------------------------------------------------------------ 同步

    def sync_once(self) -> dict:
        """跑一遍全量镜像 + 配额；返回统计（不会因为某个源缺失而抛异常）。"""
        stats = {"copied": 0, "skipped": 0, "dropped": 0,
                 "routes": 0, "boot": 0, "log": 0, "epl": 0, "crash": 0, "params": 0, "calib": 0}
        self._sync_routes(stats)
        self._sync_boot(stats)
        self._sync_logs(stats)
        self._sync_epl(stats)
        self._sync_calib(stats)
        self._sync_crash(stats)
        self._sync_params(stats)
        stats["dropped"] = self.enforce_quota()
        self._write_meta(stats)
        now = dir_stats(self.root)
        stats["files"] = now["files"]
        stats["bytes"] = now["bytes"]
        return stats

    def _copy_count(self, src: str, dst: str, stats: dict, bucket: str) -> None:
        if copy_if_changed(src, dst):
            stats["copied"] += 1
            stats[bucket] += 1

    def _sync_routes(self, stats: dict) -> None:
        routes = list_route_dirs(self.realdata)
        if self.keep_routes > 0:
            routes = routes[-self.keep_routes:]
        for route_name, route_path in routes:
            for seg_name, seg_path in list_segments(route_path):
                if os.path.exists(os.path.join(seg_path, LOCK_NAME)):
                    stats["skipped"] += 1
                    continue
                for fname in ROUTE_FILES:
                    src = os.path.join(seg_path, fname)
                    if not os.path.isfile(src):
                        continue
                    dst = os.path.join(self.root, "routes", route_name, seg_name, fname)
                    self._copy_count(src, dst, stats, "routes")

    def _sync_boot(self, stats: dict) -> None:
        boot_dir = os.path.join(self.realdata, "boot")
        files = _list_dir(boot_dir, suffix=".zst")
        if self.keep_boot > 0:
            files = files[-self.keep_boot:]
        for name, path in files:
            self._copy_count(path, os.path.join(self.root, "boot", name), stats, "boot")

    def _sync_logs(self, stats: dict) -> None:
        if not self.swaglog_root:
            return
        files = _list_dir(self.swaglog_root, prefix="swaglog")
        if self.keep_logs > 0:
            files = files[-self.keep_logs:]
        for name, path in files:
            self._copy_count(path, os.path.join(self.root, "log", name), stats, "log")

    def _sync_epl(self, stats: dict) -> None:
        if not self.epl_root:
            return
        files = _list_dir(self.epl_root, suffix=".jsonl")
        if self.keep_epl > 0:
            files = files[-self.keep_epl:]
        for name, path in files:
            self._copy_count(path, os.path.join(self.root, "epl", name), stats, "epl")

    def _sync_calib(self, stats: dict) -> None:
        """原地标定会话目录 `<epl_root>/calib/<session>/` → `<root>/calib/<session>/`。

        只镜像会话目录里的文件（samples.jsonl / summary.json / meta.json）；
        `<epl_root>/calib/live.json` 是实时状态，由 27190 的 /calib/state 直接读，不镜像。
        """
        if not self.epl_root:
            return
        src_root = os.path.join(self.epl_root, "calib")
        sessions = sorted(n for n in _safe_listdir(src_root)
                          if not n.startswith(".") and os.path.isdir(os.path.join(src_root, n)))
        if self.keep_calib > 0:
            sessions = sessions[-self.keep_calib:]
        for name in sessions:
            sess_src = os.path.join(src_root, name)
            for dirpath, dirnames, filenames in os.walk(sess_src):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for fname in sorted(filenames):
                    if fname.startswith(".") or fname.endswith(".part"):
                        continue
                    src = os.path.join(dirpath, fname)
                    rel = os.path.relpath(src, sess_src)
                    dst = os.path.join(self.root, "calib", name, rel)
                    self._copy_count(src, dst, stats, "calib")

    def _sync_crash(self, stats: dict) -> None:
        if not self.crash_root:
            return
        files = []
        for name in _safe_listdir(self.crash_root):
            if name.startswith("tombstone") or name.endswith(".crash"):
                path = os.path.join(self.crash_root, name)
                if os.path.isfile(path):
                    files.append((name, path))
        files.sort(key=lambda t: (_file_stat(t[1]) or (0, 0.0))[1])
        if self.keep_crash > 0:
            files = files[-self.keep_crash:]
        for name, path in files:
            self._copy_count(path, os.path.join(self.root, "crash", name), stats, "crash")

    def _sync_params(self, stats: dict) -> None:
        if not self.params_dir:
            return
        for key in PARAM_FILES:
            src = os.path.join(self.params_dir, key)
            if os.path.isfile(src):
                self._copy_count(src, os.path.join(self.root, "params", key), stats, "params")

    # ------------------------------------------------------------ 配额

    def _segments_oldest_first(self) -> list:
        out = []
        routes_dir = os.path.join(self.root, "routes")
        for route_name, route_path in sorted(
                ((n, os.path.join(routes_dir, n)) for n in _safe_listdir(routes_dir)
                 if os.path.isdir(os.path.join(routes_dir, n)))):
            for seg_name, seg_path in list_segments(route_path):
                out.append(((route_name, _seg_index(seg_name), seg_name), seg_path))
        out.sort(key=lambda t: t[0])
        return [p for _, p in out]

    def enforce_quota(self) -> int:
        """超配额时删最老的 segment；返回删掉的文件数。最新一段永远保留。"""
        if self.max_bytes <= 0:
            return 0
        dropped = 0
        segs = self._segments_oldest_first()
        while len(segs) > 1 and _tree_bytes(self.root) > self.max_bytes:
            seg_path = segs.pop(0)
            dropped += _rmtree_count(seg_path)
            parent = os.path.dirname(seg_path)
            try:
                if os.path.isdir(parent) and not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass
        return dropped

    # ------------------------------------------------------------ 摘要

    def _write_meta(self, stats: dict) -> None:
        import json
        meta = {
            "version": 1,
            "updated": round(time.time(), 3),
            "realdata": self.realdata,
            "limits": {"max_bytes": self.max_bytes, "keep_routes": self.keep_routes,
                       "keep_boot": self.keep_boot, "keep_logs": self.keep_logs,
                       "keep_epl": self.keep_epl, "keep_crash": self.keep_crash,
                       "keep_calib": self.keep_calib},
            "last_sync": {k: stats[k] for k in ("copied", "skipped", "dropped")},
        }
        try:
            os.makedirs(self.root, exist_ok=True)
            tmp = os.path.join(self.root, "meta.json.part")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
            os.replace(tmp, os.path.join(self.root, "meta.json"))
        except OSError:
            pass


def _safe_listdir(directory: str) -> list:
    try:
        return os.listdir(directory)
    except OSError:
        return []


def _rmtree_count(path: str) -> int:
    """删目录，返回删掉的文件个数。"""
    n = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        n += len(filenames)
    try:
        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass
    return n
