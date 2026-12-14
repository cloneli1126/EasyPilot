#!/usr/bin/env python3
"""EasyPilot Link —— 独立投屏 App 的构建脚本（不依赖 Gradle）。

为什么手写：这台机器只装了 JDK + Android SDK 命令行工具，没有 Gradle/AndroidX
依赖链。整个 app 是单模块、只依赖一个 jsch jar，用 aapt2 + javac + d8 +
apksigner 四步就能出包，比维护 Gradle 工程更快也更可控。

用法：

    python tools/build_apk.py                 # 完整构建 -> dist/EasyPilotLink-debug.apk
    python tools/build_apk.py --clean         # 先清 build/
    python tools/build_apk.py --deps-only     # 只下载依赖 jar

环境变量：

    ANDROID_HOME   默认 H:\\Android\\sdk
"""
from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
APP = REPO / "apps" / "screenlink"
BUILD = APP / "build"
DIST = REPO / "dist"
LIBS = APP / "libs"

SDK = Path(os.environ.get("ANDROID_HOME", r"H:\Android\sdk").strip().strip('"'))
BUILD_TOOLS = Path(os.environ.get("ANDROID_BUILD_TOOLS", SDK / "build-tools" / "35.0.0"))
PLATFORM = SDK / "platforms" / "android-34" / "android.jar"

APP_NAME = "EasyPilotLink"
PKG = "com.easypilot.link"

# Android 兼容的 JSch（上游 jcraft 已停更，mwiede 这个分支修了 TLS/密钥格式并与 AGNOS 的 OpenSSH 兼容）
DEPS = {
  "jsch-0.2.17.jar": "https://repo1.maven.org/maven2/com/github/mwiede/jsch/0.2.17/jsch-0.2.17.jar",
}

KEYSTORE = APP / "debug.keystore"
KS_PASS = "android"


def _jdk_bin() -> Path:
  """keytool/javac 常常不在 PATH（javapath 只放 java.exe），从 java.home 推导。"""
  try:
    p = subprocess.run(["java", "-XshowSettings:properties", "-version"],
                       text=True, capture_output=True)
    for line in (p.stderr or "").splitlines():
      if "java.home =" in line:
        cand = Path(line.split("=", 1)[1].strip()) / "bin"
        if (cand / "keytool.exe").exists() or (cand / "keytool").exists():
          return cand
  except Exception:
    pass
  return Path("")


JAVA_BIN = _jdk_bin()


def _jtool(name: str) -> str:
  """返回 JDK 工具的绝对路径；找不到就退回裸名，让 subprocess 自己报错。"""
  suffix = ".exe" if os.name == "nt" else ""
  cand = JAVA_BIN / f"{name}{suffix}"
  return str(cand) if JAVA_BIN and cand.exists() else name


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
  # aapt2 在中文 Windows 上按 GBK 输出，统一按 utf-8 + replace 解，避免解码炸掉真正的错误信息
  p = subprocess.run(cmd, text=True, capture_output=True, encoding="utf-8", errors="replace", **kw)
  if p.returncode != 0:
    print("FAILED:", " ".join(str(c) for c in cmd))
    print(p.stdout[-3000:])
    print(p.stderr[-3000:])
    raise SystemExit(1)
  return p


def check_env() -> None:
  missing = [str(p) for p in (BUILD_TOOLS, PLATFORM) if not Path(p).exists()]
  if missing:
    print("缺少 SDK 组件：")
    for m in missing:
      print("  ", m)
    print("装法：sdkmanager --sdk_root=%s \"platforms;android-34\" \"build-tools;34.0.0\"" % SDK)
    raise SystemExit(1)


def fetch_deps() -> None:
  LIBS.mkdir(parents=True, exist_ok=True)
  for name, url in DEPS.items():
    dst = LIBS / name
    if dst.exists() and dst.stat().st_size > 0:
      print(f"  dep ok   {name}")
      continue
    print(f"  download {name}")
    urllib.request.urlretrieve(url, dst)
    print(f"  dep ok   {name} ({dst.stat().st_size} B)")


