# EasyPilot

比亚迪唐 DM-i 2021 + comma 3（分体版）的自建 openpilot 分支：**车控全明文**、**UI 重做**、**配套远控与导航控车**。

大本营：`H:\Openpilot\EasyPilot`

---

## 目录

| 路径 | 放什么 | 状态 |
|---|---|---|
| `src/byd-port/` | BYD 车辆层 + safety + DBC + 接线脚本（全明文，已验证 26 项） | ✅ 可用 |
| `design/` | 设计 token、组件规范、预览 | 🚧 进行中 |
| `docs/` | 决策记录、基线说明、方案设计、路线图 | ✅ 本次产出 |
| `apps/` | 手机端 / 车机端管理软件 | ⏳ 待开发 |
| `tools/` | 抓包、校验、部署脚本 | 🚧 逐步补 |

---

## 三条主线（互不阻塞）

```
① 车控     src/byd-port  →  横向先跑通（G0-G5 验证门）
② 界面     design + UI    →  毛玻璃设计体系，行车页 + 设置页
③ 配套     apps + navd    →  流畅远控、导航控车
```

UI 与车控是**不同进程**，改界面不会碰 safety；唯一共享的约束是帧率预算。

---

## 快速开始

```bash
cd src/byd-port
python verify_port.py                                   # 纯包自检 17 项
python verify_port.py --ref <opendbc>                   # + safety API 符号核对
python apply.py --opendbc <opendbc 检出目录>             # 打接线补丁
python verify_port.py --opendbc <opendbc 检出目录>       # 接线核对 26 项
```

详见 `src/byd-port/README.md` 与 `docs/01-基线说明.md`。

---

## 现在要先定的两件事

1. **基线**：继续 sunnypilot 2025.002，还是切官方 openpilot v0.10.1（见 `docs/00-决策记录.md` ADR-001）
2. **UI 范围**：先做行车页还是先做设置页（见 `docs/05-路线图.md`）

---

## 硬约束（写在最前面，免得后面返工）

- 车机 UI 栈是 **Qt5 Widgets**，没有 QtQuick / Qt3D / QtWebEngine → three.js 只能跑在客户端
- SoC 是 SDM845，onroad 60fps 上限，任何全屏模糊 pass 都要按毫秒算预算
- 转向指令的安全限幅在 `safety/modes/byd.h`，**改 UI 永远不要碰这里**