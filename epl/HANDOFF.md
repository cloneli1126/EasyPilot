# HANDOFF — EasyPilot on openpilot 1.0

> **2026-12-27 方向变更（以此为准）**：实车是 comma tici / AGNOS 12.4→16，不能装 1.0 树；
> **openpilot-1.0 暂停开发，全部迁移回 0.10.3 实车树**。当前 0.10.3 树已接入 UI 移植与
> 0.10.x 分体模型选择器（`docs/25`），本地 `check_all --tree openpilot-0.10.3` 24 项通过；
> 下一步是把 0.10.3 树同步进 `H:\Openpilot\elp-deploy` 并上车验证。下文 1.0 内容仅作历史参考。

> 写给在 dsh 上接手的人（或下一个会话的我）。
> 最后更新：2026-12-23。对应提交：EasyPilot `b76a062`、openpilot-1.0 `c9696a1`、opendbc `844bce5`。

---

## 0. 一句话现状

EasyPilot 的全部自研功能（BYD 唐平台、MADS、打灯自动变道、自绘 UI、功能日志）**已经移植到 openpilot 1.0 并 wire 进树，代码层完成、静态验证通过，但一次都没有在实车/设备上跑过**。

旧基线 openpilot 0.10.3 **已冻结，不要再动**（用户明确指令：以 1.0 为主）。

---

## 1. 代码地图（迁移时这些必须带走）

