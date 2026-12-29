"""EasyPilot 模型管理器：刷新列表、下载校验、切换生效（纯标准库，Params 注入）。

职责全在这里，守护进程 epl_model_managerd.py 只负责循环调用 tick()；
设置页只读写下面这几个 Params（params_keys.h 已注册）：

  EplModelCatalogUrl  STRING  列表地址，留空用内置大本营地址
  EplModelRefresh     INT     UI「刷新」时自增；变了就重新拉列表
  EplModelWant        STRING  UI 选中的模型 id（stock = 官方内置）
  EplModelRequest     INT     UI「应用」时自增；变了就处理一次（失败不自动重试）
  EplModelActive      STRING  已生效的模型 id（modeld 读这个）
  EplModelDownloading STRING  正在下载的模型 id（空 = 空闲）
  EplModelProgress    INT     0-100（卡在哪个文件都按总字节算）
  EplModelError       STRING  最近一次错误（空 = 正常）
  EplModelClearCache  INT     UI「清理」时自增；变了就删除未使用模型目录与 .cache

设计取舍：
  * 下载先落 `<root>/.cache/<id>/<file>.part`，支持 HTTP Range 续传；
    所有文件 sha256 通过后才原子换到 `<root>/<id>/`，半截模型永远不会被 modeld 看到。
  * 请求是"序号驱动"的：失败后不会每个 tick 自动重试（否则网络断了会刷屏），
    用户再点一次就再试一次；半截 .part 还在，能从断点接着下。
  * 下载中用户换了别的模型：progress 回调里检查 Request/Want，立刻中止当前下载。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import time
import urllib.error
import urllib.request

try:
    from .epl_models import (
        CACHE_DIR_NAME, CATALOG_CACHE_NAME, DEFAULT_CATALOG_URL, MAIN_PKL, SCHEMA,
        STATE_NAME, STOCK_ID, CatalogError, ModelEntry, build_manifest, cache_dir,
        clear_unused_models, decode_str, default_root, is_installed, load_catalog_cache,
        load_cached_catalog, model_dir, parse_catalog, read_json, safe_model_id,
        sha256_file, verify_file, write_json_atomic,
    )
except ImportError:  # 平铺进 selfdrive/controls/lib 之后的导入方式
    from epl_models import (
        CACHE_DIR_NAME, CATALOG_CACHE_NAME, DEFAULT_CATALOG_URL, MAIN_PKL, SCHEMA,
        STATE_NAME, STOCK_ID, CatalogError, ModelEntry, build_manifest, cache_dir,
        clear_unused_models, decode_str, default_root, is_installed, load_catalog_cache,
        load_cached_catalog, model_dir, parse_catalog, read_json, safe_model_id,
        sha256_file, verify_file, write_json_atomic,
    )

UA = "EasyPilot-models/1"
CATALOG_MAX_BYTES = 1024 * 1024
CATALOG_RETRY_S = 60.0            # 列表刷新失败后至少隔这么久再自动重试
CATALOG_MAX_AGE_S = 24 * 3600.0   # 缓存超过 1 天自动刷新一次
DOWNLOAD_ATTEMPTS = 2
DOWNLOAD_TIMEOUT_S = 20.0
DEFAULT_CHUNK = 64 * 1024
PROGRESS_MIN_INTERVAL_S = 0.2
CANCEL_CHECK_INTERVAL_S = 0.25

ERR_REFRESH = "列表刷新失败"
ERR_SAVE_CATALOG = "保存模型列表失败"
ERR_DOWNLOAD = "下载失败"

# 公共模型列表里的文件都在 huggingface.co；国内直连失败时按原设备策略回退 hf-mirror。
URL_MIRRORS = (
    ("https://huggingface.co/", "https://hf-mirror.com/"),
)


def candidate_urls(url: str) -> list[str]:
    out = [url]
    for src, dst in URL_MIRRORS:
        if url.startswith(src):
            alt = dst + url[len(src):]
            if alt not in out:
                out.append(alt)
    return out


class DownloadCancelled(Exception):
    """用户换了别的模型 / 又点了恢复内置。"""


class DownloadError(Exception):
    """单个文件的下载或校验失败。"""


# --------------------------------------------------------------------------- Params 读写

def read_str(params, key: str) -> str:
    try:
        return decode_str(params.get(key))
    except Exception:
        return ""


def read_int(params, key: str, default: int = 0) -> int:
    try:
        v = params.get(key)
    except Exception:
        return default
    if v is None:
        return default
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("ascii", "ignore")
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def put_str(params, key: str, value: str) -> None:
    try:
        params.put(key, str(value))
    except Exception:
        pass


def put_int(params, key: str, value: int) -> None:
    try:
        params.put(key, int(value))
    except Exception:
        try:
            params.put(key, str(int(value)))
        except Exception:
            pass


# --------------------------------------------------------------------------- HTTPS / 请求

def default_ca_candidates() -> list[str]:
    return [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca", "root.crt"),
        "/data/easypilot/ca/root.crt",
    ]


def resolve_ca(params) -> str:
    """复用日志上传的 EplLogUploadCa（路径或内联 PEM），留空时找内置 CA 文件。"""
    ca = read_str(params, "EplLogUploadCa")
    if ca:
        return ca
    for path in default_ca_candidates():
        if os.path.isfile(path):
            return path
    return ""


def build_ssl_context(ca: str = "") -> ssl.SSLContext:
    if not ca:
        return ssl.create_default_context()
    if "-----BEGIN CERTIFICATE-----" in ca:
        return ssl.create_default_context(cadata=ca)
    if os.path.isfile(ca):
        return ssl.create_default_context(cafile=ca)
    # 给了路径但文件不在：别静默退回系统 CA，否则自签服务器只会报一个看不懂的 verify failed
    raise FileNotFoundError(f"CA 文件不存在: {ca}")


def open_url(url: str, timeout: float = DOWNLOAD_TIMEOUT_S, ca: str = "", headers: dict | None = None):
    h = {"User-Agent": UA, "Accept-Encoding": "identity"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    kwargs = {"timeout": timeout}
    if url.lower().startswith("https://"):
        kwargs["context"] = build_ssl_context(ca)
    return urllib.request.urlopen(req, **kwargs)


def friendly_error(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return f"网络不可达（{exc.reason}）"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "请求超时"
    if isinstance(exc, (CatalogError, DownloadError, FileNotFoundError)):
        return str(exc)
    text = str(exc).strip()
    return text if text else exc.__class__.__name__


def fetch_catalog(url: str, ca: str = "", timeout: float = DOWNLOAD_TIMEOUT_S) -> dict:
    with open_url(url, timeout=timeout, ca=ca, headers={"Accept": "application/json"}) as resp:
        data = resp.read(CATALOG_MAX_BYTES + 1)
    if len(data) > CATALOG_MAX_BYTES:
        raise CatalogError("模型列表超过 1 MB")
    try:
        obj = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CatalogError(f"模型列表不是合法 JSON：{exc}") from exc
    if not isinstance(obj, dict):
        raise CatalogError("模型列表顶层必须是对象")
    return obj


def _content_range_total(value: str) -> int:
    try:
        total = value.rsplit("/", 1)[1].strip()
        return int(total) if total.isdigit() else 0
    except (IndexError, ValueError):
        return 0


def probe_size(urls, ca: str = "", timeout: float = DOWNLOAD_TIMEOUT_S) -> tuple[str, int]:
    """用 Range: bytes=0-0 探测模型文件总大小；依次尝试 url / hf-mirror。

    公共 v25 列表不提供 size，所以下载前先探测一次，既拿到进度分母，也能
    在建连阶段就完成主站→镜像的切换。返回 (可用 URL, 总字节)；总字节未知
    时返回 0，仍允许继续流式下载并最终靠 SHA256 校验。
    """
    candidates = [urls] if isinstance(urls, str) else list(urls)
    last_exc: BaseException | None = None
    for url in candidates:
        try:
            with open_url(url, timeout=timeout, ca=ca, headers={"Range": "bytes=0-0"}) as resp:
                status = getattr(resp, "status", None) or getattr(resp, "code", 200) or 200
                if status == 206:
                    total = _content_range_total(resp.headers.get("Content-Range", ""))
                    if total > 0:
                        return url, total
                elif status == 200:
                    cl = resp.headers.get("Content-Length", "")
                    if cl.isdigit() and int(cl) > 0:
                        return url, int(cl)
                return url, 0
        except Exception as exc:  # noqa: BLE001 - 逐个镜像尝试，最后保留最后错误
            last_exc = exc
    if last_exc is not None:
        raise last_exc
    return (candidates[0] if candidates else ""), 0


def download_to_part(url, part_path: str, expected_sha: str, expected_size: int,
                     ca: str = "", timeout: float = DOWNLOAD_TIMEOUT_S,
                     chunk_size: int = DEFAULT_CHUNK, progress_cb=None, cancel_check=None) -> str:
    """把 url（或候选 URL 列表）下载到 part_path，已存在则 Range 续传。

    expected_size=0 表示未知（公共 v25 列表不带 size）：会尝试从响应头
    Content-Length / Content-Range 补出总大小；仍未知时只靠 sha256 校验。
    主站连接失败会依次尝试 hf-mirror，半截 .part 保留用于下一候选续传。
    成功返回 part_path；失败抛 DownloadError / DownloadCancelled / 底层异常。
    """
    expected_size = int(expected_size or 0)
    candidates = [url] if isinstance(url, str) else list(url)
    if not candidates:
        raise DownloadError("没有可用的下载地址")
    os.makedirs(os.path.dirname(part_path) or ".", exist_ok=True)

    have = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
    if expected_size > 0 and have > expected_size:
        os.remove(part_path)
        have = 0
    if cancel_check and cancel_check():
        raise DownloadCancelled()

    last_exc: BaseException | None = None
    for idx, cur_url in enumerate(candidates):
        if idx > 0:
            if expected_size <= 0:
                try:
                    probed_url, probed = probe_size(cur_url, ca=ca, timeout=timeout)
                    if probed > 0:
                        expected_size = probed
                    cur_url = probed_url
                except Exception:
                    pass
            if cancel_check and cancel_check():
                raise DownloadCancelled()
        try:
            headers = {"Range": f"bytes={have}-"} if have > 0 else None
            with open_url(cur_url, timeout=timeout, ca=ca, headers=headers) as resp:
                status = getattr(resp, "status", None) or getattr(resp, "code", 200) or 200
                if expected_size <= 0:
                    if status == 206:
                        total = _content_range_total(resp.headers.get("Content-Range", ""))
                        if total > 0:
                            expected_size = total
                    elif status == 200:
                        cl = resp.headers.get("Content-Length", "")
                        if cl.isdigit() and int(cl) > 0:
                            expected_size = int(cl)
                if have > 0 and status == 206:
                    mode = "ab"
                else:
                    # 服务器不支持 Range（返回 200）就从头来
                    have = 0
                    mode = "wb"
                last_cancel = 0.0
                with open(part_path, mode) as f:
                    while True:
                        block = resp.read(chunk_size)
                        if not block:
                            break
                        f.write(block)
                        have += len(block)
                        if expected_size > 0 and have > expected_size:
                            f.close()
                            try:
                                os.remove(part_path)
                            except OSError:
                                pass
                            raise DownloadError("服务器返回的数据比预期大")
                        if progress_cb:
                            progress_cb(have)
                        if cancel_check:
                            now = time.monotonic()
                            if now - last_cancel >= CANCEL_CHECK_INTERVAL_S or last_cancel == 0.0:
                                last_cancel = now
                                if cancel_check():
                                    raise DownloadCancelled()
            last_exc = None
            break
        except DownloadCancelled:
            raise
        except DownloadError:
            raise
        except Exception as exc:  # noqa: BLE001 - 当前地址失败，换镜像 / 交给上层重试
            last_exc = exc

    if last_exc is not None:
        raise last_exc

    actual = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
    if expected_size > 0 and actual != expected_size:
        raise DownloadError(f"文件大小不符：{actual}/{expected_size}")
    if actual <= 0:
        raise DownloadError("下载结果为空")
    if sha256_file(part_path).lower() != expected_sha.lower():
        # 坏文件不留着续传，否则下次会把坏前缀接着用
        try:
            os.remove(part_path)
        except OSError:
            pass
        raise DownloadError("SHA256 校验失败")
    return part_path


# --------------------------------------------------------------------------- 管理器

class ModelManager:
    def __init__(self, params, root: str = "", now_fn=None,
                 timeout: float = DOWNLOAD_TIMEOUT_S, chunk_size: int = DEFAULT_CHUNK,
                 sleep_fn=time.sleep):
        self.params = params
        self.root = root or default_root()
        self.now = now_fn or time.time
        self.timeout = timeout
        self.chunk_size = max(1024, int(chunk_size))
        self.sleep = sleep_fn

    # ------------------------------------------------------------ 参数/状态

    def _ca(self) -> str:
        return resolve_ca(self.params)

    def catalog_url(self) -> str:
        return read_str(self.params, "EplModelCatalogUrl").strip() or DEFAULT_CATALOG_URL

    def _state_path(self) -> str:
        return os.path.join(self.root, STATE_NAME)

    def _load_state(self) -> dict:
        st = read_json(self._state_path())
        return st if isinstance(st, dict) else {}

    def _save_state(self, st: dict) -> None:
        try:
            write_json_atomic(self._state_path(), st)
        except OSError:
            pass

    def _set_error(self, message: str) -> None:
        put_str(self.params, "EplModelError", message)

    def entries(self) -> list[ModelEntry]:
        return load_cached_catalog(self.root)

    def find_entry(self, model_id: str) -> ModelEntry | None:
        for entry in self.entries():
            if entry.id == model_id:
                return entry
        return None

    # ------------------------------------------------------------ 列表

    def refresh_catalog(self) -> bool:
        url = self.catalog_url()
        try:
            data = fetch_catalog(url, ca=self._ca(), timeout=self.timeout)
            parse_catalog(data, url)   # 校验不通过就不写缓存
        except Exception as exc:  # noqa: BLE001 - 一切失败都转成用户能看懂的 EplModelError
            self._set_error(f"{ERR_REFRESH}：{friendly_error(exc)}")
            return False

        cache = {
            "schema": SCHEMA,
            "catalog_url": url,
            "fetched_at": int(self.now()),
            "data": data,
        }
        try:
            write_json_atomic(os.path.join(self.root, CATALOG_CACHE_NAME), cache)
        except OSError as exc:
            self._set_error(f"{ERR_SAVE_CATALOG}：{exc}")
            return False

        cur = read_str(self.params, "EplModelError")
        if cur.startswith(ERR_REFRESH) or cur.startswith(ERR_SAVE_CATALOG):
            self._set_error("")
        return True

    # ------------------------------------------------------------ 应用/下载

    def apply_model(self, want_id, cancel_check=None) -> bool:
        want = decode_str(want_id) or STOCK_ID
        if want == STOCK_ID:
            put_str(self.params, "EplModelActive", STOCK_ID)
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 0)
            self._set_error("")
            return True

        if not safe_model_id(want):
            self._set_error(f"模型 id 不合法：{want}")
            return False

        entry = self.find_entry(want)
        if entry is None:
            self._set_error(f"列表里没有模型：{want}")
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 0)
            return False

        if is_installed(self.root, entry):
            put_str(self.params, "EplModelActive", want)
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 0)
            self._set_error("")
            return True

        return self._download_and_install(entry, cancel_check)

    def _download_and_install(self, entry: ModelEntry, cancel_check=None) -> bool:
        put_str(self.params, "EplModelDownloading", entry.id)
        put_int(self.params, "EplModelProgress", 0)
        self._set_error("")

        work = cache_dir(self.root, entry.id)
        os.makedirs(work, exist_ok=True)
        expected_names = {f.name for f in entry.files}
        sizes: dict[str, int] = {}
        source_urls: dict[str, list[str]] = {}
        for f in entry.files:
            urls = candidate_urls(f.url)
            size = f.size
            if size <= 0:
                # 公共 v25 列表不带 size：先探测真实大小，顺便确定主站/镜像哪个通。
                try:
                    best_url, probed = probe_size(urls, ca=self._ca(), timeout=self.timeout)
                    if probed > 0:
                        size = probed
                    urls = [best_url] + [u for u in urls if u != best_url]
                except Exception:
                    pass
            sizes[f.name] = size
            source_urls[f.name] = urls
        total_known = sum(sizes.values())
        total = max(1, total_known)
        done_before = [0]
        last_progress = [-1]
        last_write = [0.0]

        def on_progress(have: int) -> None:
            if total_known <= 0:
                return  # 大小未知时保持 0，UI 显示不确定进度
            done = done_before[0] + have
            pct = min(99, int(done * 100 / total))
            now = time.monotonic()
            if pct != last_progress[0] and now - last_write[0] >= PROGRESS_MIN_INTERVAL_S:
                last_progress[0] = pct
                last_write[0] = now
                put_int(self.params, "EplModelProgress", pct)

        try:
            for f in entry.files:
                fsize = sizes.get(f.name, 0)
                part = os.path.join(work, f.name + ".part")
                ready = os.path.join(work, f.name)
                if os.path.isfile(ready) and verify_file(ready, f.sha256, fsize):
                    done_before[0] += fsize or (os.path.getsize(ready) if os.path.isfile(ready) else 0)
                    on_progress(0)
                    continue

                last_exc: BaseException | None = None
                for attempt in range(DOWNLOAD_ATTEMPTS):
                    try:
                        download_to_part(
                            source_urls.get(f.name, [f.url]), part, f.sha256, fsize, ca=self._ca(),
                            timeout=self.timeout, chunk_size=self.chunk_size,
                            progress_cb=on_progress, cancel_check=cancel_check,
                        )
                        os.replace(part, ready)
                        last_exc = None
                        break
                    except DownloadCancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 记录最后一次失败原因
                        last_exc = exc
                        if attempt + 1 < DOWNLOAD_ATTEMPTS:
                            self.sleep(1.0)
                if last_exc is not None:
                    raise DownloadError(friendly_error(last_exc))

                done_before[0] += fsize or (os.path.getsize(ready) if os.path.isfile(ready) else 0)
                on_progress(0)

            # 清掉缓存目录里不属于当前列表的多余文件（例如上次版本多出来的 pkl）
            for name in os.listdir(work):
                if name.endswith(".part") or name in expected_names:
                    continue
                if name != "manifest.json":
                    try:
                        os.remove(os.path.join(work, name))
                    except OSError:
                        pass

            manifest = build_manifest(entry, int(self.now()))
            write_json_atomic(os.path.join(work, "manifest.json"), manifest)

            final_dir = model_dir(self.root, entry.id)
            old_dir = final_dir + ".old"
            if os.path.isdir(old_dir):
                shutil.rmtree(old_dir, ignore_errors=True)
            if os.path.isdir(final_dir):
                os.replace(final_dir, old_dir)
                try:
                    os.replace(work, final_dir)
                except OSError:
                    os.replace(old_dir, final_dir)
                    raise
                shutil.rmtree(old_dir, ignore_errors=True)
            else:
                os.replace(work, final_dir)

            if not is_installed(self.root, entry):
                raise DownloadError("安装后校验失败")

            put_str(self.params, "EplModelActive", entry.id)
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 100)
            self._set_error("")
            return True
        except DownloadCancelled:
            # 用户换了别的模型：不报错，.part 留着下一次续传
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 0)
            return False
        except Exception as exc:  # noqa: BLE001
            put_str(self.params, "EplModelDownloading", "")
            put_int(self.params, "EplModelProgress", 0)
            self._set_error(f"{ERR_DOWNLOAD}：{friendly_error(exc)}")
            return False

    # ------------------------------------------------------------ 守护进程每拍

    def tick(self) -> dict:
        """处理一次刷新/一次应用/一次清理缓存请求；返回 {refreshed, applied, cleared, error}。"""
        out = {"refreshed": False, "applied": None, "cleared": None, "error": ""}
        st = self._load_state()
        now = float(self.now())

        if not read_str(self.params, "EplModelActive"):
            put_str(self.params, "EplModelActive", STOCK_ID)

        # 1) 模型列表：UI 刷新序号变了 / 缓存没拉过 / 地址变了 / 超过一天
        refresh_seq = read_int(self.params, "EplModelRefresh", 0)
        cache = load_catalog_cache(self.root)
        cache_missing = cache is None
        cache_url = decode_str((cache or {}).get("catalog_url"))
        fetched_at = float((cache or {}).get("fetched_at", 0) or 0)
        url = self.catalog_url()
        # url_changed 同时看"缓存里成功拉过的地址"和"上次尝试的地址"：
        # 地址 A 失败后改回缓存里的地址 B，也要立刻重试，不能等 60 秒
        last_try_url = decode_str(st.get("last_try_url"))
        url_changed = ((not cache_missing) and cache_url != url) or last_try_url != url
        stale = (not cache_missing) and (now - fetched_at > CATALOG_MAX_AGE_S)
        seq_changed = refresh_seq != int(st.get("last_refresh_seq", 0) or 0)
        need_refresh = seq_changed or cache_missing or url_changed or stale

        if need_refresh:
            last_try = float(st.get("last_refresh_try", 0) or 0)
            if seq_changed or url_changed or now - last_try >= CATALOG_RETRY_S:
                ok = self.refresh_catalog()
                out["refreshed"] = ok
                st["last_refresh_try"] = now
                st["last_try_url"] = url
                if ok:
                    st["last_refresh_seq"] = refresh_seq
                self._save_state(st)

        # 2) 模型请求：序号变了才处理一次
        req = read_int(self.params, "EplModelRequest", 0)
        last_req = int(st.get("last_request_seq", 0) or 0)
        if req > 0 and req != last_req:
            want = read_str(self.params, "EplModelWant") or STOCK_ID

            def cancel_check() -> bool:
                return (read_int(self.params, "EplModelRequest", 0) != req or
                        (read_str(self.params, "EplModelWant") or STOCK_ID) != want)

            ok = self.apply_model(want, cancel_check=cancel_check)
            out["applied"] = want if ok else None
            st["last_request_seq"] = req
            self._save_state(st)

        # 3) 清理缓存：序号变了才处理一次；下载进行中跳过，避免删掉续传用的 .part
        clear_seq = read_int(self.params, "EplModelClearCache", 0)
        last_clear = int(st.get("last_clear_cache_seq", 0) or 0)
        if clear_seq > 0 and clear_seq != last_clear:
            if read_str(self.params, "EplModelDownloading"):
                self._set_error("正在下载模型，结束后再清理缓存")
                out["cleared"] = {"removed_models": [], "files": 0, "bytes": 0, "skipped": True}
            else:
                active = read_str(self.params, "EplModelActive") or STOCK_ID
                try:
                    res = clear_unused_models(self.root, active)
                    out["cleared"] = res
                    self._set_error("")
                except Exception as exc:  # noqa: BLE001
                    self._set_error(f"清理缓存失败：{friendly_error(exc)}")
                    out["cleared"] = {"removed_models": [], "files": 0, "bytes": 0}
            st["last_clear_cache_seq"] = clear_seq
            self._save_state(st)

        out["error"] = read_str(self.params, "EplModelError")
        return out
