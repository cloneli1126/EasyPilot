"""设备端只读 HTTP 导出服务（标准库 http.server）—— 采集数据的"扫码 / 输地址"出口。

同一局域网内直连，**不设 token**（服务只监听车机局域网地址，不暴露公网）：

    GET /               → 文件列表页（单文件链接 + all.zip + 原地标定动画入口）
    GET /f/<relpath>    → 下载单个文件
    GET /all.zip        → 全部打包（ZIP_STORED：rlog/qlog 本身已是 zst）
    GET /calib/         → 原地标定的手机提示页（一页 HTML，方向盘/踏板/按键动画）
    GET /calib/state    → 当前标定状态（读 <root 同级>/calib/live.json，epl_calibd 写）

只读、只监听给定端口；不提供上传/删除。
"""

import html
import os
import tempfile
import threading
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from .epl_collector import DEFAULT_PORT, list_export_files
except ImportError:                      # 平铺进 selfdrive/controls/lib 之后的导入方式
    from epl_collector import DEFAULT_PORT, list_export_files

_CHUNK = 64 * 1024


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def resolve_inside(root: str, rel: str):
    """把 URL 里的相对路径解析成 root 内的真实路径；越界/空返回 None。"""
    rel = (rel or "").strip()
    if not rel or "\0" in rel:
        return None
    root_abs = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root_abs, rel.replace("/", os.sep)))
    if target != root_abs and not target.startswith(root_abs + os.sep):
        return None
    return target


def build_zip(root: str, dest: str) -> int:
    """把 root 下所有可导出文件打进 dest（不压缩，zst 已经压过）。返回文件数。"""
    n = 0
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_STORED) as zf:
        for rel, path, _size in list_export_files(root):
            try:
                zf.write(path, rel)
                n += 1
            except OSError:
                continue
    return n


def _load_calib_page():
    """拿到原地标定提示页的 HTML 构造器。

    openpilot 树里 epl_calib_page.py 和本文件都在 selfdrive/controls/lib/（同目录直接导入）；
    EasyPilot 仓库里它在 src/features/calibration/，这里按相对路径兜底加载。
    """
    try:
        from .epl_calib_page import calib_page_html
        return calib_page_html
    except ImportError:
        pass
    try:
        from epl_calib_page import calib_page_html
        return calib_page_html
    except ImportError:
        pass
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "calibration", "epl_calib_page.py")
    spec = importlib.util.spec_from_file_location("epl_calib_page", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.calib_page_html


def _index_html(root: str) -> bytes:
    files = list_export_files(root)
    total = sum(size for _, _, size in files)
    rows = []
    for rel, _path, size in files:
        href = "f/" + urllib.parse.quote(rel, safe="/")
        rows.append(
            '<tr><td><a href="%s">%s</a></td><td class="s">%s</td></tr>'
            % (href, html.escape(rel), human_size(size))
        )
    if not rows:
        rows.append('<tr><td colspan="2">（还没有采集到文件）</td></tr>')
    page = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>EasyPilot 数据采集</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:20px;background:#111;color:#ddd}"
        "a{color:#4ad}table{border-collapse:collapse;width:100%%}"
        "td{padding:6px 4px;border-bottom:1px solid #333;word-break:break-all}"
        "td.s{text-align:right;white-space:nowrap;color:#999}"
        ".top{margin:12px 0;padding:10px 14px;background:#1d1d1d;border-radius:10px}"
        ".zip{display:inline-block;padding:8px 14px;background:#2a6;color:#fff;"
        "border-radius:8px;text-decoration:none}</style></head><body>"
        "<h2>EasyPilot 数据采集</h2>"
        "<div class='top'>共 %d 个文件 / %s<br><br>"
        "<a class='zip' href='all.zip'>下载全部（zip）</a> "
        "<a class='zip' href='calib/'>原地标定动画提示</a></div>"
        "<table>%s</table></body></html>"
        % (len(files), human_size(total), "".join(rows))
    )
    return page.encode("utf-8")


def _make_handler(server) -> type:
    root = server.root

    class Handler(BaseHTTPRequestHandler):
        server_version = "EplExport"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # noqa: A003 - 静默：别把日志刷进 manager 的 stdout
            return

        # ---------------- 响应小工具

        def _send_bytes(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_404(self) -> None:
            self._send_bytes(404, b"not found", "text/plain; charset=utf-8")

        def _send_file_path(self, target: str, download_name: str,
                            ctype: str = "application/octet-stream") -> None:
            try:
                size = os.path.getsize(target)
                f = open(target, "rb")
            except OSError:
                self._send_404()
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition",
                                 'attachment; filename="%s"' % urllib.parse.quote(download_name))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while True:
                    chunk = f.read(_CHUNK)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            finally:
                f.close()

        # ---------------- 路由

        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
            try:
                self._dispatch()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                try:
                    self._send_bytes(500, b"internal error", "text/plain; charset=utf-8")
                except Exception:
                    pass

        def _dispatch(self) -> None:
            path = urllib.parse.urlsplit(self.path).path
            parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
            if not parts:
                self._send_bytes(200, _index_html(root))
                return
            if parts == ["all.zip"]:
                self._send_zip()
                return
            if parts == ["calib"]:
                self._send_bytes(200, _load_calib_page()())
                return
            if parts == ["calib", "state"]:
                live = os.path.join(os.path.dirname(root), "calib", "live.json")
                try:
                    with open(live, "rb") as f:
                        body = f.read()
                except OSError:
                    self._send_404()
                    return
                self._send_bytes(200, body, "application/json; charset=utf-8")
                return
            if parts[0] == "f" and len(parts) >= 2:
                target = resolve_inside(root, "/".join(parts[1:]))
                if target is None or not os.path.isfile(target):
                    self._send_404()
                    return
                self._send_file_path(target, os.path.basename(target))
                return
            self._send_404()

        def _send_zip(self) -> None:
            tmp = tempfile.NamedTemporaryFile(prefix="epl_export_", suffix=".zip", delete=False)
            tmp.close()
            try:
                with server.zip_lock:
                    build_zip(root, tmp.name)
                self._send_file_path(tmp.name, "epl-export.zip", ctype="application/zip")
            finally:
                try:
                    os.remove(tmp.name)
                except OSError:
                    pass

    return Handler


class ExportServer:
    """在后台线程里跑的只读导出服务；start()/stop() 幂等。"""

    def __init__(self, root: str, host: str = "0.0.0.0", port: int = DEFAULT_PORT) -> None:
        self.root = os.path.abspath(root)
        self.host = host
        self.port = int(port)
        self.zip_lock = threading.Lock()
        self._httpd = None
        self._thread = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> tuple:
        """起服务，返回 (host, 实际端口)。端口传 0 让系统分配（测试用）。"""
        if self._httpd is not None:
            return self.host, self.port
        httpd = ThreadingHTTPServer((self.host, self.port), _make_handler(self))
        httpd.daemon_threads = True
        self.port = httpd.server_address[1]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        name="epl-export", daemon=True)
        self._thread.start()
        return self.host, self.port

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        thread, self._thread = self._thread, None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None:
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
