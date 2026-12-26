# openpilot 1.0 补丁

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

## 验证

```bash
cd EasyPilot
python tools/check_all.py --tree <1.0 树>    # 期望 20/20
python tools/hud_smoke.py --tree <1.0 树>    # 期望 PASS
python tools/models_ui_smoke.py --tree <1.0 树>  # 期望 PASS
```

`hud_smoke` 会真实加载 `hud_renderer.py` 与 `segmented.py` 跑一帧渲染（桩替换 raylib），
`models_ui_smoke` 会真实加载 `settings/models.py` 与 `epl_models.py` 走一遍面板构造/交互/渲染，
所以补丁应用不全时它们会直接失败，不用等上车。
