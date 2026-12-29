# EasyPilot — BYD 唐 DM-i 2021 全明文分支包

目标：在**不依赖任何 pyarmor 密文 / 第三方二进制**的前提下，让唐 DM-i 2021 跑起
openpilot 的横向控制，并且**全部代码可读、可改、可 review**。

适用基线：`sunnyhaibin/sunnypilot` tag `staging/2025.002.000/2025.11.06-3551`
（与 C3 设备同代，`_get_params` 7 参数、`CarState(CP, CP_SP)` 双状态 API）。

---

## 1. 包里有什么

```
files/
  opendbc/car/byd/            车辆层，8 个明文 py（改写自社区 BYD 移植 + 修正）
  opendbc/dbc/byd_han_dmev_2020.dbc   16 条报文（名字与内容同 BYD注入包_byd_inject），唐 DM-i 所需全在
  opendbc/safety/modes/byd.h  安全层，0.11 API 重写版（原社区版是 0.10 的 max_steer 写法）
patches/README.md             6 处上游接线，逐条给 diff
verify_port.py                离线自检（语法 / DBC 信号 / safety 字段 / 枚举一致性）
```

**不含**：任何 `.pyc`、`.so`、`.bin`、pyarmor runtime、作者私有工具。整个分支 100% 明文。

---

## 2. 相对原实现改了什么（有据可查）

| 文件 | 改动 | 原因 |
|---|---|---|
| `carstate.py` | `btn_acc_set_reset` 读 `BTN_AccUpDown_Cmd` | 原代码误读 `BTN_AccCancel`，SET/RES 键失效 |
| `carstate.py` | `brake/gas` 归一化到 0..1 | 原 `int()` 把 0.01 缩放后的值截断，单位错 |
| `carstate.py` | 删掉 `correct_factor` 恒等插值；补 `vEgoCluster` | 死代码 / 仪表显示用 |
| `carcontroller.py` | `self.soft_start_torque_limit` → `steer_softstart_limit` | 原代码写了不存在的属性，软启动限幅没复位 |
| `interface.py` | `dashcamOnly = candidate not in OWN_CAR` | 原版**全部**平台强制 False，等于对所有 BYD 放开控制 |
| `interface.py` | `radarUnavailable = candidate not in PT_RADAR_CAR` | 原版无条件 True，连有 MRR 的老平台也被关掉 |
| `interface.py` | 去掉重复的 `minEnableSpeed` | 笔误 |
| `values.py` | 沿用注入包 DBC 名 `byd_han_dmev_2020`；`OWN_CAR`；唐 DM-i 进 `TORQUE_LAT_CAR` | 车型数据以注入包为准（扭矩用其占位值 `[2.2, 2.5, 0.145]`，待实车标定） |
| `safety/modes/byd.h` | `max_steer` → `max_torque` + 补 `driver_torque_*` 等字段 | 0.11 的 `TorqueSteeringLimits` 改了结构，原头文件直接编不过 |
| `safety/modes/byd.h` | 保留 `byd_eps_cruiseactivated` 并入 `steer_req` | 唐 DM-i LKAS 生效时 EPS 会自己置 CruiseActivated，否则被判"无请求给扭矩" |

---

## 3. 落地步骤

```bash
# 1) 干净基线
git clone https://github.com/sunnyhaibin/sunnypilot.git easypilot
cd easypilot && git checkout cde88fd
git submodule update --init --recursive      # opendbc c7126f8 / panda 69ab12e

# 2) 放文件
cp -r <pkg>/files/opendbc/car/byd            opendbc_repo/opendbc/car/
cp    <pkg>/files/opendbc/dbc/byd_han_dmev_2020.dbc opendbc_repo/opendbc/dbc/
cp    <pkg>/files/opendbc/safety/modes/byd.h opendbc_repo/opendbc/safety/modes/

# 3) 打 6 处接线补丁（见 patches/README.md）

# 4) 自检
python verify_port.py --opendbc opendbc_repo/opendbc

# 5) 离线跑通车型参数
python -c "from opendbc.car.byd.interface import CarInterface as I; print(I.get_params('BYD_TANG_DMI_21', {}, [], False, False, False))"
```

第 5 步必须能打印出 `dashcamOnly: false`、`safetyConfigs[0].safetyModel: 35`、
`lateralTuning.torque.latAccelFactor: 2.5`。任何一项不对，都不要上车。

---

## 4. 固件：分两阶段，别一上来就刷

