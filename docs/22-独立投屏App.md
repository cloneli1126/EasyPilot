# 22 · 独立投屏 App（EasyPilot Link）

> 结论先行：**不再改车机上那个混淆过的 `spsrc` 包，做一个完全属于 EasyPilot 的独立 APK。**
> 包名 `com.easypilot.link`，设计语言直接吃 `design/tokens/design_tokens.json`，一行 Gradle 都不用。

## 为什么独立做

| 方案 | 问题 |
| --- | --- |
| 改 `spsrc`（apktool 反编译的 `com/spmap/carapp`） | 6 个类全是混淆名，`VideoView/MediaPlayer` 是它的骨架，而 `MediaPlayer` 自带 1–3 秒缓冲 —— 卡顿是架构问题，改 smali 治不好 |
| 用现成远控（Sunshine/RustDesk/scrcpy/wayvnc） | 在 comma 3（SDM845 + AGNOS）上都跑不起来，详见 `docs/03` |
| **自建 App + 自建设备端推流** | 完全可控：解码器、丢帧策略、UI 都是自己的 |

## 当前形态（v0.1.0，已出包）

- 连接页：填 `地址 / 端口 / 用户 / 密码`，SSH 连上后读回型号、架构、运行时长、温度、UI 进程数。
- 画面页：全屏 `SurfaceView` + 自动隐藏 HUD，解码管线留好接口，等设备端推流接上。
- SSH 通道用 `com.github.mwiede:jsch`（Android 兼容分支，能连 AGNOS 的 OpenSSH）。

产物：`dist/EasyPilotLink-debug.apk`（约 250 KB，debug 自签名）。

## 构建

本机没有 Gradle，`tools/build_apk.py` 用 aapt2 → javac → d8 → zipalign → apksigner 五步出包：

```cmd
python tools\build_apk.py            :: 完整构建
python tools\build_apk.py --deps-only :: 只拉 jsch
adb install -r dist\EasyPilotLink-debug.apk
```

环境要求（一次性）：

- JDK 17+（脚本从 `java.home` 自动找 `keytool`/`javac`，不依赖 PATH）
- Android SDK：`platforms;android-34` + **`build-tools;35.0.0`**
  —— 34 里的 d8（R8 8.2）在 JDK 21 上会抛 `NullPointerException: String.length()`，换 35 就好。

踩过的坑（都已修进脚本）：

1. `aapt2` 在中文 Windows 上按 GBK 输出，`subprocess` 用 utf-8 解码会把真正的错误吃掉 —— 统一 `errors="replace"`。
2. `<style name="Button.Primary">` 会让 aapt 去找不存在的隐式父样式 `style/Button` —— 必须显式写 `parent`。
3. 依赖 jar **必须作为 d8 输入**编进 `classes.dex`；塞进 apk 的 `libs/` 目录 Android 根本不会加载。

## 下一步

1. **设备端推流**：op 设备上抓屏 + 硬编 H.264（`v4l_encoder` / MediaCodec 都没有，AGNOS 上要走 `libyuv` + 软件编或 `/dev/dri`），先定 1080p30 目标。
2. **客户端解码**：`MediaCodec` + `SurfaceView`，异步模式，丢帧优先于排队。
3. 输入回传（触摸 → 设备端注入），可选。
4. 设计体系补齐：Inter 字体、模糊背景、状态卡。

## 设计约束

- 颜色/圆角/字号一律来自 `design/tokens/design_tokens.json`，`res/values/colors.xml` 是它的镜像，不许在布局里写死色值。
- 深色底 `#0B0D10`，玻璃卡片 `rgba(18,20,24,.55~.72)` + `1dp rgba(255,255,255,.12)` 描边，圆角 12/24/pill。
- 强调色：信息 `#4DA3FF`、成功 `#3DDC97`、警告 `#FFB020`、危险 `#FF5A5F`。
