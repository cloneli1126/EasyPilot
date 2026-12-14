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

## v0.2.0：发现 / 密钥 / 触摸回传

### 自动发现

扫本机 `/24` 网段所有地址的 **22 端口**，并且读 SSH banner —— 只有真的回了
`SSH-2.0-OpenSSH...` 才算候选。为什么不用 mDNS/UDP 广播：op 设备上没有我们要的
应答服务，广播发出去没人回；而 22 端口一定开着。

48 线程并发、单地址 350ms 超时，整轮 2~4 秒。结果按"像 Linux 的"排在前面。

### 密钥登录

密钥文件用系统文件选择器（SAF）挑，复制到 App 私有目录，**私钥内容不进
SharedPreferences**。支持三种输入：

| 格式 | 处理 |
| --- | --- |
| PEM / OpenSSH（`-----BEGIN ...`） | 原样交给 JSch |
| PPK v2 + ssh-rsa | 自己解析 → 转 PKCS#1 PEM |
| PPK v3 / ed25519 PPK | 不支持，提示用 PuTTYgen 导出 OpenSSH 格式 |

PPK 转换做了什么：解析 `Public-Lines` / `Private-Lines`，blob 是 SSH wire 格式
（mpint 序列），取出 `d p q iqmp` 和 `e n`，算出 `dmp1/dmq1`，再手写 DER 编码拼成
PKCS#1 `RSAPrivateKey`，base64 包成 PEM。带口令的 PPK 走 `SHA1(4 个零字节 + 口令)`
派生 AES-256-CBC key、全零 IV、PKCS#7 去填充。

密钥优先级高于密码：选了密钥就先把 `publickey` 放认证列表第一位。

### 触摸回传（分体版刚需）

屏幕不接设备时，车机屏是唯一交互面，触摸必须打回去。链路：

```
车机触摸 → 32 字节包 → TCP 27184 → ep_touch.py → uinput 虚拟触摸屏 → Qt/openpilot UI
```

报文 32 字节大端：`type(2) | action(0/1/2) | ts(u64) | x(u32) | y(u32) | w(u16) | h(u16) | 12B 保留`。

两个关键设计：

1. **坐标换算全在设备端做**。客户端只发自己的本地 x/y 和 view 尺寸，设备侧按
   1080×1920 竖装、`rotate=270` 换成面板坐标（`panel_x = 1079 - client_y`，
   `panel_y = client_x`）。换车机分辨率不用改协议。
2. **走 uinput 而不是 scrcpy 的 control 通道**。scrcpy 的注入要求 `control=true`，
   会同时接管键盘和指针；uinput 只加一块触摸屏，物理屏照样能用，且 openpilot 的
   Qt 直接就认。

### 视频链路

```
scrcpy-server(Android 层抓屏) → \0scrcpy 抽象 socket → ep_proxy.py → TCP 27183 → MediaCodec
```

12 字节帧头（`u64 pts_and_flags` + `u32 size`，bit63=config、bit62=关键帧），
proxy 只做鉴权、转发、按帧龄丢包（>300ms 丢，等关键帧最多 200ms）。

客户端**不用 pts 做渲染时间**：那是播放器思路，为了平滑必然排队等待、画面永远慢
半拍。投屏要"现在这一帧"，所以喂给解码器的时间戳直接取当前时刻，解完立即上屏。

### 设备端部署

```sh
# 1. 拷过去（Windows 侧）
scp device/* root@<设备IP>:/data/local/tmp/easypilot-link/

# 2. 放 server 二进制（scrcpy v3.x release 里的 scrcpy-server，改名即可）
scp scrcpy-server root@<设备IP>:/data/local/tmp/easypilot-link/

# 3. 设备上跑
ssh root@<设备IP> "sh /data/local/tmp/easypilot-link/ep_install.sh --patch-boot"
```

`--patch-boot` 会往 openpilot 启动脚本里注入
`QT_QPA_EVDEV_TOUCHSCREEN_PARAMETERS=<event>:rotate=270`，并留 `.easypilot-backup`。
改完必须重启 openpilot 才生效。

### 还需要现场确认的一件事

**comma 3 上 scrcpy 能不能抓到 openpilot 的画面**。openpilot 在 comma 3 是 Qt +
EGLFS 直接走 DRM，不经过 Android 的 SurfaceFlinger；而 scrcpy 抓的是后者。
两条路：

- 能抓到 → 现在的链路直接可用（`scrcpy-server` 的 `max_size=960` 足够）。
- 抓不到（大概率黑屏）→ 改用 EasyPilot 自己的路径：在 openpilot 的 UI 进程里
  `grabWindow` 出帧，再走 V4L2 M2M 硬编（`v4l_encoder`），传输协议照旧。

判断方法：设备上跑完 `ep_install.sh` 后，车机 App 连上看到的是黑屏还是画面。
如果黑屏但 `ep_proxy.py` 日志里有正常 fps，就是"抓到了但抓的是空的"，属于第二种。

## 下一步

1. 设备端实测：确认抓屏路径（见上一节）。
2. 客户端接入自动部署：连上 SSH 后自动上传脚本 + 起服务，用户零操作。
3. 码率自适应：把客户端的帧龄/丢失反馈回设备端，动态调 fps 与码率。

## 设计约束

- 颜色/圆角/字号一律来自 `design/tokens/design_tokens.json`，`res/values/colors.xml` 是它的镜像，不许在布局里写死色值。
- 深色底 `#0B0D10`，玻璃卡片 `rgba(18,20,24,.55~.72)` + `1dp rgba(255,255,255,.12)` 描边，圆角 12/24/pill。
- 强调色：信息 `#4DA3FF`、成功 `#3DDC97`、警告 `#FFB020`、危险 `#FF5A5F`。
