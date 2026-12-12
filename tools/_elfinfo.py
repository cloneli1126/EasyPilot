import pathlib, re, struct

p = pathlib.Path(r"H:\Openpilot\example\sp\openpilot\pyarmor_runtime_015627\pyarmor_runtime.so")
d = p.read_bytes()
mach = struct.unpack_from("<H", d, 18)[0]
print("e_machine", hex(mach), {0x3E: "x86_64", 0xB7: "aarch64"}.get(mach, "?"))
print("class/endian", d[4], d[5])
for pat in (rb"cpython-3\d+", rb"Python 3\.\d+", rb"GLIBC_2\.\d+"):
  print(pat, sorted(set(m.group(0) for m in re.finditer(pat, d)))[:8])
print((pathlib.Path(p.parent) / "__init__.py").read_text(encoding="utf-8", errors="replace"))