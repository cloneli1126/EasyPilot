#!/usr/bin/env python3
"""把 EasyPilot 的 location 片段插进已有 nginx 站点（幂等）。

⚠ 会改动线上 nginx 配置。执行前请确认 --site 指向正确的站点文件。

做的事：
  1. 备份站点文件为 <site>.bak-YYYYmmdd-HHMMSS
  2. 如果站点里已有 `location /epl/`，直接退出 0（不重复插）
  3. 在第一个 `location / {` 之前插入片段文件内容（前缀 location 优先于 SPA catch-all）
  4. 打印改动摘要，**不**执行 nginx -t / reload —— 那一步留给人确认

用法：
  python3 apply_nginx.py --site /etc/nginx/sites-available/agentteams \
                         --snippet /tmp/epl-nginx.conf [--dry-run]

退出码：0 成功（含已是目标状态的幂等情形）；2 参数/结构不符。
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import sys
import time

MARKER = "location / {"
FLAG = "location /epl/"


def main() -> int:
    ap = argparse.ArgumentParser(description="把 location 片段插进 nginx 站点（幂等，不动 reload）")
    ap.add_argument("--site", required=True, help="站点配置文件，例 /etc/nginx/sites-available/agentteams")
    ap.add_argument("--snippet", required=True, help="要插入的 location 块文件（自带缩进）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要插入的内容，不写文件")
    args = ap.parse_args()

    site = pathlib.Path(args.site)
    snip_path = pathlib.Path(args.snippet)
    if not site.is_file():
        print(f"!! 找不到站点文件：{site}", file=sys.stderr)
        return 2
    if not snip_path.is_file():
        print(f"!! 找不到片段文件：{snip_path}", file=sys.stderr)
        return 2

    text = site.read_text(encoding="utf-8")
    if FLAG in text:
        print(f"== 已经包含 {FLAG}，无需改动（幂等）")
        return 0

    snippet = snip_path.read_text(encoding="utf-8").strip("\n")
    idx = text.find(MARKER)
    if idx < 0:
        print(f"!! 站点里找不到 `{MARKER}`，拒绝盲插", file=sys.stderr)
        return 2

    # 往前退到行首，保持缩进层级一致
    line_start = text.rfind("\n", 0, idx) + 1
    new_text = text[:line_start] + snippet + "\n\n" + text[line_start:]

    print("== 将插入到第 %d 行之前：" % (text[:line_start].count("\n") + 1))
    print(snippet)
    if args.dry_run:
        print("== dry-run，未写文件")
        return 0

    backup = site.with_suffix(site.suffix + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(site, backup)
    site.write_text(new_text, encoding="utf-8")
    print(f"== 已写入 {site}")
    print(f"== 备份：{backup}")
    print("== 下一步手动确认： nginx -t && systemctl reload nginx")
    return 0


if __name__ == "__main__":
    sys.exit(main())