| 路径 | 作用 | git 状态 |
|---|---|---|
| `H:\Openpilot\EasyPilot\` | **自研源码唯一真源**：`src/features/{mads,auto_lane_change,ui,telemetry}` + `docs/` + `apps/screenlink` + `design/` + `tools/` | 已提交 `b76a062` |
| `H:\Openpilot\official\openpilot-1.0\` | 目标树，已 wire 进全部功能 | 已提交 `c9696a1` |
| `H:\Openpilot\official\openpilot-1.0\opendbc_repo\` | 子模块，含唐的平台层 + safety | 已提交 `844bce5` |
| `H:\Openpilot\official\openpilot-0.10.3\` | 旧基线 | **冻结，只读**，勿改勿 wire |
| `H:\Openpilot\elp-deploy\` | 0.10.3 时代的自包含部署包 | 过时，需重做 |
| `H:\Openpilot\example\c3`、`sp-device` | 参考样本（pyarmor 密文 / SP 源码） | 只读，不是我们的代码 |

**核心机制**：`EasyPilot/tools/wire_features.py <tree>` 把 `src/features/*` **拷贝**进目标树并打补丁（幂等）。
树里的 `mads.py` / `assist.py` 等是**产物**，改功能必须改 `EasyPilot/src/features/`，否则下次 wire 被覆盖。

---

## 2. 环境与复现

### 2.1 子模块版本（openpilot 1.0 锁定，必须完全一致）

```
opendbc_repo  66b4002
panda         2ac5253
msgq          42554d0
rednose       b0113ff
teleoprtc     f19ceb4
tinygrad      9ae5c0b
```

### 2.2 网络（**重要坑**）

本机 **GitHub 直连不通**，`git submodule update` 会失败。
解法：`.gitmodules` 里全部 URL 改为 gh-proxy 前缀，已验证可用：

```
https://gh-proxy.com/https://github.com/commaai/opendbc.git
```

`git ls-remote --heads` 和 `submodule update --depth 1` 都能正常工作。
**迁到 dsh 后如果那边能直连 GitHub，记得把 `.gitmodules` 改回官方 URL**（或保持，不影响功能）。

### 2.3 Python 环境

- Windows：Python 3.11.9 + numpy 2.4.6 + **pycapnp 2.3.0**（`pip install pycapnp`）
- WSL Ubuntu-22.04：gcc 11.4.0，**没有 pip / 没有 scons / sudo 要密码**（装不了东西）
- 因此：safety 的 scons 测试跑不起来；vehicles 的 CarParams 验证走 Windows Python + `sys.path.insert(0, '.')`

### 2.4 常用命令

```bat
:: 把功能 wire 进 1.0（幂等，--check 只报告不落盘）
python H:\Openpilot\EasyPilot\tools\wire_features.py H:\Openpilot\official\openpilot-1.0 --check
python H:\Openpilot\EasyPilot\tools\wire_features.py H:\Openpilot\official\openpilot-1.0

:: 功能单测（纯 Python，含"直接测 1.0 树里的 desire_helper"的集成用例）
cd /d H:\Openpilot\EasyPilot && python -m pytest src\features -q     :: 94 passed

:: 唐的 CarParams 能不能建起来
cd /d H:\Openpilot\official\openpilot-1.0\opendbc_repo
python -c "import sys;sys.path.insert(0,'.');from opendbc.car.byd.interface import CarInterface;CP=CarInterface.get_non_essential_params('BYD_TANG_DMI_21');print(CP.dashcamOnly,CP.steerControlType,hex(CP.safetyConfigs[0].safetyParam))"

:: safety 头文件语法检查（不需 scons）
wsl -d Ubuntu-22.04 -e bash -c "cd /mnt/h/Openpilot/official/openpilot-1.0/opendbc_repo && printf '#include \"opendbc/safety/safety.h\"\nint main(void){return 0;}\n' > /tmp/t.c && gcc -fsyntax-only -I. /tmp/t.c && echo PASS"
```

---

## 3. 已完成（逐项 + 提交号）

### 3.1 BYD 唐平台移植（opendbc）

提交：`e2412d9`（移植）→ `5d55fe0`（API 适配）→ `844bce5`（carstate 修复）

- 用 EasyPilot 0.10.3 的唐实现覆盖官方 `opendbc/car/byd/`（官方只有 BYD_ATTO_3 且不完整）
- 新增 `opendbc/dbc/byd_han_dmev_2020.dbc`
- 官方 `byd_atto3.dbc` 与唐的 DBC **消息 ID 完全对齐**（287/307/578/790/813/814/834/944/1048），说明是同一代 BYD CAN 架构
- 验证：`get_non_essential_params('BYD_TANG_DMI_21')` →
  `dashcamOnly=False` / `steerControlType=torque` / `safetyParam=0x2` / `latTuning=torque`
- carstate / carcontroller / get_can_parsers(pt+cam) 均能实例化

### 3.2 Safety 按 1.0 API 重写

文件：`opendbc/safety/modes/byd.h`（10493 字节，gcc 语法检查通过）

1.0 的三条硬约束导致 0.10.3 的写法不能照搬：

1. **全局状态全部收进 `safety.` 结构体**（A/B 双份冗余）→ 所有 `gas_pressed` / `controls_allowed` / `torque_meas` 加前缀
2. **`test_globals.py` 强制只有 `enter_controls`/`exit_controls` 能写 `controls_allowed`** → 0.10.3 那种"临时替换全局再还原"的 MADS 技巧既非法、又会破坏双份一致性
3. **hooks 无条件调用**（`get_counter`/`get_checksum`/`compute_checksum` 留空会崩）→ 已补实现

MADS 的新设计（关键）：

```c
if (byd_mads_lat_only) {
  lat_allowed = safety.controls_allowed || steer_req;
  tx = !byd_steer_torque_checks(desired_torque, steer_req, lat_allowed);  // 参数化副本
} else {
  tx = !steer_torque_cmd_checks(desired_torque, steer_req, BYD_STEERING_LIMITS);  // 上游原版，一行不改
}
```

**默认关闭时与官方行为完全一致**，限幅/速率/实测一致性检查一条不减。

### 3.3 MADS + 打灯自动变道 wire 进 1.0

提交：EasyPilot `b9274cf` → openpilot-1.0 `c9696a1`

- `wire_features.py` 新增 `SUB` / `detect_sub()` / `tpath()`，自动识别 1.0 布局（`<tree>/openpilot/`）
- `controlsd.py`：`_mads_params` / `_mads_update()`，`CC.latActive` 改为 `(selfdriveState.active or mads_lat_active) and 原守卫`
- `desire_helper.py`：ALC latch 注入（1.0 的 `update(self, carstate, lateral_active, lane_change_prob)` 签名变了，但锚点全在）
- `card.py`：`MadsLatOnly` 随 safetyConfigs 下发
- `params_keys.h`：`Mads*` / `AutoLaneChange*` / `Epl*` 参数键

### 3.4 UI 按 1.0 规则重建

提交：EasyPilot `b76a062` → openpilot-1.0 `c9696a1`

- `PanelType.ASSIST = 6` + `_panels` 注册 `AssistLayout` → 侧栏自动出现 Assist
- `HudRenderer` 持有 `EplChipRenderer`，每帧 `render(rect)`
- 主题色常量注入 `settings.py`（`TEXT_NORMAL` 等）+ 侧栏玻璃补丁
- 落地：`openpilot/selfdrive/ui/{epl_theme.py, onroad/epl_chip.py, onroad/chip_logic.py, layouts/settings/assist.py}`

---

## 4. 踩坑清单（1.0 相对 0.10.3 的真实差异）

> 这些都是**跑起来才发现**的，官方文档抄不到。迁移时优先查这里。

### 4.1 CarParams / CarSpecs（opendbc）

| 差异 | 处理 |
|---|---|
| `CarSpecs.mass` 字段被删除 | 去掉 10 处 `mass=` |
| `FwQueryConfig` 新增必填 `fw_version_regex` | 给 `b'.*'` 占位（官方 byd 也没填） |
| `enableBsm`/`startingState`/`startAccel`/`vEgoStarting`/`vEgoStopping` 移进 `CarParams.deprecated` group | 改 `ret.deprecated.xxx` |
| `stopAccel` **仍在顶层**，没被移走 | 保持 `ret.stopAccel`（差点被批量脚本误改） |
| `LongitudinalPIDTuning.kpBP/kpV` 移进 deprecated group | `longitudinalTuning.deprecated.kpBP` |
| torque 参数表（`torque_data/params.toml`）**没有 BYD 条目** | `substitute.toml` 映射到 `TOYOTA_HIGHLANDER_TSS2`（2.1t SUV，待实车标定替换） |

**额外发现：官方 1.0 的 BYD 包本身是半成品**——`FwQueryConfig` 缺必填参数、torque 参数表无条目，官方自己的 `BYD_ATTO_3` 在 1.0 里根本跑不起来。

### 4.2 wire 锚点

| 位置 | 1.0 的变化 | 处理 |
|---|---|---|
| `card.py` | `secOcRequired and not is_release` → `secOcRequired` | fallback 锚点 |
| telemetry import | 锚定的 `MARK_MADS_IMPORT` 在 `--check` 下还不存在（不落盘） | 退回 `longcontrol` import |
| telemetry `__init__` | 同上，锚定 `self._mads_tick` | 退回 `cloudlog("controlsd got CarParams")` |
| `onroad/exp_button.py` | **1.0 整个删掉了** | 改挂 `_font_medium` 初始化 + `_draw_current_speed` 之后 |

### 4.3 UI 层

| 差异 | 处理 |
|---|---|
| `import pyray as rl` → `import raylib_nb as rl` | 全树替换（1.0 已无 pyray 残留，**不能混用**） |
| `list_view.simple_item(title)` → `text_item(title, value)`（value 必填） | 状态行改 `text_item(tr("日志状态"), 取值)` |
| `shader_polygon.py` → `polygon.py` | 着色器路径变了，做毛玻璃要按新路径重写 |

其余全兼容：`toggle_item`/`button_item`/`multiple_button_item`/`Scroller`/`Widget._update_state`+`_render` 签名一个没变。

### 4.4 测试基础设施

- 6 个 ALC 集成测试**之前在 pytest 下从未跑通过**（`TREE` 只在 `main()` 里赋值 → `NameError`）
- 已修：`TREE` 改模块级 + `EASYPILOT_TREE` 环境变量、补 `openpilot.cereal` stub、autouse fixture、`_lib_dir()` 适配 1.0

---

## 5. 验证矩阵

| 项 | 方法 | 结果 |
|---|---|---|
| BYD 唐 CarParams | `get_non_essential_params` | ✅ dashcamOnly=False / torque / safetyParam=0x2 |
| carstate / carcontroller | 实例化 + `get_can_parsers` | ✅ pt + cam 两条总线 |
| safety 头文件 | `gcc -fsyntax-only` | ✅ PASS |
| safety 行为测试 | scons（WSL 无 sudo，装不了） | ❌ **未做** |
| MADS 状态机 | `test_mads.py` 21 例 | ✅ |
| MADS bridge | `test_bridge.py` 13 例 | ✅ |
| ALC 纯逻辑 | 14 例 | ✅ |
| ALC × 1.0 树集成 | 6 例（直接加载 1.0 的 desire_helper） | ✅ |
| UI 角标逻辑 | `test_chip_logic.py` 14 例 | ✅ |
| 功能全量 | `pytest src/features` | ✅ 94 passed |
| **实际渲染** | 需要 raylib_nb 运行环境 | ❌ **未验证**（Windows 跑不了） |
| **实车行为** | 需要设备 | ❌ **完全未验证** |

---

## 6. 后续计划（按优先级）

### P0 — 装到设备上看一眼
当前所有代码从没跑过进程。下一步最小可验证目标：1.0 树能启动、UI 能画出角标和 Assist 面板。
阻塞项：**设备型号未定**（决定 APK 怎么打、能不能直接装）。

### P1 — safety 实车/台架验证
- `opendbc/safety/modes/byd.h` 里 `BYD_STEERING_LIMITS` 沿用的是**汉 DM 的标定值**（`max_torque=300` 等），必须用唐实车数据复核
- MADS 的 `lat_allowed` 路径要确认：ACC 关闭时打方向，EPS 真的接受我们的扭矩请求
- 台架记录自动变道时 `steeringTorque` 峰值是否触碰 300

### P2 — UI 设计体系里没实现的大组件
`docs/02-UI设计体系.md` 规划了但**从未实现**（不是迁移遗漏，是新开发）：
- `SpeedRing` 环形速度 + 数字滚动
- `ModelView` 车道透视
- 全屏两级高斯毛玻璃（GPU pass，1.0 要用 `polygon.py` 新路径）
- `SegmentedControl` / `Sheet` 抽屉

### P3 — 纵向标定
`substitute.toml` 里唐映射到汉兰达是**占位**，实车表现会偏。需要按 `docs/21-纵向控制.md` 跑标定。

### P4 — 打包部署
`elp-deploy` 是 0.10.3 时代的，需要按 1.0 的张量/依赖重新做自包含部署包。

### P5 — safety 本地测试基建
WSL 缺 sudo/pip/scons。要真正跑 `opendbc/safety/tests/test_byd.py`，需要：
- 换一个有 sudo 的 WSL，或
- 在 Windows 上装 arm-none-eabi-gcc + scons（`pip install scons`）

---

## 7. 红线（别踩）

1. **不要改 `H:\Openpilot\official\openpilot-0.10.3`** —— 已冻结
2. **不要手改 openpilot 树里的 wire 产物**（`mads.py`/`assist.py` 等）—— 改 `EasyPilot/src/features/` 再 wire
3. **不要在两个树之间并行改功能** —— 只认 1.0
4. **MADS 默认必须关闭**（`Mads` 参数默认 false），且关闭时行为要等价官方
5. **不要为了 MADS 去写 `safety.controls_allowed`** —— 1.0 有静态检查，且会破坏 A/B 一致性
6. `safety` 是安全关键代码，任何改动都要有测试或台架依据

---

## 8. 相关文档

| 文档 | 内容 |
|---|---|
| `docs/00-决策记录.md` | 历史决策（含"以 1.0 为主"的转折） |
| `docs/02-UI设计体系.md` | 毛玻璃/token/组件规划（部分未实现） |
| `docs/11-打灯自动变道.md` | ALC 设计与门控语义 |
| `docs/13-MADS内核.md` | MADS 状态机设计 |
| `docs/14-safety本地测试.md` | safety 测试思路（基建未通） |
| `docs/21-纵向控制.md` | 纵向标定方法 |
| `docs/23-低延迟投屏架构.md` | 投屏 App（独立于本迁移） |

---

## 9. 怎么迁到 dsh（**先看这节，否则会丢提交**）

### 9.1 现状：所有提交都只在本机磁盘

| 仓 | remote | 能否 push |
|---|---|---|
| `EasyPilot` | `github.com/cloneli1126/EasyPilot.git` | 是你的仓，但本机 GitHub 直连不通（需 VPN / gh-proxy） |
| `openpilot-1.0` | `gitee.com/mirrors/openpilot.git` | ❌ 官方镜像，无权推送 |
| `opendbc_repo` | `gh-proxy.com/.../commaai/opendbc.git` | ❌ 官方仓，无权推送 |

**因此这些提交只存在于 `H:\` 本地磁盘，远端没有任何备份**：

```
EasyPilot       b9274cf  wire_features 支持 1.0 布局
EasyPilot       b76a062  UI 按 1.0 规则重建
openpilot-1.0   c9696a1  EasyPilot 功能接入 1.0
opendbc         e2412d9  BYD 唐移植到 1.0 基线
opendbc         5d55fe0  适配 CarParams/CarSpecs API
opendbc         844bce5  carstate CP.enableBsm 修复
```

### 9.2 三种迁移方式

**方式 A：整目录打包（最省事，推荐）**

用 robocopy 或压缩包，**必须包含 `.git` 目录**：

```bat
:: 只拷必要内容，排除构建产物和缓存
robocopy H:\Openpilot\EasyPilot  X:\dsh\EasyPilot  /E /XD __pycache__ .venv build /XF *.pyc
robocopy H:\Openpilot\official\openpilot-1.0 X:\dsh\openpilot-1.0 /E /XD __pycache__ .venv build node_modules .sconsign* /XF *.pyc
```

`openpilot-1.0` 体积大，但 `.git` + `opendbc_repo/.git` 必须带上，否则 dsh 上重建不出 `c9696a1` / `844bce5`。
（`openpilot-0.10.3` 不必带——已冻结。）

**方式 B：git bundle（干净、可校验、体积小）**

```bat
:: 每个仓单独打（含全部分支/标签）
git -C H:\Openpilot\EasyPilot            bundle create D:\xfer\easypilot.bundle --all
git -C H:\Openpilot\official\openpilot-1.0 bundle create D:\xfer\op-1.0.bundle --all
git -C H:\Openpilot\official\openpilot-1.0\opendbc_repo bundle create D:\xfer\opendbc.bundle --all
```

dsh 上：

```bat
git clone D:\xfer\easypilot.bundle EasyPilot
git clone D:\xfer\op-1.0.bundle openpilot-1.0
git clone D:\xfer\opendbc.bundle opendbc_repo      :: 放到 openpilot-1.0\opendbc_repo
```

bundle 的好处：能 `git bundle verify` 校验完整性，且不带工作区垃圾。
注意 bundle 里**不含未提交的工作区改动**（本机目前只剩 LFS 指针残留，无所谓）。

**方式 C：push 到自己的仓**

只有 `EasyPilot` 能这么干（另两个是官方仓）。本机需要先解决 GitHub 连通（VPN，或给 EasyPilot 配一个 Gitee 远端）：

```bat
git -C H:\Openpilot\EasyPilot remote add gitee https://gitee.com/<你的账号>/EasyPilot.git
git -C H:\Openpilot\EasyPilot push gitee master
```

**但 openpilot-1.0 和 opendbc 的功能改动依然只能靠 A 或 B 带过去。**

### 9.3 dsh 上接手后的三件事

1. `python tools/wire_features.py <1.0树> --check` → 应输出 `wired`
2. `cd EasyPilot && python -m pytest src/features -q` → 应 `94 passed`
3. 若 dsh 能直连 GitHub，把 `.gitmodules` 的 `gh-proxy.com/` 前缀去掉再 `git submodule sync`

### 9.4 迁移时不需要带的东西

- `H:\Openpilot\official\openpilot-0.10.3`（冻结的旧基线）
- `H:\Openpilot\elp-deploy`（0.10.3 时代的部署包，已过时，需按 1.0 重做）
- 各仓的 `__pycache__`、`build/`、`.sconsign*`

