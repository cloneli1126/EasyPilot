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

三件事，幂等（脚本会先 `_normalize_mads()` 把旧接线拆掉再重装，所以老树也能升级）：

1. 拷 `mads.py` → `selfdrive/controls/lib/mads.py`，`bridge.py` → `.../mads_bridge.py`
2. `controlsd.py` 三处补丁：import / `__init__` 实例化（含参数缓存）/ `CC.latActive`
3. `params_keys.h` 注册 `Mads`(BOOL) / `MadsSteeringModeOnBrake`(INT)

`CC.latActive` 现在的样子：

```python
mads_lat_active = self._mads_update(CS)
CC.latActive = (self.sm['selfdriveState'].active if mads_lat_active is None
                else mads_lat_active) and <原有守卫>
```

**不是 `active or mads_lat_active`。** 那个写法在 `active`（ACC 在跑）时把 `latActive`
钉死为 True，MADS 任何退出策略都无效——实车表现为"按 ACC 之后永远横向、踩刹车也不掉、
只能手动退 ACC"。现在 `Mads` 关时 `_mads_update()` 返回 `None`（无意见），表达式退化成官方；
开时由 MADS 说了算。

三个语义细节，都踩过：

- `long_active` 取 `self.sm['selfdriveState'].active`。0.10.3 里常用
  `CP.openpilotLongitudinalControl`，但唐 DM-i 的纵向是原车 ACC——那个条件恒为 False，
  会把每一次"暂停"静默变成"硬退出"。
- `MadsBridge(require_long=True)` 是**默认值**，`controlsd` 每拍按 `MadsLatOnly` 参数改写它。
  之所以默认仍为 True：safety 固件一旦还绑 AccState，ACC 关掉后 openpilot 会发、panda 会拦，
  UI 说在控车而车不动。把 `MadsLatOnly` 打开（并重新上电，见下）后 `byd.h` 已放行，
  `require_long` 才会跟着变 False。两条路径同源同一个参数，不会各说各话。
- 刹车策略默认 `REMAIN_ACTIVE`(0)：踩刹车横向保持（与官方 ACC 一致）。想要"刹车让出"
  就把 `MadsSteeringModeOnBrake` 设 1/2，不需要改代码。

参数每 100 帧（约 0.5 s）重读一次，不占每拍开销。

> 顺手修的坑：0.10.3 在 Windows 上检出是 **CRLF**，脚本原先按 `\n` 匹配多行锚点会失败。
> 现在 `read()` 统一新行、`write()` 按原文件风格写回（`_uses_crlf`）。


## 5. 证据

```
src/features/mads/test_mads.py      21/21 passed
src/features/mads/test_bridge.py    15/15 passed
src/byd-port/tests/test_byd_safety.py  18/18 passed（含 5 条 MADS 用例）
```

`test_bridge.py` 里有两条专门盯着这次修正：

- `test_lateral_held_back_while_safety_needs_acc`：ACC 退出后状态仍是 `enabled`（记忆保留），
  但 `lat_active=False`（safety 还不允许）。
- `test_lateral_survives_acc_cancel_when_safety_allows`：`require_long=False` 时才给出扭矩，
  这是 `byd.h` 解耦 `controls_allowed` 之后要达到的目标行为。

树内冒烟（直接用拷进树的模块跑一拍）：

```python
>>> b = MadsBridge(); b.update(0.01, BridgeSignals(param_on=True, active=True, long_active=True))
BridgeOutput(lat_active=True, enabled=True, state=<MadsState.enabled: 2>, alert='enabled')
```

`wire_features.py <tree> --check` → 8 项全部 `already wired / up to date` → `wired`，
`controlsd.py` / `card.py` / `mads.py` / `mads_bridge.py` 全部 `py_compile` 通过。

## 6. 还没做（按顺序）

- [x] **`controls_allowed` 脱离 AccState**（`byd.h`）—— 已用 **safety param 位 0x20**
      (`BydSafetyFlags.MADS_LAT_ONLY`) 解耦，选的是 `steer_req` 作为横向使能信号：
      `lat_allowed = controls_allowed || (mads_lat_only && steer_req)`。限幅/速率/一致性检查不减，
      默认位为 0 时行为与官方完全一致。见 docs/14 第 4 节与 `test_byd_safety.py` 的 5 条 MADS 用例。
      为什么不用方案 A（ACC 键）/ B（0x32E 保留位）：A 会让 MADS 与原车 ACC 抢同一个按键语义，
      B 要在原车正使用的帧里改内容、且等于自证许可；param 位是 panda 本来就有的配置通道。
      **代价**：param 只在 panda 初始化时下发 —— 改参数后必须重新上电/新行程才生效。
- [ ] **UI**：selfdriveState 仍然是"ACC 状态"，MADS 接管时没有可见指示。
      计划把 `MadsBridge` 的 `state/alert` 通过一个新的 `madsState` 话题或复用 `selfdriveState` 的 alert 发出去。
- [ ] **LKAS 按钮**：v1 只认 `cancel`，BYD 的 LKAS 专用键（`ButtonEvent.Type.lkas`）还没接进 engage/disengage。
      （0x3B0 里只有 ACC 那组键，没有独立 LKAS 键，要另找信号源。）
- [ ] **参数 UI**：`Mads` / `MadsSteeringModeOnBrake` 目前只能 `param set`，没有设置页。
- [ ] 台架：`steerTorque` 峰值与 `STEER_MAX=300` 的关系；以及 `require_long=False` 时
      panda 是否真的放行（先跑 `test_byd_safety` 的对应用例）。