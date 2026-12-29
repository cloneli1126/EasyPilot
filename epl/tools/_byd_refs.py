import pathlib
import re

root = pathlib.Path(r"H:\Openpilot\sp-device\openpilot")
byd_dir = root / "opendbc_repo/opendbc/car/byd"
pat = re.compile(r"opendbc\.car\.byd|from \.\.byd|car\.byd")

hits = {}
for p in root.rglob("*"):
    try:
        if p.is_dir() or p.suffix not in {".py", ".cc", ".h", ".json", ".toml", ".md", ".cpp"}:
            continue
    except (OSError, ValueError):
        continue
    if "__pycache__" in p.parts or byd_dir in p.parents:
        continue
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        continue
    for i, line in enumerate(text.splitlines(), 1):
        if pat.search(line):
            hits.setdefault(str(p.relative_to(root)), []).append((i, line.strip()[:160]))

for path, lines in sorted(hits.items()):
    print(f"--- {path}")
    for i, line in lines[:6]:
        print(f"  {i}: {line}")
print(f"total files {len(hits)}")