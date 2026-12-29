# EasyPilot 已实现功能效果图（HTML 预览）

> **这是当前已实现功能的唯一 HTML 效果图入口。**
> 后续每新增一个已实现功能（设置项、HUD 显示、弹层、子页等），都直接补到 `index.html` 里，
> 不再另起新的效果图文件；同时补相应截图和自检。

不是产品代码，不参与 openpilot 构建，也不发任何网络请求。

## 打开

双击 `index.html` 即可（纯本地文件，`tokens.css` 与 `../logo/mark-128.png` 均在仓内）。

| 操作 | 说明 |
| --- | --- |
| 顶部 `行车` / `设置` 或 `1` / `2` | 切换两个主页面 |
| 行车页顶部情景按钮 | 默认 / 变道 / 盲区 / 静止 / 调参 / 校准 / 超速 |
| 设置页左侧栏 | 真实 10 个面板：设备 / 网络 / 开关 / 辅助 / 模型 / 视觉 / 软件 / 车辆设定 / Firehose / 开发 |
| `#settings` | 直接进设置页（默认落在「辅助」） |
| `#settings-<panel>` | 直接进某面板，如 `#settings-developer`、`#settings-vehicle` |
| `#onroad-<scenario>` | 直接进某行车情景，如 `#onroad-tuning` |
| `?selftest=1` | 跑交互自检，结果写进 `document.title` 与 `#selftest` |
| `python design/preview/shoot.py` | 跑自检 + 用无头 Edge 重新生成 `shots/` 全部截图 |

## 当前效果图覆盖范围（2026-12-28）

**行车 HUD**：ACC / LKAS / 导航 / 时钟、MADS 横向独立角标、变道等待/变道中/已变道·松杆解锁、
盲区有车、左右盲点警示竖条、前车数据胶囊、静止计时、前车起步提醒、校准进度胶囊、
开发人员 UI、转向灯箭头、限速圆标（偏移 +5 / 超速红底呼吸）、调参曲线双曲线、导航卡。

**设置 10 面板**：
- 设备：车型 / 存储 / 电源 / 强制下线·上线（Always Offroad，含确认模态）/ 扭矩横向 / 盲区总线状态（示意）
- 网络：Wi-Fi、数据采集器地址（示意）
- 开关：实验模式、纵向控制、踩油门取消、驾驶风格等官方开关（示意）
- 辅助（32 项）：MADS 5 项、ALC 5 项、车道与 ACC 4 项、起步/停车/弯道/DEC 5 项、
  扭矩横向 2 项（含自定义参数子页入口）、日志与采集器 7 项（含示意二维码）、原地标定 4 项
- 模型：当前/状态/刷新/清理缓存/切回内置/筛选 + 模型卡片（含下载进度）
- 视觉（14 项）：行车显示 6、氛围与提醒 3、限速与巡航 3、开发者与提示 2
- 软件：版本 / 分支 / 检查更新 / 重启（示意）
- 车辆设定：强制扭矩修正、强制使用低扭参数、打开雷达测距、角度控制器偏移
- Firehose：Panda 固件 / CAN 总线状态（示意）
- 开发：ADB / SSH / joystick / 纵向机动 / Alpha / 外部存储 / UI Debug / 显示高级控制，
  高级 4 行（调参曲线、转向极限测试开关/轮数/报告）受开关控制，错误日志只读

**弹层/模态**：
- 辅助 → 自定义参数（C3-R10，6 行，含 Self-Tune / 实时调参联动与系数步进）
- 开发 → 错误日志（只读文件列表 + 12 行摘要预览）
- 开发 → 外部存储（点击按钮循环演示：已挂载 → 未检测到 → 需格式化 → 格式化二次确认）
- 设备 → 强制下线 / 上线（确认框 → 已强制下线 → 确认框 → 强制上线）

## 后续怎么补新功能

