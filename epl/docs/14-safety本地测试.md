# 14 · BYD safety 本地测试（以及它抓到的真实缺陷）

`safety/modes/byd.h` 是唯一决定"车能不能动方向盘"的代码。在跑通它之前，
"能编译"和"能接管"是两件毫无关系的事。这一篇记录怎么在没有 scons、没有 cffi、
没有 pytest、没有 capnp 的机器上把 BYD 固件逻辑真正跑起来，以及第一次跑就抓到的缺陷。

## 1. 为什么不用官方那套

上游 `opendbc/safety/tests/` 的用法是：scons 编出 `libsafety.so`，再由
`libsafety_py.py`（cffi）+ `common.py` + pytest 驱动，测试文件还要 import
`opendbc.car` 的 capnp 结构体。我们的环境是 WSL + Python 3.10，没有 scons 和 cffi，
为跑 13 个用例装一整条 Python 3.11 工具链不划算。

实际只需要两件事：

1. 把整个 safety 树编成共享库；
2. 用 `ctypes`（标准库）直接调 `safety_rx_hook` / `safety_tx_hook` / `set_safety_hooks`。

```bash
# 在 opendbc 仓库根目录执行
gcc -shared -fPIC -std=gnu11 -nostdlib -fno-builtin -Wall -Wextra \
    -Wno-pointer-to-int-cast -Wno-unused-parameter -O0 -g -DALLOW_DEBUG \
    -I. -Iopendbc/safety \
    -o opendbc/safety/tests/libsafety/libsafety.so \
    opendbc/safety/tests/libsafety/safety.c
```

`-nostdlib` 是上游的设定（固件里没有 libc），`safety.c` 自己补了 `microsecond_timer_get`
等桩函数，所以链接不会缺符号。

跑测试：

```bash
python3 src/byd-port/tests/test_byd_safety.py --so <libsafety.so 路径> -v
```

只用标准库，Windows 侧的 CPython 也能跑（只要 `--so` 指到 WSL 编出来的 .so 就不行，
.elf/.so 需要 Linux 加载器，所以在 WSL 里跑）。

## 2. 三个坑，踩完才通

### 2.1 `CANPacket_t` 的位域布局不是"看起来那样"

```c
typedef struct {
  unsigned char fd : 1;
  unsigned char bus : 3;
  unsigned char data_len_code : 4;
  unsigned char rejected : 1;
  unsigned char returned : 1;
  unsigned char extended : 1;
  unsigned int addr : 29;
  unsigned char checksum;
  unsigned char data[64];
} __attribute__((packed, aligned(4))) CANPacket_t;
```

按直观理解会排成"byte0 = fd/bus/dlc，byte1 = rejected/returned/extended，byte2..5 = addr"，
但 GCC 在 `packed` 下把这 11 个 1/3/4/1/1/1 位连成一段连续位流，`addr` 直接从 **bit 11**
开始：

```
bits 0..10  : fd:1 bus:3 data_len_code:4 rejected:1 returned:1 extended:1
bits 11..39 : addr:29
byte 5      : checksum
bytes 6..69 : data[64]        (sizeof == 72，含 aligned(4) 的尾部填充)
```

用 ctypes 的位域拼这个结构不可靠，所以测试里按上面的位流手工打包（`make_pkt()`）。
当初用"直观"布局时，C 侧读到的 `addr` 是 0x6840 而不是 0x342 —— 现象是所有帧都
"不认识"，但 `safety_rx_hook` 依然返回 true，非常有迷惑性。（验证方法：写个十行 C 程序
`memcpy` 同样字节进去打印 `addr`，比猜快得多。）

### 2.2 时间必须自己走

`steer_torque_cmd_checks` 里除了逐帧速率限制，还有一条实时速率限制：

```c
violation |= rt_torque_rate_limit_check(desired_torque, rt_torque_last, limits.max_rt_delta);
uint32_t ts_elapsed = safety_get_ts_elapsed(ts, ts_torque_check_last);
if (ts_elapsed > MAX_RT_INTERVAL) { rt_torque_last = desired_torque; ... }
```