def ensure_keystore() -> None:
  if KEYSTORE.exists():
    return
  print("  生成调试签名 keystore")
  run([_jtool("keytool"), "-genkeypair", "-v", "-keystore", str(KEYSTORE),
       "-alias", "easypilot", "-keyalg", "RSA", "-keysize", "2048",
       "-validity", "10000", "-storepass", KS_PASS, "-keypass", KS_PASS,
       "-dname", "CN=EasyPilot Link, OU=EasyPilot, O=EasyPilot, L=NA, S=NA, C=CN"])


def build() -> Path:
  if BUILD.exists():
    shutil.rmtree(BUILD)
  (BUILD / "gen").mkdir(parents=True)
  (BUILD / "classes").mkdir()
  (BUILD / "dex").mkdir()
  DIST.mkdir(exist_ok=True)

  manifest = APP / "AndroidManifest.xml"
  res = APP / "res"

  print("[1/6] aapt2 compile")
  compiled = BUILD / "res.zip"
  run([str(BUILD_TOOLS / "aapt2.exe"), "compile", "--dir", str(res), "-o", str(compiled)])

  print("[2/6] aapt2 link")
  unaligned = BUILD / "unaligned.apk"
  run([str(BUILD_TOOLS / "aapt2.exe"), "link", "-o", str(unaligned),
       "-I", str(PLATFORM), "--manifest", str(manifest),
       "--java", str(BUILD / "gen"),
       "--min-sdk-version", "22", "--target-sdk-version", "34",
       "--auto-add-overlay", str(compiled)])

  print("[3/6] javac")
  sources = sorted(glob.glob(str(APP / "java" / "**" / "*.java"), recursive=True))
  sources += sorted(glob.glob(str(BUILD / "gen" / "**" / "*.java"), recursive=True))
  cp = os.pathsep.join([str(PLATFORM)] + sorted(glob.glob(str(LIBS / "*.jar"))))
  run([_jtool("javac"), "-source", "11", "-target", "11", "-encoding", "UTF-8",
       "-J-Duser.language=en", "-J-Duser.country=US",
       "-nowarn", "-classpath", cp, "-d", str(BUILD / "classes")] + sources)

  print("[4/6] d8")
  classes = sorted(glob.glob(str(BUILD / "classes" / "**" / "*.class"), recursive=True))
  jars = sorted(glob.glob(str(LIBS / "*.jar")))
  # 关键：jar 必须作为 d8 的输入（program class），而不是塞进 apk 的 libs/ 目录 ——
  # Android 不会自动加载 apk 里的裸 jar，只会加载 classes*.dex。
  run([str(BUILD_TOOLS / "d8.bat"),
       "--min-api", "22", "--lib", str(PLATFORM),
       "--output", str(BUILD / "dex")] + classes + jars)

  print("[5/6] 打包")
  with zipfile.ZipFile(unaligned, "a", zipfile.ZIP_DEFLATED) as z:
    z.write(BUILD / "dex" / "classes.dex", "classes.dex")

  print("[6/6] zipalign + 签名")
  aligned = BUILD / "aligned.apk"
  run([str(BUILD_TOOLS / "zipalign.exe"), "-f", "4", str(unaligned), str(aligned)])
  out = DIST / f"{APP_NAME}-debug.apk"
  run([str(BUILD_TOOLS / "apksigner.bat"), "sign",
       "--ks", str(KEYSTORE), "--ks-pass", f"pass:{KS_PASS}",
       "--key-pass", f"pass:{KS_PASS}", "--ks-key-alias", "easypilot",
       "--out", str(out), str(aligned)])
  verify = run([str(BUILD_TOOLS / "apksigner.bat"), "verify", "--print-certs", str(out)])
  print("  " + "\n  ".join(l for l in verify.stdout.splitlines() if "Signer #1" in l or "SHA-256" in l)[:400])
  return out


def main() -> int:
  ap = argparse.ArgumentParser(description="构建 EasyPilot Link 独立投屏 App")
  ap.add_argument("--clean", action="store_true", help="构建前清空 build 目录")
  ap.add_argument("--deps-only", action="store_true", help="只下载依赖，不编译")
  args = ap.parse_args()

  check_env()
  print("依赖：")
  fetch_deps()
  if args.deps_only:
    return 0
  ensure_keystore()
  out = build()
  size = out.stat().st_size
  print(f"\n完成：{out}  ({size/1024:.0f} KB)")
  print("安装：adb install -r %s" % out)
  return 0


if __name__ == "__main__":
  sys.exit(main())
