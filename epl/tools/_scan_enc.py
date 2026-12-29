import pathlib

root = pathlib.Path(r"H:\Openpilot\sp-device\openpilot")
targets = [root / "opendbc_repo/opendbc", root / "opendbc_repo/opendbc/car", root / "selfdrive/controls/lib",
           root / "sunnypilot"]

enc = []
plain = []
for base in targets:
    if not base.exists():
        continue
    for p in base.rglob("*.py"):
        if "__pycache__" in p.parts:
            continue
        head = p.read_bytes()[:12]
        (enc if head.startswith(b"# Pyarmor") else plain).append(p)

print(f"encrypted {len(enc)}  plaintext {len(plain)}")
print("--- encrypted (top-level areas) ---")
areas = {}
for p in enc:
    rel = p.relative_to(root)
    key = "/".join(rel.parts[:4])
    areas[key] = areas.get(key, 0) + 1
for k, v in sorted(areas.items()):
    print(f"{v:>4}  {k}")
print("--- device opendbc/car plaintext files ---")
for p in sorted(plain):
    rel = p.relative_to(root)
    if "opendbc_repo/opendbc/car" in str(rel):
        print("   ", rel)