import hashlib
import pathlib

A = pathlib.Path(r"H:\Openpilot\example\opendbc-base\opendbc")
B = pathlib.Path(r"H:\Openpilot\sp-device\openpilot\opendbc_repo\opendbc")


def sig(p):
    if not p.exists():
        return "MISSING"
    return hashlib.sha256(p.read_bytes()).hexdigest()[:12] + f" {p.stat().st_size:>6}"


rels = [
    "car/__init__.py", "car/interfaces.py", "car/structs.py", "car/values.py",
    "car/docs_definitions.py", "car/fw_query_definitions.py", "car/car_helpers.py",
    "car/ecu/fw_versions.py", "car/platform_config.py",
]
for rel in rels:
    print(f"{rel:34} {sig(A/rel):>20} | {sig(B/rel):>20}")

# what symbols does each car/__init__.py export?
for name, root in (("opendbc-base", A), ("device", B)):
    p = root / "car/__init__.py"
    if p.exists():
        text = p.read_text(encoding="utf-8", errors="replace")
        print(name, "->", [k for k in ("PlatformConfig", "Platforms", "DbcDict", "create_dbc_map", "KW_ONLY", "Freezable") if k in text])