**阶段 1（推荐先做）**：不刷固件，直接用 C3 现有 panda 固件验证车控链路。
现有固件里已经有 BYD safety（`panda_h7.bin.signed` 内 24 处 `byd_*` 符号），
低 5 位平台标志位（0x1..0x10）与我们 `BydSafetyFlags` 一致，报文集合也一致，
所以**本包的车控代码可以原样跑在现有固件上**。这一步能验证：
识别 → engage → LKAS_Prepared 握手 → 转向。

**阶段 2**：自编译固件。panda 的 safety 源码就在 `opendbc/safety/`（panda 的
`SConscript` 直接引用 `opendbc/safety/can.h`），所以：

```bash
git clone https://github.com/sunnyhaibin/panda.git && cd panda
git checkout 69ab12ee2a2958bb9825bd772ff03be6714b6c0e
../opendbc_repo 已带 byd.h  →  scons -u       # 产物在 board/obj/
```

**坑**：`panda.bin.signed` 的签名校验在 bootstub 里，自己编的固件必须配自己的
bootstub（一次性 DFU 刷入）。这是不可逆操作，动手前先备份现有
`bootstub.panda_h7.bin` + `panda_h7.bin.signed`，并且**确认能 DFU 恢复**。

---

## 5. 验证门（每道门不过就不许进下一道）

| 门 | 内容 | 通过标准 |
|---|---|---|
| G0 | `verify_port.py` + 第 5 步打印 | 全绿 |
| G1 | 静止上电，看 `CarState` | 车速 0、档位 P、无 `steerFaultPermanent`、`canValid=True` |
| G2 | 挂 D 怠速滑行 | `vEgo` 与仪表一致（±1kph）、`steeringAngleDeg` 与方向盘一致 |
| G3 | 封闭场地，20km/h 直道 engage | `LKAS_Prepared` 置 1 → `lkas_active` → 方向盘有轻微跟随、无 EPS 报警 |
| G4 | 20-40km/h 缓弯 | 不画龙、不抢方向；驾驶员轻扶可覆盖 |
| G5 | 连续 10 分钟 | 无 `TorqueFailed`、无 DTC、无 EPS 锁止 |

G3 之前**不要在开放道路**做任何测试。`steerFaultPermanent`（`TorqueFailed`）一旦置起，
EPS 会拒绝所有输入直到整车重启 —— 这就是为什么 G3 要放封闭场地。

---

## 6. 已知未完成（第二阶段清单）

1. **纵向**：`carcontroller` 的 `acc_cmd` 注入已就绪，safety 也留了位置，但
   `EXP_LONG_CAR` 刻意不含唐 DM-i。需要先有 rlog 标 `K_jerk_*` / `ACCEL_MAX`。
2. **实验开关**：设备端 UI 有 `BYDSnG` / `BYDForceTorqueFix` / `BYDHandsoffFix` /
   `BYDForceLowTorqueFactor` / `BYDReverseAccCAN` 五个开关，对应固件里
   `byd_torque_rematching` / `byd_force_torque_fix` / `byd_low_torque` /
   `byd_reverse_acc_can` / `byd_longitudinal`。**位映射未知**（在密文 interface.py 里）。
   自建分支的好处是：这五个开关的语义由我们自己定义，写进 `BydSafetyFlags` 高字节即可。
3. **counter/checksum 校验**：目前 rx 全 `ignore_checksum/ignore_counter`。抓包确认
   counter 步进规则后逐条打开，才能真正防重放。
4. **轮速**：现在用仪表车速（0.0719kph/bit）。抓到 IPB 轮速报文后换轮速平均。
5. **多平台**：`car_list.json` 里设备端有 38 个平台，本包只带 10 个（其余缺 DBC 定义）。
   加平台 = 加 `BydPlatformConfig` + 对应 DBC + 指纹。

---

## 7. 法律与安全声明

- 这套代码会**直接控制你车的转向**。任何一次误判都是实车事故。
- 方向盘扭矩限幅（`max_torque=300` 等）目前沿用汉 DM 的数值，**不是**唐 DM-i 的实测值。
  在 G3 之前必须用实车数据确认，否则可能触发 EPS 锁止。
- 本包只对 `BYD_TANG_DMI_21` 放开控制（`dashcamOnly=False`），其余平台一律只读。
- 公开参考实现（`yuluoqingcheng/openpilot-mypilot-community-dbcall`）**没有 license**，
  本包只把它当"行为参考"，代码按 2025.002 的 API 重写；对外分发前请自行确认授权。