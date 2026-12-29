# tools/

脚本放这里。原则：**每个脚本都能单独跑、只读优先、出错要说人话**。

## 主线（v0.1.0）

| 脚本 | 作用 | 是否改文件 |
| --- | --- | --- |
| `port_to_official.py [0.10\|0.11]` | 从 `src/byd-port`（单一事实源）生成官方方言的 `src/byd-official` | 写 `src/byd-official/` |
| `wire_opendbc.py <opendbc>` | 把 BYD 品牌接进官方 opendbc 检出：车型包 + DBC + safety mode + `SAFETY_BYD` + 注册表 + `values.py` 并集 + `car.capnp` 枚举 + 扭矩表（幂等） | ⚠ 改目标检出 |
| `wire_features.py <openpilot> [--check]` | 校验/补齐根树接线（当前默认对 EasyPilot 根或 `elp-deploy` 运行 `--check`）：拷模块 + 给 `desire_helper.py` 加 `auto_start` 入口 + 注册参数键（幂等，`--check` 只报状态） | ⚠ 改目标检出 |
| `build_swap.py` | 打「设备侧明文包替换加密包」的可回滚安装包 → `dist/byd-swap/` | 写 `dist/` |
| `dump_byd_constants.py` | 在车上导出加密包常量（`lateral_weights`、平台集合、控制器增益、当前 `CarParams`） | 只读 |

## 车控自检（在 `src/byd-port/`）

| 脚本 | 作用 |
| --- | --- |
| `verify_port.py` | 纯包自检 17 项；加 `--opendbc <dir>` 可核对安全层符号 |
| `apply.py` | 给 sunnypilot 方言的 opendbc 打接线补丁（历史路径，保留） |

## 发布

| 脚本 | 作用 |
| --- | --- |
| `check_all.py [--tree PATH]` | 一键跑本地全量检查（默认以 EasyPilot 根为运行树，43 项） |
| `release_deploy.py [--apply] [--delete]` | 把 EasyPilot 运行源码同步到 `elp-deploy` 部署仓（默认演练，跳过 `epl/`） |
| `gh_device_login.py start\|poll` | 无 TTY 环境下的 GitHub 设备流登录（把令牌交给 `gh`） |
| `gh_publish.py [--name Foo] [--public]` | 建仓 + 推 `main` + 推标签（幂等） |

## 设计

| 脚本 | 作用 |
| --- | --- |
| `gen_preview.py` | `design/design_tokens.json` → `design/preview/index.html` |
| `normalize_lf.py` | 统一行尾 |

## 诊断（`_` 前缀，一次性探针，留着是为了让结论可复现）

| 脚本 | 回答什么问题 |
| --- | --- |
| `_scan_enc.py` | 一棵 openpilot 树里哪些 `.py` 被 pyarmor 加密 |
| `_cmp_api.py` | 两套 opendbc 的 API 文件是否同代 |
| `_byd_refs.py` | 全树哪些地方引用 BYD 包、引了什么符号 |
| `_elfinfo.py` | 判断运行时 `.so` 的目标架构/glibc 版本 |

## 约定

- Python 3.11+，不引重依赖（numpy 之外尽量标准库）。
- 所有脚本 `--help` 要说清参数与副作用。
- 涉及写设备的脚本必须在 docstring 顶部标 **⚠ 会改动车机**。