桩 `microsecond_timer_get()` 返回的是 `libsafety` 里的静态变量 `timer_cnt`，只有调
`set_timer(t)` 才会变。不推进时间 → `rt_torque_last` 永远是 0 → 任何 |torque| > 113
（BYD 的 `max_rt_delta`）都被判违规。测试里 `tick()` 每帧推进 1 s。

### 2.3 实测扭矩必须跟着设

BYD 走 `TorqueMotorLimited` 分支，即 `dist_to_meas_check(..., max_torque_error = 80)`：
请求值与 EPS 实测值差超过 80 就违规。只 `set_desired_torque_last()` 而不
`set_torque_meas()`，会得到"明明是合法扭矩却被拒"的假失败。`arm(t)` 把
`desired_torque_last`、`rt_torque_last`、`torque_driver`、`torque_meas` 一起对齐。

## 3. 第一次跑就抓到的缺陷：缺 `ignore_quality_flag`

`declarations.h` 里 `CanMsg.ignore_quality_flag` **默认是 false**，而 0.10.x 的
`rx_msg_safety_check()` 是这样写的：

```c
if ((safety_hooks->get_quality_flag_valid != NULL) && !...ignore_quality_flag) {
  ...status.valid_quality_flag = safety_hooks->get_quality_flag_valid(msg);
} else {
  ...status.valid_quality_flag = ...ignore_quality_flag;   // ← 没有 hook 时
}
return is_msg_valid(cfg->rx_checks, index);                // invalid 会顺手把 controls_allowed 清零
```

BYD 没有质量位 hook（也没有任何 BYD 报文带质量位），而移植过来的 `byd_rx_checks`
只写了 `.ignore_checksum` / `.ignore_counter` —— 于是**每一帧 BYD 报文都被判无效**，
`controls_allowed` 被钉死在 false。

后果不是"报错"，而是最难查的那种：车能识别、UI 能显示、`openpilot` 一切正常，但
**油门/方向盘永远不接管**。而且 `safety_rx_hook()` 对未知地址返回 true、对无效帧
返回 false，两者在日志里都不显眼。

修复：四条 rx 条目全部补 `.ignore_quality_flag = true`（全树其他品牌都是这么写的，
`body/honda/hyundai/toyota/...` 无一例外）。修复后 `get_gas_pressed_prev()`、
`pcm_cruise_check` → `controls_allowed` 立刻正常。

顺带确认了 `byd_fwd_hook` 的坑：`safety_fwd_hook()` 的返回值是"目标总线号"，
**丢帧返回 -1**，不是 bool。测试助手 `fwd_blocked()` 用 `== -1` 判定。

## 4. MADS：让横向脱离 AccState（param 位 0x20）

默认行为一个字节都没动：`AccState` 不是 3/5 → 横向为 0。置位 `BYD_PARAM_MADS_LAT_ONLY`
（= `BydSafetyFlags.MADS_LAT_ONLY` = 0x20）之后：

```c
const bool lat_allowed = controls_allowed || (byd_mads_lat_only && steer_req);
tx = !byd_steer_checks(desired_torque, steer_req, lat_allowed);
```

也就是说，**`steer_req`（LKAS_Active 或 EPS 回的 CruiseActivated）本身成为使能信号**；
限幅、16/帧速率、`max_torque_error`、白名单、转发屏蔽全部照旧。没有扭矩的帧依然免费放行，
所以打开后也不会出现"零扭矩被拒"这种奇怪状态。

为什么不用"从 0x32E 借一位当请求标志"：那要在原车 ACC 正用着同一帧时改它的内容，而且
等于自己给自己发许可。safety param 是 panda 本来就有的、只有 openpilot 能写的配置通道，
语义干净，出问题时一键回退（参数置 0 + 重新上电）。

实现上有个刻意的妥协：`steer_torque_cmd_checks()` 从全局读 `controls_allowed`，改它的签名
会让整棵树的其他品牌一起动，所以 `byd_steer_checks()` 只在这一次调用期间把该全局换成
算好的 `lat_allowed`，调用结束立刻还原。检查逻辑仍然 100% 由上游函数执行。

**生效时机**：param 由 `selfdrive/car/card.py` 在启动时按 `MadsLatOnly` 参数叠加到
`CP.safetyConfigs[0].safetyParam`，panda 只在初始化时读一次 —— 所以改这个参数要等
下一次上电/新行程，不是立刻生效。`controlsd` 侧的 `require_long` 跟着同一个参数走，
两边不会各说各话。

