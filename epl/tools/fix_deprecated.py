"""把 byd/interface.py 里 1.0 已移入 CarParams.deprecated group 的字段改成 group 访问。

用法：
  python tools/fix_deprecated.py [--check]

- 默认直接改写 H:\\Openpilot\\official\\openpilot-1.0\\opendbc_repo\\opendbc\\car\\byd\\interface.py
- --check 只报告将要改动的行数，不写盘
"""
import re
import sys

TARGET = r"H:\Openpilot\official\openpilot-1.0\opendbc_repo\opendbc\car\byd\interface.py"
FIELDS = ["enableBsm", "startingState", "startAccel", "stopAccel", "vEgoStarting", "vEgoStopping"]


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    with open(TARGET, encoding="utf-8") as f:
        src = f.read()

    total = 0
    out = src
    for field in FIELDS:
        # 只替换 ret.<field>，已经是 ret.deprecated.<field> 的不会再匹配（前面有 deprecated.）
        pattern = re.compile(r"ret\." + field + r"\b")
        out = pattern.sub("ret.deprecated." + field, out)
        total += len(pattern.findall(src))

    print(f"fields={len(FIELDS)} candidates={total} check_only={check_only}")
    if check_only:
        return 0

    with open(TARGET, "w", encoding="utf-8") as f:
        f.write(out)
    print("written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
