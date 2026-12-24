# EasyPilot 接线补丁（落到干净 sunnypilot 2025.002 基线上）

基线：`sunnyhaibin/sunnypilot` tag `staging/2025.002.000/2025.11.06-3551`（commit `cde88fd`）
子模块：`opendbc` = `c7126f8ba620eb06fe345013081e97503331bbe1`，`panda` = `69ab12ee2a2958bb9825bd772ff03be6714b6c0e`

以下 6 处是**唯一**需要改上游文件的地方，其余全部落在新目录 `opendbc/car/byd/`、
`opendbc/safety/modes/byd.h`、`opendbc/dbc/byd_han_dmev_2020.dbc`。

---

## 1. `opendbc/safety/safety_declarations.h`

在 `#define SAFETY_VOLKSWAGEN_MEB 34U` 后面加一行：

```c
#define SAFETY_BYD 35U
```

> 35 必须和 `car.capnp` 里的 `byd @35` 保持一致；panda 侧和 PC 侧靠这个数字握手。

---

## 2. `opendbc/safety/safety.h`

(1) 头文件包含区，在 `#include "opendbc/safety/modes/hyundai_canfd.h"` 后新增：

```c
#include "opendbc/safety/modes/byd.h"
```

(2) `set_safety_hooks()` 的 `safety_hook_registry[]` 里，在 `{SAFETY_TESLA, &tesla_hooks},` 后新增：

```c
    {SAFETY_BYD, &byd_hooks},
```

> 注意：**不要**放进 `#ifdef ALLOW_DEBUG` 里，否则 release 固件没有 BYD 模式。

---

## 3. `opendbc/car/car.capnp`

`enum SafetyModel` 末尾（`volkswagenMeb @34;` 之后）加：

```capnp
    byd @35;
```

---

## 4. `opendbc/car/values.py`

```python
 from opendbc.car.body.values import CAR as BODY
+from opendbc.car.byd.values import CAR as BYD
 from opendbc.car.chrysler.values import CAR as CHRYSLER
```

```python
-Platform = BODY | CHRYSLER | FORD | GM | HONDA | HYUNDAI | MAZDA | MOCK | NISSAN | PSA | RIVIAN | SUBARU | TESLA | TOYOTA | VOLKSWAGEN
+Platform = BODY | BYD | CHRYSLER | FORD | GM | HONDA | HYUNDAI | MAZDA | MOCK | NISSAN | PSA | RIVIAN | SUBARU | TESLA | TOYOTA | VOLKSWAGEN
```

> `BRANDS = get_args(Platform)` 会自动带上 BYD，不需要另改。

---

## 5. `opendbc/car/torque_data/override.toml`

按 `BYD注入包_byd_inject` 口径给 10 个平台统一补占位值（顺序 = `[LAT_ACCEL_FACTOR, MAX_LAT_ACCEL_MEASURED, FRICTION]`，实车需标定）：

```toml
"BYD_HAN_DM_20" = [2.2, 2.5, 0.145]
"BYD_HAN_EV_20" = [2.2, 2.5, 0.145]
"BYD_TANG_DM" = [2.2, 2.5, 0.145]
"BYD_TANG_DMI_21" = [2.2, 2.5, 0.145]
"BYD_SONG_PLUS_DMI_21" = [2.2, 2.5, 0.145]
"BYD_SONG_PLUS_DMI_22" = [2.2, 2.5, 0.145]
"BYD_SONG_PLUS_DMI_23" = [2.2, 2.5, 0.145]
"BYD_SONG_PRO_DMI_22" = [2.2, 2.5, 0.145]
"BYD_QIN_PLUS_DMI_23" = [2.2, 2.5, 0.145]
"BYD_YUAN_PLUS_DMI_22" = [2.2, 2.5, 0.145]
```

> 因为 `values.py` 里把 `BYD_TANG_DMI_21` 放进了 `TORQUE_LAT_CAR`，
> `configure_torque_tune()` 会用 `get_torque_params()[candidate]`，缺这一行会 **KeyError 起不来**。
> 想先用 PID 横向：把 `TORQUE_LAT_CAR` 里的 `CAR.BYD_TANG_DMI_21` 去掉即可，两者互斥。

---

## 6. 车型选择 UI（sunnypilot Qt）

两件事：

**(a) 生成/刷新 car_list**

```bash
python -m opendbc.car.car_list          # 或 sunnypilot 对应的 generator
```

确认新文件里出现 `BYD_TANG_DMI_21` 且 `dashcamOnly == false`。

**(b) 品牌设置页（可选）**

sunnypilot 的 Qt UI 用 `__has_include` 探测 BYD 面板：

```
selfdrive/ui/sunnypilot/qt/offroad/settings/vehicle/byd_settings.{h,cc}
```

- 文件存在 → 自动编译并出现在品牌列表里；
- 文件不存在 → 品牌列表里没有 "byd"，`brand_settings_factory.cc` 会跳过。

**EasyPilot 第一阶段先不要放这两个文件**：它们挂的开关
（`BYDSnG` / `BYDForceTorqueFix` / `BYDHandsoffFix` / `BYDForceLowTorqueFactor` / `BYDReverseAccCAN`）
当前在本包里没有消费者，放了就是空开关。等第二阶段把 param→safetyParam 位映射做出来再启用。

车型选择本身不依赖这个面板：`PlatformSelector` 走 `car_list.json`。

---

## 7. 可选：safety 单测

`opendbc/safety/tests/` 每个品牌一个测试文件。自建分支建议补 `test_byd.py`，
最低限度覆盖：

1. 静止 + 未踩刹车时不允许 `LKAS_Output != 0`；
2. `steer_req=0` 但 `desired_torque!=0` → 必须拒绝；
3. 扭矩阶跃超 `max_rate_up` → 必须拒绝；
4. `byd_eps_cruiseactivated=1` 时允许（唐 DM-i 的真实行为）。

没有这套测试就先别上开放道路。`safety_harness` 的用例模板直接抄 `test_tesla.py` 的骨架。