对应用例（`test_byd_safety.py`）：`test_mads_param_off_keeps_stock_rule`、
`test_mads_allows_torque_without_acc`、`test_mads_still_requires_steer_req`、
`test_mads_still_rate_limited`、`test_mads_still_max_torque_limited`。

## 5. 当前覆盖（18 个用例，全绿）

| 用例 | 守住什么 |
| --- | --- |
| `test_mode_registers` | `SAFETY_BYD = 35` 注册成功、param 回读 |
| `test_pedal_decoding` | 0x342 油门/刹车位解码 |
| `test_speed_decoding` | 0x121 车速解码（决定 `vehicle_moving`） |
| `test_controls_allowed_follows_acc_state` | `AccState` 3/5 → `controls_allowed`，0 → 清零 |
| `test_zero_torque_always_allowed` | 0 扭矩永不受罚（松手不抖） |
| `test_torque_without_steer_req_rejected` | 有扭矩无 `LKAS_Active` → 拒 |
| `test_torque_with_steer_req_allowed` | 有 `LKAS_Active` → 放 |
| `test_eps_cruise_activated_counts_as_steer_req` | BYD 特性：EPS 回 `CruiseActivated` 也算 steer_req |
| `test_torque_over_max_rejected` | `max_torque = 300` 上限 |
| `test_rate_limit_rejected` | `max_rate_up = 16`/帧，跳变被拒、斜坡放行 |
| `test_torque_rejected_when_controls_not_allowed` | ACC 未激活时扭矩为 0，否则拒 —— **就是 MADS 的卡点** |
| `test_non_whitelisted_message_rejected` | 白名单外报文不发 |
| `test_fwd_blocks_stock_lkas_and_acc` | 原车 0x316/0x32E 不再从 MPC 转到 ESC，其他照转 |

`test_torque_rejected_when_controls_not_allowed` 现在是**红的期望值**：它把"MADS 想做的
事"写成了可执行的反例。等改 `controls_allowed` 语义时，这条用例的期望要跟着改成
"参数位打开后允许"，改一行就能验证，不必上实车。

## 6. 必须用实车/台架才能确认的部分（测试测不出来）

- `max_torque = 300`、`driver_torque_allowance = 68`、`max_torque_error = 80` 全部沿用汉 DM 的
  标定值（`byd.h` 里的 TODO）。唐 DM-i 的 EPS 真实限幅需要台架打扭矩看 `MainTorque` 回读。
- `byd_eps_cruiseactivated` 在真车上是否会因为"ACC 关、LKAS 开"而置位，决定 steer_req 的
  第二判据是否成立。
- ~~0x418 盲区报文在两总线上的分布~~：2026-12-26 实车（C3）确认 0x418 约 40 Hz 存在，
  `src=0` 与 `src=130`（总线 2 回环）各一半，双总线订阅取 OR 覆盖两路；信号值 2/3 按
  `!= 0` 处理与上游 opendbc 一致（fail-safe）。**仍待核对**：唐 DM-i 的位号是否就是
  `LEFT 9|2 / RIGHT 11|2 / APPROACH 17|1`（已抓到的样本帧是无车基线，解出全 0），
  用 `oncar/oncar_bsd_corr.py` 做位相关性确认。

## 7. 相关脚本

| 脚本 | 作用 |
| --- | --- |
| `src/byd-port/tests/test_byd_safety.py` | 本篇的测试本体（ctypes，标准库） |
| `tools/port_to_official.py` | `src/byd-port` → `src/byd-official`（0.10 方言，含 `declarations.h` 头名） |
| `tools/wire_opendbc.py` | 把 `src/byd-official/files` 装进 opendbc 树（幂等） |
| `src/byd-port/verify_port.py` | 包级自检 17 项（含"包内无二进制"） |

改了 `byd.h` 之后的正确顺序：`port_to_official.py` → `wire_opendbc.py <树>` → 重编
`libsafety.so` → 跑测试 → `verify_port.py`。直接用 `copy` 覆盖官方树会漏掉 0.10 方言的
头文件改名（`safety_declarations.h` → `declarations.h`），编译直接失败。
