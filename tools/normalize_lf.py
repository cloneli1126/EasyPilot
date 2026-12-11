"""把工作副本里的 CRLF 统一成 LF（Windows 上从别的仓库拷文件后跑一次）。

用法：python tools/normalize_lf.py
"""
import pathlib

n = 0
for p in pathlib.Path(".").rglob("*"):
  if ".git" in p.parts or not p.is_file():
    continue
  b = p.read_bytes()
  if b.count(b"\r\n"):
    p.write_bytes(b.replace(b"\r\n", b"\n"))
    n += 1
print("normalized", n)