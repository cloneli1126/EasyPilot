# openpilot 1.0 补丁

> **2026-12-27：1.0 树暂停开发，以下补丁仅作历史参考；当前主线是 0.10.3 实车树。**

这些补丁针对 `official/openpilot-1.0` 树里的**官方文件**。EasyPilot 不整文件替换，
只做最小改动，这样上游更新时冲突面最小。

| 补丁 | 内容 |
|---|---|
| `0001-hud-speed-ring.patch` | `hud_renderer` 速度表换成右下角环形表；新增 `speed_ring.py` / `glass_panel.py` |
| `0002-list-view-segmented.patch` | `list_view.MultipleButtonAction` 渲染改成胶囊分段；新增 `segmented.py` |
| `0003-scroller-groups.patch` | `Scroller` 分组玻璃卡片（`group_breaks` / `group_gap`，布局抽成 `layout_rows`）；toggles 面板分三组 |
| `0004-settings-logo.patch` | `settings.py` 侧栏加豹子头 logo（`images/epl_mark.png`），关闭按钮/导航下移、导航行高 110→96 |
| `0005-settings-sidebar.patch` | 侧栏品牌文字（EasyPilot / BYD TANG DM-i）+ 底部版本 footer（版本/分支/safety）+ 选中高亮与文字对比度微调，导航行高 96→88 |
| `0006-settings-nav-icons.patch` | 侧栏导航图标（`icons/epl_nav_*.png`，选中 accent-info #4DA3FF）+ 文字改左对齐（65→56） |
| `0007-models.patch` | 模型选择器：Models 面板（`settings/models.py`、`PanelType.MODELS=7`、`NAV_BTN_HEIGHT` 88→76）、`modeld` 按 `EplModelActive` 加载自定义模型（`helpers.py`/`modeld.py`）、`epl_model_managerd` 守护进程、`EplModel*` 参数、新增 `epl_models.py` / `epl_model_manager.py` / `epl_model_managerd.py` / `icons/epl_nav_models.png` |
| `0008-speed-limit-badge.patch` | 限速圆标：`hud_renderer` 速度环右上角画 `SpeedLimitBadge`（读 `EplSpeedLimit`），`speed_ring.py` 加 `SpeedLimitBadge` / `speed_limit_display` / `speed_limit_badge_geometry`，`params_keys.h` 注册 `EplSpeedLimit`。**注意**：数据源（`byd/carstate.py` 解析 `ACC_MPC_STATE` 限速牌识别 + `byd/speed_limit.py`）在 `opendbc_repo` 里单独提交（`ec33909`），不在本补丁内 |
| `0009-calib.patch` | 原地标定：`epl_calib.py`（步骤表 + 状态机 + 采样分析）、`epl_calibd.py`（守护进程）、`epl_calib_page.py`（手机提示页）；采集器 `_sync_calib` 镜像 + `/calib/`、`/calib/state` 路由；`assist.py` 四行标定 UI；`params_keys.h` 注册 `EplCalib*`；`process_config.py` 挂 `epl_calibd`（always_run）。**注意**：依赖 0008 之前的采集器提交（`/calib/state` 读 `epl_calibd` 写的 live.json） |
| `0010-visual-settings.patch` | 视觉设置 P0：新增 `epl_visual_settings.py` / `visuals.py` / `icons/epl_nav_visuals.png`，侧栏加「Visuals」并调整 9 项导航行高；HUD 转向灯/隐藏车速/真实速度/开发人员 UI/盲点警示/静止计时/前车起步提醒/校准进度；`model_renderer` 追踪车辆下方数据与彩虹车道线；模型缓存清理（`epl_models.py` 统计/清理、`epl_model_manager.py` 处理 `EplModelClearCache`、Models 页显示与按钮）；`selfdrived` 屏蔽 GPS 无信号提示；`loggerd.h` 高清录像码率×2（需重编 loggerd 并重启生效）；`params_keys.h` 注册 `EplShow*` / `EplHideSpeed` / `EplLead*` / `EplDevUiPos` / `EplBlindspotWarning` / `EplRainbowMode` / `EplStandstillTimer` / `EplDisableNoGpsAlert` / `EplHighQualityVideo` / `EplModelClearCache` |
| `0011-alc-enhance.patch` | ALC P1-1：`auto_lane_change.py` 新增道路边缘检测 / 盲区清空等待 / 打灯暂停横向互斥策略；`desire_helper.py` 加可选 `road_edges` 参数，`modeld.py` 传入 `modelV2.roadEdges`；`controlsd.py` 接入 `EplPauseLatOnBlinker`；`assist.py` 辅助面板新增三行；`params_keys.h` 注册 `AutoLaneChangeRoadEdgeCheck` / `AutoLaneChangeBlindspotWaitMs` / `EplPauseLatOnBlinker` |
| `0012-mads-main-uem.patch` | MADS P1-2：`mads.py` 状态机新增 `unified`（UEM 巡航取消忽略）与 `manual_disable`（硬退出）；`mads_bridge.py` 接入 `cruise_available`、Main 巡航上升/下降沿、UEM 跨 ACC cancel 保持与 Main 下降沿手动退出；`controlsd.py` 每 100 帧读取 5 个 MADS 参数并写入桥；`assist.py` 辅助面板新增「巡航 Main 键开关」「统一激活模式 (UEM)」两行；`params_keys.h` 注册 `MadsMainCruiseAllowed` / `MadsUnifiedEngagementMode`（默认均 False） |

补丁都包含新增文件，所以 `git am` 之后组件源码就位。

## 重放

树被重置或重建时，按顺序应用：

```bash
cd <1.0 树>
git am < EasyPilot/tools/patches/0001-hud-speed-ring.patch
git am < EasyPilot/tools/patches/0002-list-view-segmented.patch
```

补丁基线是 v1.0（`8773a6b`）之后、EasyPilot 自己的本地提交序列。
如果上游已合入我们的改动，`git am` 会报冲突——这时以树里的实际代码为准，别再硬应用。
补丁不包含 `opendbc_repo` 子模块指针（`git am` 重放会跳过它）；opendbc 侧的改动在
`opendbc_repo` 仓库自己的提交里（如 `ec33909` 限速解析），重放后按需 cherry-pick。

## 验证

```bash
cd EasyPilot
python tools/check_all.py --tree <1.0 树>    # 期望 27/27
python tools/hud_smoke.py --tree <1.0 树>    # 期望 PASS
python tools/visuals_ui_smoke.py --tree <1.0 树>  # 期望 PASS
python tools/assist_ui_smoke.py --tree <1.0 树>   # 期望 SMOKE-OK
python tools/models_ui_smoke.py --tree <1.0 树>  # 期望 PASS
```

`hud_smoke` 会真实加载 `hud_renderer.py` 与 `segmented.py` 跑一帧渲染（桩替换 raylib），
`models_ui_smoke` 会真实加载 `settings/models.py` 与 `epl_models.py` 走一遍面板构造/交互/渲染，
所以补丁应用不全时它们会直接失败，不用等上车。
