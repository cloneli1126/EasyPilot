# apps/ — 手机端 / 车机端管理软件

状态：**需求记录阶段**，代码待 S6。

---

## 参考物

| 来源 | 是什么 | 怎么用 |
|---|---|---|
| `H:\BYDCar\men_op\ssh\ssh_op.apk` | 现用 SSH 客户端 | 功能参考：终端、密钥管理；最终收进"开发者模式" |
| `H:\BYDCar\men_op\sp-car\sp-car-app-v1.23-*.apk` + `spsrc` | 现用配套 App（含源码目录） | 交互参考 + 看它现在怎么做投屏 |
| `https://openpilot.yuluoqc.xyz/` | 公开的 op 管理站点 | 信息架构参考（设备列表 / 状态 / 设置） |

> 这三个都还没细看。S6 开始前先做一次"功能拆解"，产出 `docs/06-竞品拆解.md`。

---

## 目标模块

```
① 设置      参数读写（走 remoted API，不投屏）
② 状态      车速/档位/ACC/LKAS/温度/告警
③ 投屏      按需：数据视图（three.js）或相机视频（WebRTC）
④ 导航      高德广播 → navState 转发
⑤ 开发者    SSH / 日志 / 参数 JSON 编辑（默认隐藏）
```

---

## 技术栈（待定）

| 选项 | 优点 | 缺点 |
|---|---|---|
| Flutter | 一套代码双端，UI 表现力强 | 包体大，WebRTC/后台受限 |
| 原生 Android + WebView(three.js) | WebRTC 生态最好，车机端就是 Android | 双端要写两遍 |
| React Native | 生态成熟 | 3D 与视频链路要桥接 |
| Web 套壳（PWA） | 迭代最快，three.js 原生支持 | 后台/权限弱，iOS 体验差 |

**建议**：主界面用 Flutter 或原生，**3D 视图单独用 WebView + three.js**，两者用同一套 API。
这样"好看的 3D"和"稳定的原生"各拿各的，不用二选一。

---

## 与设备端的分工

设备端只提供 `remoted`（见 `docs/03`）：
- HTTP/WS 的 params 与 state
- WebRTC 的相机视频
- 导航的 `navd` 接收端

**客户端永远不直接访问 msgq / params 文件 / shell**，避免版本耦合。

---

## 待决

1. 双端还是只做 Android（车机是 Android，手机大概率也是）
2. 是否需要 iOS
3. 配对方式：二维码 / 车机屏显示 6 位码 / 局域网自动发现