# 43 · NNLC 神经网络横向控制与市场

> 2026-12-30。按用户要求：优先使用 sunnypilot 原版 NNLC 逻辑；唐 DM-i 权重内置；其他车型没有内置权重时保持不可用，可从 NNLC 市场下载同车型模型；用户上传的模型可发布到市场，按 openpilot 当前选择的车型指纹区分，其他用户可下载，并提供下载量与点赞量（按唯一设备计数）。

## 1. 范围与总原则

- **不边跑边训练**：设备只加载预置/市场下载的预训练 JSON，推理为纯 numpy MLP。
- **默认关闭**：`EplNnlcEnabled` 默认 false；关闭时 `LatControlTorque` 逐拍与原实现等价。
- **内置唐模型优先**：`opendbc_repo/opendbc/car/byd/nnlc_weights/BYD_TANG_DMI_21.json`；其他车型没有内置文件时 `resolve_active()` 返回空，UI 显示不可用，只能从市场下载同车型模型。
- **安全回退**：缺模型、JSON 校验失败、推理异常、输入非有限值时，NNLC 当拍返回 `None`，继续使用原扭矩 PID 输出；异常会令本进程内 NNLC 自动停用（`enabled = False`），重启/下次上线可恢复。
- **参数读取时机**：`resolve_active` 与 `EplNnlcEnabled` 在 `LatControlTorque` 构造时读取（每次上线重建），开关/切换模型在下次上线生效；UI 有对应文案。

## 2. 设备侧文件与模块

| 文件 | 作用 |
|---|---|
| `epl/src/features/nnlc/epl_nnlc.py` | 纯逻辑：模型校验（18 输入 / 1 输出、层结构、激活）、内置/市场路径解析、市场目录缓存、上传导入目录。 |
| `epl/src/features/nnlc/epl_nnlc_model.py` | `NNTorqueModel`：纯 numpy 前向推理、标准化与 rollout/误差输入构造。 |
| `epl/src/features/nnlc/epl_nnlc_control.py` | `NeuralNetworkLateralControl`：从 sunnypilot NNLC 移植的控制回路（历史队列、摩擦/roll、延迟补偿、独立 PID、输出限幅）。 |
| `epl/src/features/nnlc/epl_nnlc_marketd.py` | 市场守护 `epl_nnlc_marketd`（always_run）：刷新、点赞、下载/切换、发布；`MarketClient` 复用遥测后端地址与设备 token。 |
| `selfdrive/controls/lib/latcontrol_torque.py` | 构造时解析模型；`update()` 启用时接管 `output_torque` 与 `LateralTorqueState` 日志，未启用/失败时走 stock 路径。 |
| `selfdrive/controls/controlsd.py` | 每拍调用 `set_epl_nnlc_context(model_v2, calibrated_pose)`，供 NNLC 使用横向计划与俯仰。 |
| `epl/src/features/ui/models.py` | 模型页新增 NNLC 区块：启用开关、内置/当前状态、发布按钮、市场列表（6 条/页）、点赞、使用；所有操作写 Params 交给守护进程。 |
| `opendbc_repo/opendbc/car/byd/nnlc_weights/BYD_TANG_DMI_21.json` | 唐 DM-i 内置权重（来自用户提供的导出 JSON）。 |

设备目录（默认 `/data/media/0/easypilot/nnlc/`，可用 `EPL_NNLC_ROOT` 覆盖）：

- `catalog.json`：最近一次按当前车型拉取的市场列表缓存；
- `models/<id>.json` + `<id>.meta.json`：已下载/已选市场模型及车型、SHA256 元数据；
- `import/`：用户放入待发布 JSON 的目录；发布成功后移入 `import/.done/`；也可通过同目录/挂载存储放入。

### 2.1 控制接入

- `NeuralNetworkLateralControl` 使用独立 `PIDController`（扭矩空间限幅 `steer_max`），不复用 stock PID 积分；错误、P/I/D、FF、目标横向 jerk 写入 `LateralTorqueState`，不再被 stock 值覆盖。
- 每个 tick 将模型横向加速度与 roll 历史入队；`compute()` 校验 `model_v2` 长度、构造 18 维输入并推理，输出归一化扭矩。
- NNLC 仅替换横向输出；纵向、MADS、弯道增强、车道偏移等原有功能链不变。

## 3. NNLC 市场

### 3.1 后端接口（`epl/server/epl_backend.py`）

