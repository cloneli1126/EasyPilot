# src/features/

EasyPilot 自己的功能模块（不是从别家抄的代码，是照着行为自己写的实现）。

规矩：

- **纯逻辑优先**：能脱离 openpilot 运行的决策逻辑不要 import `cereal` / `capnp`，
  这样开发机上 `python test_xxx.py` 就能验，不用起 scons、不用等设备。
- **默认关闭**：功能由 `Params` 开关，缺省值必须是"不改变官方行为"。
- **接入靠脚本**：往 openpilot 树里落文件/打补丁统一由 `tools/wire_features.py` 做，
  幂等、可 `--check`，不手工改树。

| 模块 | 干了什么 | 文档 |
| --- | --- | --- |
| `auto_lane_change/` | 打灯自动变道：延时触发 + 盲区门 + 驾驶员否决 + 一次打灯一次变道 | `docs/11-打灯自动变道.md` |
| `mads/` | MADS 内核 + 0.10.3 桥接（纵向没接管时横向独立工作），默认关闭 | `docs/13-MADS内核.md` |

每个模块目录里至少有：

- `xxx.py` —— 实现
- `test_xxx.py` —— 纯逻辑单测（无第三方依赖）
- 视情况再加 `test_*_integration.py` —— 用 stub 加载**打过补丁的**上游文件跑真状态机