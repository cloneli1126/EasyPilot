"""端到端演练：假设备上传 -> 服务器落盘 -> fetch 工具拉回并摘要。

不起真实网络外部依赖，只在本机 127.0.0.1 上跑，用于 CI/本地验证。
用法：python tools/e2e_telemetry.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "src", "features", "telemetry"))

import epl_log        # noqa: E402
import epl_upload     # noqa: E402

PORT = 8788
TOKEN = "e2e-token"
BASE = f"http://127.0.0.1:{PORT}/epl"


def main() -> int:
    store = tempfile.mkdtemp(prefix="epl-srv-")
    out = tempfile.mkdtemp(prefix="epl-out-")
    srv = subprocess.Popen([sys.executable, os.path.join(REPO, "server", "epl_log_server.py"),
                            "--dir", store, "--token", TOKEN, "--port", str(PORT),
                            "--prefix", "/epl", "--host", "127.0.0.1"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # 等服务器起
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/epl/_index", timeout=0.5)
                break
            except Exception:
                time.sleep(0.1)
        else:
            print("server did not start")
            return 1

        # 假设备写一条日志并上传
        rec = epl_log.EplRecorder(store, route="dongle|1712345678-0")
        rec.log("boot", car="BYD_TANG_DMI_21")
        rec.log("mads", frm="enabled", to="overriding", alert="steeringOverride", acc=1, brake=0, steer=1)
        rec.log("hb", v=12.5, lat=1, allowed=0, mads="enabled")
        rec.log("blocked", secs=1.4, v=12.5, lat=1, allowed=0)
        sealed = rec.close()

        up = epl_upload.EplUploader(BASE, TOKEN, "dev-e2e")
        ok = up.upload(sealed)
        print("upload:", ok)
        if not ok:
            return 1

        # 用 fetch 工具拉回来
        r = subprocess.run([sys.executable, os.path.join(HERE, "fetch_epl_logs.py"),
                            "--url", BASE, "--token", TOKEN, "--out", out],
                           capture_output=True, text=True)
        print(r.stdout.strip())
        if r.returncode != 0:
            print(r.stderr)
            return 1

        # 校验：落盘文件能解析、摘要里能看到 mads 跃迁与 blocked
        files = []
        for root, _, names in os.walk(out):
            files += [os.path.join(root, n) for n in names if n.endswith(".jsonl")]
        if len(files) != 1:
            print("unexpected files:", files)
            return 1
        lines = [json.loads(x) for x in open(files[0], encoding="utf-8")]
        assert [x["k"] for x in lines] == ["boot", "mads", "hb", "blocked"], lines
        assert "mads:" in r.stdout and "拦了" in r.stdout, r.stdout
        print("E2E OK")
        return 0
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()


if __name__ == "__main__":
    raise SystemExit(main())