1. **设置项**：加到对应 `panel-*` 的对应分组，沿用 `.row / .switch / .seg / .stepper / .btn` 控件；
   需要子页或只读查看就加 `.overlay` 模态，沿用 `openOverlay()/closeOverlay()`。
2. **HUD 显示**：在 `#sc-onroad` 加元素与对应 `[data-scenario="..."]` 样式；
   有新情景就在 `#scenarios` 和 `SCEN_SPEED` / `setScenario()` 里加一项。
3. **自检**：在 `if (location.search.includes('selftest'))` 里补一条断言，
   保证新控件能点、弹层能开关、状态能回写。
4. **截图与文档**：把新截图加进 `shoot.py`，跑一次 `python design/preview/shoot.py`；
   更新本 README 的覆盖范围与 `docs/28` / `PROGRESS.md`。
5. 所有示范数值（时间、电量、IP、模型名、日志号等）都只是示意，不要写成实测值；
   真实实现若有变化，以源码和实车结果为准回改。

## 颜色/圆角/字号从哪来

唯一真源是 `../tokens/design_tokens.json`：

```
design/tokens/design_tokens.json
        │  python tools/gen_preview.py
        ▼
design/preview/tokens.css   ← 自动生成，不要手改
```

改了 token 就重新跑一次 `python tools/gen_preview.py`，页面刷新即生效。
页面里除预览外壳（设备边框、工具栏）与少量情景提示发光外，不硬编码颜色。

## 当前截图（`shots/`）

- 行车：`onroad-default.png`、`onroad-lanechange.png`、`onroad-blindspot.png`、
  `onroad-standstill.png`、`onroad-tuning.png`、`onroad-calib.png`、`onroad-overspeed.png`
- 设置：`settings-assist.png`（顶部）、`settings-assist-part1..4.png`（起步/DEC/扭矩/日志/标定）、
  `settings-visuals.png`、`settings-visuals-part2.png`（限速与巡航）、
  `settings-vehicle.png`、`settings-models.png`、
  `settings-developer.png`、`settings-developer-part2.png`（外部存储/高级控制/错误日志）、
  `settings-device.png`、`settings-toggles.png`、`settings-force-offline-confirm.png`、
  `settings-force-offline-active.png`
- 弹层：`settings-torque-modal.png`、`settings-crash-modal.png`、`settings-storage-format.png`

`shots/legacy/` 是 2026-12-24 旧版（配对码/玻璃透明度那版）截图，仅保留对照，不再维护。

## 视觉基线（落 Qt 时保持一致）

- **玻璃**：`backdrop-filter: blur() saturate()`，卡片 20px、侧栏 24px、弹层 22px；
  文字与数字不参与模糊。弹层用 `glass.sheet`（0.96），遮挡背后内容的表面不跟背景一起透。
- **行车页**：车速环 176px，渐变描边 + 环底径向柔化；左侧导航卡承担「导航/限速/ETA」；
  HUD 叠加层按 `data-scenario` 切换，避免所有状态同时堆在屏幕上。
- **车道**：canvas 透视投影（焦距 560、相机高 1.35m、地平线 40% 高度），
  近端虚线随车速流动，前车带尾灯辉光。Qt 侧可用 QPainter 1:1 复刻。
- **设置页**：左侧 214px 玻璃导航（实际 10 面板顺序）+ 右侧卡片流；
  开关 / 分段 / 步进器 / 模态四种控件；辅助 31 项太长，按语义分组并滚动。
- **可控性提示**：未标定 / 需实车确认的项在文案里直接写明默认关闭或风险。

## 明确的示意数据

- 车速为模拟值（按情景趋向目标值，带轻微正弦浮动），非真实车辆数据。
- 模型名、模型大小、下载进度、采集器地址、日志文件名与内容均为示意。
- 顶部 FPS 是页面自身 rAF 计数，只反映预览页渲染性能。
- 外部存储默认展示「已挂载」用于演示入口；点击「卸载」后按
  已挂载 → 未检测到 → 需格式化 → 确认格式化循环演示。
