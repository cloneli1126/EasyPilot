# 09 · 直接替换设备的加密 BYD 包：可行性与落地

> 虫师的思路：不破解 pyarmor，直接把 `BYD注入包_byd_inject` / 我们的明文包盖到设备
> `opendbc/car/byd/` 上。**结论：可以，而且这是最干净的路**——但要先对齐三个数。

## 0 为什么可行（证据）

设备树 `H:\Openpilot\sp-device\openpilot`（sunnypilot_chn 2025.002.000）里，真正加密的只有 **15 个 py**：

```
opendbc_repo/opendbc/can/dbc.py          1
opendbc_repo/opendbc/car/byd/*.py        8   ← 要换的就是这 8 个
opendbc_repo/opendbc/car/interfaces.py   1
（其余 894 个 py 全是明文）
```

全树对 BYD 包的**引用只有 3 处**，而且我们要的符号全都有：

| 位置 | 要什么 | 我们 |
| --- | --- | --- |
| `opendbc/car/values.py:21` | `from opendbc.car.byd.values import CAR as BYD`（try/except） | ✅ `CAR` |
| `sunnypilot/selfdrive/controls/lib/nnlc/helpers.py:19` | `lateral_weights` | ✅ 本轮新增 |
| `sunnypilot/selfdrive/controls/lib/nnlc/model.py:16` | `lateral_weights` | ✅ 本轮新增 |

挂点也早就留好了，不用改：

- `cereal/car.capnp:781` → `byd @35;`（与 panda 固件 `SAFETY_BYD 35U` 对齐）
- `opendbc/car/torque_data/override.toml:112-151` → 45 行 BYD 平台扭矩参数，含 `"BYD_TANG_DMI_21" = [2.50, 2.50, 0.10]`
- `selfdrive/ui/sunnypilot/qt/offroad/settings/vehicle/byd_settings.cc` → 品牌设置页已在（C++，明文）

API 也是同一代：`opendbc-base` = `sunnypilot/opendbc@c7126f8`（"Tesla: Coop Steering"），
`_get_params(ret, candidate, fingerprint, car_fw, alpha_long, is_release, docs)` 七参数、
`CarState.update -> (CS, CS_SP)`、`CarController.update(CC, CC_SP, CS, now_nanos)`——
我们这 8 个文件本来就是按它写的（`carstate.py:227 return ret, ret_sp`）。

## 1 三个必须先对齐的数

| # | 风险 | 为什么要紧 | 怎么拿 |
| --- | --- | --- | --- |
| 1 | 平台名 | 设备有 **~45** 个 BYD 平台，含 `BYD_TANG_DMI_21_ALT`；我们只有 10 个。若车指纹落在 `_ALT`，换包后直接"未识别车型" | `tools/dump_byd_constants.py` 的 `live_car_params.carFingerprint` |
| 2 | `safetyParam` | 这个整数被**签名 panda 固件**解释，决定用哪套 BYD 报文/限幅。我们的 `BydSafetyFlags.TANG_DMI = 0x2` 是按社区血缘推的，没实证 | 同上 `live_car_params.safetyConfigs[0].safetyParam` |
| 3 | NNLC 权重 | 换了包就没有权重；`lateral_weights()` 返回 None → NNLC 灰 | 同上 `lateral_weights` |

拿到 #1 #2 后，我们就是**按真车数值**配置，而不是按社区默认猜。

## 2 换包会"变没"的东西（不影响控车，但要知道）

`byd_settings.cc` 里有 8 个设备专有开关，由**他们加密的 python** 消费，我们的包不读：

```
BYDSnG  BYDForceTorqueFix  BYDHandsoffFix  BYDForceLowTorqueFactor
BYDReverseAccCAN  BYDReverseBsmCAN  BYDEnableRadarMeas  BYDAngleControlOffset
```

换完这 8 个开关会变成"能拨但没用"。其中部分显然对应 panda 固件里的
`byd_force_torque_fix` / `byd_torque_rematching` / `byd_ng_epb` 符号 → 实现它们要连安全层一起做。

另外：车型列表会从 ~45 缩到 10（只影响 UI 选车页，不影响你车的指纹匹配，前提是 #1 对得上）。

## 3 已交付

```
dist/byd-swap/
  opendbc/car/byd/*.py         8 个明文文件（含按键/踏板/softstart/radar 四处修复）
  opendbc/dbc/byd_han_dmev_2020.dbc
  install.sh                   盖上去，原件备份到 car/byd/.enc-backup-<时间戳>/
  rollback.sh                  取最新备份还原
  MANIFEST.sha256
```

生成：`python tools/build_swap.py`。设备上：

```bash
# 拷过去后
cd /data/openpilot/tools && sh /path/to/byd-swap/install.sh    # 默认 /data/openpilot
# 不对就
sh /path/to/byd-swap/rollback.sh
```

## 4 推荐顺序

1. **先跑 dump**（`tools/dump_byd_constants.py`）→ 拿到平台名、safetyParam、NNLC 权重。
2. 我按真车数值调 `values.py` 的 `BydSafetyFlags` 映射与 `EXP_LONG_CAR`，写 `nnlc_weights/BYD_TANG_DMI_21.json`。
3. 再 `install.sh` 换包 → 重启 → 看 LKAS/ACC 是否正常、panda 是否报 fault。
4. 任何不对：`rollback.sh` 立刻回到官方加密包。