- `GET /epl/nnlc/models?car=<CAR_FP>`：公开列表，仅返回该车型；按点赞数、下载数排序；带设备 token 时返回当前设备是否已赞。
- `POST /epl/nnlc/models`：需要设备 token；请求体 `{car, name, description, model}`；服务端校验车型与模型结构（18 输入、1 输出、≤256KB）、计算 SHA256；同车型 + 同 SHA256 幂等返回已有模型（`duplicate=true`）。作者仅保存为「设备 + dongle 后 6 位」，不暴露完整 dongle。
- `GET /epl/nnlc/models/<id>/file`：需要设备 token；下载原始 JSON；按唯一 dongle 记下载量（重复下载不增加）。
- `POST /epl/nnlc/models/<id>/like`：需要设备 token；`{"like": true/false}`（缺省为切换）；按唯一 dongle 记点赞量，重复点赞不增加。
- `DELETE /epl/nnlc/models/<id>`：需要管理员 token；删除模型与元数据。
- 请求体上限 `NNLC_MAX_BODY = 512KB`，超限返回 413；非法车型/ID/模型结构返回 400；未鉴权 401；不存在 404。
- 存储：`<data_dir>/_nnlc/models/<id>.json`、`_nnlc/meta.json`（原子写）；重启后计数与点赞状态保留。

### 3.2 设备守护 `epl_nnlc_marketd`

- 轮询 Params（1s）：`EplNnlcRefresh` 变化→刷新目录；`EplNnlcLikeRequest` 变化→按 `EplNnlcLikeId/Want` 点赞/取消；`EplNnlcRequest` 变化→按 `EplNnlcWant` 切内置或下载/使用市场模型；`EplNnlcUpload` 变化→取 `import/` 最新 JSON 发布到当前车型市场。
- 下载校验：客户端拒绝非法 ID 与 >256KB 响应；`_install_payload` 验证 JSON 结构、写入临时文件、校验目录声明 SHA256、原子替换模型与元数据；失败时写 `EplNnlcError` 并保留原 `EplNnlcActive`。
- 切换 `builtin` 时确认当前车型存在内置模型，否则报错；市场模型缺少本地文件或 SHA256 不匹配时重新下载；下载失败不改当前激活项。
- 网络：默认 `https://119.29.232.132:8787/epl`，可用 `EplLogUploadUrl` 覆盖；证书 `<lib>/ca/root.crt`；token 复用 `EplLogUploadToken`，不存在时向 `/_register` 注册并保存 `EplNnlcToken`。

## 4. UI 行为

- 启用开关：当前车型无内置且无可用市场模型时拒绝启用并把开关复位；有模型时写 `EplNnlcEnabled`。
- 当前状态：显示启用/未启用、当前来源（内置/市场/回退）、市场模型数量；模型文件缺失时显示回退内置。
- 市场列表：只展示 `catalog.json` 中当前车型的模型；星标点赞、主按钮使用/下载/当前、显示作者、赞数、下载数；6 条分页。
- 导入发布：显示 `import/` 中最新 `.json` 文件名；无文件时按钮禁用。

## 5. 参数键

`common/params_keys.h` 新增（均 PERSISTENT）：

`EplNnlcEnabled` BOOL、`EplNnlcActive` STRING、`EplNnlcWant` STRING、`EplNnlcRequest` INT、`EplNnlcRefresh` INT、`EplNnlcLikeRequest` INT、`EplNnlcLikeId` STRING、`EplNnlcLikeWant` STRING、`EplNnlcUpload` INT、`EplNnlcError` STRING、`EplNnlcNotice` STRING、`EplNnlcDownloading` STRING、`EplNnlcProgress` INT、`EplNnlcToken` STRING。

实车首次升级需删除 prebuilt 的 `params_pyx` 重新编译，否则新键可能不可读写。

## 6. 验证

- `epl/src/features/nnlc/test_nnlc.py`：校验逻辑、内置/市场路径、缓存、上传文件选择、运行树路径层级。
- `test_nnlc_control.py`：用桩依赖跑内置唐模型一拍推理，验证 18 维输入/输出有限、限幅、缺模型/坏 modelV2/禁用回退。
- `test_nnlc_marketd.py`：刷新、下载校验切换、SHA 失败回退、点赞、发布移动 `.done`、错误处理。
- `epl/server/test_nnlc_market.py`：注册、上传幂等、公开列表、按车型过滤、唯一设备下载/点赞计数、管理删除、鉴权与 413。
- `epl/tools/models_ui_smoke.py`：NNLC 面板构造、内置解析、市场列表、启用开关、点赞、切换、文件缺失回退、发布按钮。
- `epl/design/preview/index.html`：模型分页与 NNLC 区间自检通过；新增 `shots/settings-models-nnlc.png`。
- `epl/tools/check_all.py`：当前两树均 **54/54 全部通过**（含行程新测试；NNLC 导入当轮为 51/51）。

## 7. 待确认 / 实车验证

- 服务端部署未做：需把新版 `epl_backend.py` 部署到 `119.29.232.132` 并重启 `epl-log` 才会出现 `/nnlc/*` 路由；部署与远端推送需用户确认。
- 实车验证：唐 DM-i 启用后确认输出平顺/不抢方向、限幅与回退正常；无内置车型确认 UI 显示不可用、市场下载后可启用；至少验证一次市场发布、下载、点赞与计数幂等。
- 安全提示：市场模型由用户上传，服务端只校验结构与大小，不含驾驶质量审核；首次使用新模型应在安全路段低速验证，异常可关闭开关或切回内置。
