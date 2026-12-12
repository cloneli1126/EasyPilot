# 上游来源与许可

本仓库原创部分为 MIT（见 `LICENSE`）。以下上游代码/数据的许可为 MIT，使用与再分发均需保留
其版权声明：

| 上游 | 用途 | 许可 |
| --- | --- | --- |
| [commaai/openpilot](https://github.com/commaai/openpilot) | 基线（v0.10.3 / `dfd7a8c8`）、车辆接口框架、CAPNP 定义 | MIT |
| [commaai/opendbc](https://github.com/commaai/opendbc) | `opendbc/car` 品牌框架、`safety/` 安全层框架、`PlatformConfig` API | MIT |
| [commaai/panda](https://github.com/commaai/panda) | 安全层宿主、`CANPacket_t`、固件构建 | MIT |
| [sunnypilot](https://github.com/sunnypilot/sunnypilot) | 功能实现思路参考（MADS / 打灯变道 / NNLC 的算法与状态机） | MIT |
| 社区 BYD 适配包（`BYD注入包_byd_inject`、`op-newcar`） | BYD 唐族车型数据、报文定义、DBC、指纹 | MIT |

## 说明

- `src/byd-port/` 与 `src/byd-official/` 中的车辆层是对社区 BYD 适配实现的整理与修复
  （按键消抖、踏板单位、softstart 复位、radarUnavailable 等），不是从加密二进制反编译所得。
- `tools/*` 中的设备常量导出脚本只在车主本人车辆上、以只读方式运行。
- 本项目不包含任何来自 sunnypilot/`sunnypilot_chn` 构建产物的加密二进制内容。