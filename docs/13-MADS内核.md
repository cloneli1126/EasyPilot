# 13 · MADS 内核（L2 第一步）

> 目标：让车道保持能在 ACC 未接管时独立工作（打方向不靠 ACC）。
> 这轮交付的是**可测的决策内核 + 桥接层 + 0.10.3 接线**，默认关闭；
> panda 侧 safety 代际迁移仍待做（见 §6）。

## 1. 结构

```
src/features/mads/
  mads.py            纯状态机，零 openpilot/cereal 依赖
  bridge.py          0.10.3 字段 → 状态机输入 的翻译层（唯一知道 field 名的地方）
  test_mads.py       21 项，状态机本身
  test_bridge.py     13 项，按时间线跑的"小剧本"
```

写法和 `auto_lane_change` 一致：**能脱离 openpilot 验的就不 import openpilot**。

## 2. 状态机

```
disabled ──(engage & !no_entry)──> enabled
enabled  ──(driver_override)──────> overriding ──(放/松)──> enabled
enabled  ──(soft_disable)─────────> softDisabling ──(条件消失)──> enabled（或 overriding）
                                         └──(倒计时 1.0 s 走完)──> disabled
enabled  ──(cancel & long_active)─> paused ──(engage)──> enabled
enabled  ──(cancel & !long_active)─> disabled
```

- `lat_active` 只在 `enabled / softDisabling / overriding` 为真；
- `paused` 仍然算"已接管"（UI 上显示 engaged），但**不再输出转向**；
- 刹车策略三档（`MadsSteeringModeOnBrake`）：`0=保持` / `1=暂停`（默认）/ `2=解除`。
  `暂停` 只在纵向还活着时有意义——纵向已经没了就别留"暂停"的假状态，直接 `disabled`。
- 硬解除（`immediate_disable` / 参数关掉 / 永久转向故障）**立即**生效，且不会自动恢复，
  必须重新按一次。

和 sunnypilot 的差异（刻意的）：

| sunnypilot | EasyPilot |
|---|---|
| 走 `custom.ModularAssistiveDrivingSystem` capnp 枚举 | 自己的 `IntEnum`，不碰 cereal |
| 依赖 `events`/`events_sp` 对象与 `silent*` 事件族 | 输入是显式布尔，事件翻译在桥里 |
| 状态机住在 selfdrived 里 | 状态机独立，接线点放在 controlsd（v1） |

## 3. 桥接层：哪些映射是"反直觉"的

`bridge.py` 顶部有一张表，两处特别标了注释：

1. **`engage` 是 `selfdriveState.active` 的上升沿**，不是电平。
   否则 ACC 一直开着就会在驾驶员手动取消后**偷偷重新接管横向**。
   有测试专门钉这条（`test_cancel_pauses_when_long_active` 的后半段）。
2. **`steering_pressed` 不等价于 override**。openpilot 里驾驶员小扭矩本来就被容忍，
   所以只有在 MADS 已经在输出横向时才把它当 override，避免低速微操被当成抢方向。

刹车策略放在 `MadsBridge` 上（来自 Params），**不放在每拍信号里**——
这条是写代码时踩出来的（测试直接抓到：两档刹车策略最初没生效，因为信号里的默认值把桥的配置盖掉了）。

## 4. 接进 0.10.3（`tools/wire_features.py`）

三件事，幂等：

1. 拷 `mads.py` → `selfdrive/controls/lib/mads.py`，`bridge.py` → `.../mads_bridge.py`
2. `controlsd.py` 三处补丁：import / `__init__` 实例化（含参数缓存）/ `CC.latActive` 改为
   `(selfdriveState.active or mads_lat_active) and <原有守卫>`
3. `params_keys.h` 注册 `Mads`(BOOL) / `MadsSteeringModeOnBrake`(INT)

**默认关闭时完全等价官方**：`Mads` 默认 False → 控制器永远 `lat_active=False` →
`CC.latActive` 退化成原来的表达式。

参数每 100 帧（约 0.5 s）重读一次，不占每拍开销。

> 顺手修的坑：0.10.3 在 Windows 上检出是 **CRLF**，脚本原先按 `\n` 匹配多行锚点会失败。
> 现在 `read()` 统一新行、`write()` 按原文件风格写回（`_uses_crlf`）。

## 5. 证据

```
src/features/mads/test_mads.py      21/21 passed
src/features/mads/test_bridge.py    13/13 passed
```

树内冒烟（直接用拷进树的模块跑一拍）：

```python
>>> b = MadsBridge(); b.update(0.01, BridgeSignals(param_on=True, active=True, long_active=True))
BridgeOutput(lat_active=True, enabled=True, state=<MadsState.enabled: 2>, alert='enabled')
```

`wire_features.py <tree> --check` → 7 项全部 `already wired / up to date`，
`controlsd.py` / `mads.py` / `mads_bridge.py` 全部 `py_compile` 通过。

## 6. 还没做（按顺序）

- [ ] **panda safety 代际迁移**：`byd.h` 现在是 panda 一代写法（`steer_torque_cmd_checks` 隐式声明、
      不用 `controls_allowed`）。MADS 要真上车，必须把这套限幅改写成 0.10.3 的
      `TorqueSteeringLimits` + `controls_allowed` 风格，否则横向在 ACC 关掉后会被固件挡掉。
- [ ] **UI**：selfdriveState 仍然是"ACC 状态"，MADS 接管时没有可见指示。
      计划把 `MadsBridge` 的 `state/alert` 通过一个新的 `madsState` 话题或复用 `selfdriveState` 的 alert 发出去。
- [ ] **LKAS 按钮**：v1 只认 `cancel`，BYD 的 LKAS 专用键（`ButtonEvent.Type.lkas`）还没接进 engage/disengage。
- [ ] **参数 UI**：`Mads` / `MadsSteeringModeOnBrake` 目前只能 `param set`，没有设置页。
- [ ] 台架：ACC 关、MADS 接管时，`steerTorque` 峰值与 `STEER_MAX=300` 的关系。