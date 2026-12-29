# EasyPilot

比亚迪唐 DM-i 2021 + comma 3 的自建 openpilot 分支：**基线用官方 openpilot，不受任何分叉干扰**；
BYD 车辆层全明文，车型数据来自社区参考包。

- 基线：**openpilot v0.10.3**（`dfd7a8c8`）+ opendbc `39773a98` + panda `1ffad74f`
- 目标平台：**BYD_TANG_DMI_21**（唐 DM-i 2021），横向扭矩控制 + 纵向可选
- 语言/运行时：Python 3.11–3.12，`pycapnp==2.1.0`，`numpy>=2.0`

> 2026-12-29 起仓库合并为单一开发仓：`H:\Openpilot\EasyPilot` 根目录就是完整可运行的
> openpilot 0.10.3 源码（已 wire）；`epl/` 下是开发资料（本文、docs、tools、design、apps 等）。
> 车机部署仓仍是 `H:\Openpilot\elp-deploy`，只放运行源码。验证与发布流程见
> [`docs/40-仓库合并与发布流程.md`](docs/40-仓库合并与发布流程.md)。

> 官方 opendbc 在 0.10.3 里**完全没有 BYD**（`SafetyModel` 最高到 34），所以本仓库提供的是
> "从零加品牌"的完整接线：车型包 + DBC + safety mode + capnp 枚举 + 品牌注册。

## 现状（v0.1.0）

| 模块 | 内容 | 状态 |
| --- | --- | --- |
| `src/byd-port` | BYD 车辆层 8 文件 + DBC + safety，sunnypilot 方言（历史来源） | ✅ 17 项自检通过 |
| `src/byd-official` | 同上，**官方方言**（剥 `CP_SP`、0.10 安全层写法），自动生成 | ✅ 编译通过 |
| `tools/wire_opendbc.py` | 把 BYD 品牌接进官方 opendbc 检出（幂等，7 处接线） | ✅ 已在 0.10.3 上验证 |
| `tools/port_to_official.py` | 两份方言单一事实源生成器 | ✅ |
| `tools/build_swap.py` | 设备侧"明文包替换加密包"的可回滚安装包 | ✅ 已出包 |
| `tools/dump_byd_constants.py` | 在车上导出加密包常量（权重/参数/真实 safetyParam） | ✅ 待设备执行 |
| 打灯变道 / MADS / NNLC | 官方基线没有，需自研（参考实现见 `docs/10`） | ⏳ 计划中 |
| `design/` | 玻璃 UI 设计体系 + 浏览器预览 | 🚧 预览可用 |

## 目录

```
src/byd-port/          BYD 车辆层（sunnypilot 方言）+ 自检 + 接线脚本
src/byd-official/      官方方言版本（自动生成，勿手改）
tools/                 接线、方言转换、常量导出、换包打包
docs/                  决策记录、基线说明、功能复刻对照
design/                UI 设计 token 与浏览器预览
apps/                  手机端/车机端管理软件（待开发）
```

## 快速开始

```bash
# 1. 纯包自检（不需要 opendbc 检出）
python src/byd-port/verify_port.py

# 2. 生成官方方言版本
python tools/port_to_official.py 0.10

# 3. 接进官方 opendbc 检出（幂等，可重复跑）
python tools/wire_opendbc.py /path/to/opendbc

# 4. 打包"设备侧替换加密包"的可回滚安装包
python tools/build_swap.py
```

接线的 7 处位置、0.10 与 0.11 的 API 差异、每个功能的代价排序，见
[`docs/10-官方基线重构.md`](docs/10-官方基线重构.md)。

## 日志服务

车端上传 + 服务端接收的部署见 [`docs/19-日志上传部署.md`](docs/19-日志上传部署.md)。
服务端自带浏览器管理后台（加/移白名单、吊销 token、清理配额、改密码）：
`https://<主机>:8787/epl/_admin`，**默认 `admin` / `admin123`，登录后请立刻改**。
用法与安全模型见 [`docs/20-管理后台.md`](docs/20-管理后台.md)。

## 硬约束

- 车机 UI 栈是 **Qt5 Widgets**，没有 QtQuick / Qt3D / QtWebEngine
- SoC 是 SDM845，onroad 60 fps 上限，全屏模糊要按毫秒算预算
- 转向限幅只在 `safety/modes/byd.h` 里，**改 UI 永远不要碰这里**
- 安全层不认的请求一律拒绝：宁可不动，不可乱动

## 上游许可

本项目原创部分为 MIT。车辆层接口、安全层框架、DBC 编码等衍生自
[commaai/openpilot](https://github.com/commaai/openpilot)、
[commaai/opendbc](https://github.com/commaai/opendbc)，
以及社区 BYD 适配实现（均 MIT）。详见 [`NOTICE.md`](NOTICE.md)。

## 免责声明

本项目是个人研究项目，不是产品。辅助驾驶功能需要你自己判断、自己负责；
在任何情况下都不要把方向盘交给未经充分验证的代码。请遵守当地法律法规。