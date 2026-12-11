# tools/

脚本放这里。原则：**每个脚本都能单独跑、只读优先、出错要说人话**。

---

## 已有

| 脚本 | 位置 | 作用 |
|---|---|---|
| `verify_port.py` | `src/byd-port/` | 车控包离线自检（17/26 项） |
| `apply.py` | `src/byd-port/` | 打接线补丁（幂等，锚点校验） |

## 规划

| 脚本 | 作用 | 阶段 |
|---|---|---|
| `dump_can.py` | 车载 CAN 抓包（基于根目录 `byd_can_dump.py` 改造） | S2 |
| `check_fingerprint.py` | 抓包 → 对比 `BYD_TANG_DMI_21` 指纹 | S2 |
| `gen_qss.py` | `design_tokens.json` → QSS + C++ 常量 | S1 |
| `gen_preview.py` | token → `design/preview/index.html` | S1 |
| `ui_perf.py` | 解析 UI 打点，出帧率报告 | S2 |
| `deploy.sh` | 打包 → scp 到车机 → 重启 ui | S2 |
| `nav_sim.py` | 模拟 navState，离线测 navd | S5 |

---

## 约定

- 用 Python 3.11+，不引重依赖（numpy 之外尽量标准库）。
- 所有脚本 `--help` 要说清参数与副作用。
- 涉及写设备的脚本必须在 docstring 顶部标 **⚠ 会改动车机**。