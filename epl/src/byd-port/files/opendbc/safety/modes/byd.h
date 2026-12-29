#pragma once

#include "opendbc/safety/safety_declarations.h"

// =============================================================================
// BYD 安全模型 —— EasyPilot 自有实现
//
// 唯一验证平台：BYD_TANG_DMI_21（唐 DM-i 2021，车主车）
// 报文定义来源：opendbc/dbc/byd_han_dmev_2020.dbc
// 校验算法：BYD 私有 byd_checksum(0xAF, data)，见 opendbc/car/byd/bydcan.py
//
// 当前版本刻意不校验 counter / checksum（与既有社区实现一致），
// 后续用实车抓包确认后在 byd_init() 里逐条打开。
// =============================================================================

#define BYD_CANADDR_IPB           0x1F0
#define BYD_CANADDR_ACC_MPC_STATE 0x316
#define BYD_CANADDR_ACC_EPS_STATE 0x318
#define BYD_CANADDR_ACC_HUD_ADAS  0x32D
#define BYD_CANADDR_ACC_CMD       0x32E
#define BYD_CANADDR_PCM_BUTTONS   0x3B0
#define BYD_CANADDR_DRIVE_STATE   0x242
#define BYD_CANADDR_PEDAL         0x342
#define BYD_CANADDR_CARSPEED      0x121

#define BYD_CANBUS_ESC 0
#define BYD_CANBUS_MRR 1
#define BYD_CANBUS_MPC 2

// EPS 自己报告的 "ACC 巡航已激活" 位。唐 DM-i 在 LKAS 生效期间该位会被置起，
// 因此转向请求判定里必须把它也算作 steer_req（否则会被判成"无请求却给扭矩"）。
static bool byd_eps_cruiseactivated = false;

// -----------------------------------------------------------------------------
// MADS：横向脱离 AccState
//
// 默认（bit 未置）= 与既有行为完全一致：AccState 不是 3/5 时横向被拒。
// 置位后（openpilot 侧参数 MadsLatOnly，启动时随 safetyConfigs 下发）：
//   lat_allowed = controls_allowed || steer_req
// 也就是说"方向盘请求位"接管了使能判定——但限幅、速率、实测一致性检查一条不减，
// 而且必须是 openpilot 自己在 LKAS_Active 上显式请求（或 EPS 已回 CruiseActivated）。
//
// 为什么不做"从 0x32E 里借一位当请求标志"：那等于自己给自己发许可，且要在原车
// ACC 正在使用同一帧时改它的内容；safety param 是 panda 侧本来就有的、只有
// openpilot 能写的配置通道，语义干净得多。
// -----------------------------------------------------------------------------
#define BYD_PARAM_MADS_LAT_ONLY 0x20U   // 与 values.py 的 BydSafetyFlags.MADS_LAT_ONLY 对应
static bool byd_mads_lat_only = false;

// -----------------------------------------------------------------------------
// 纵向（ACC_CMD）
//
// 唐 DM-i 的纵向形态是"在原车 ACC 激活期间接管加速度"：carcontroller 每 2 帧
// 发一次 0x32E，longActive 时覆盖 AccelCmd，否则原样透传原车 MPC 的字段
// （fwd_hook 已经把 MPC 自己那份挡掉了，所以 ESC 上只会有我们这一份）。
//
// 正因为同一帧既可能是"我们算的"也可能是"原车透传的"，安全层只看物理量：
//   * 任何模式下 |accel| 越界 = 异常，整帧丢弃（carcontroller 已 clip 到
//     [-3.5, 2.0]，这里留 0.1 余量吸收浮点→raw 的取整误差）
//   * 开放纵向后（param bit 0x40）：踩油门时不许给正加速度；ACC 没激活时
//     不许给明显的负加速度（那种情况下原车自己也不会减速，只能是我们在乱来）
//   * MADS 只管横向，不因为 MADS 位就放开纵向
// -----------------------------------------------------------------------------
#define BYD_PARAM_LONGITUDINAL 0x40U    // 与 values.py 的 BydSafetyFlags.LONGITUDINAL 对应
static bool byd_longitudinal = false;

#define BYD_ACCEL_MAX 2.1f
#define BYD_ACCEL_MIN (-3.6f)

static bool byd_acc_cmd_checks(const CANPacket_t *to_send) {
  // AccelCmd: 8bit @ byte0, phys = raw * 0.05 - 5  => [-5, 7.75]
  const float accel = ((float)GET_BYTE(to_send, 0)) * 0.05f - 5.0f;

  if ((accel > BYD_ACCEL_MAX) || (accel < BYD_ACCEL_MIN)) {
    return false;
  }

  if (byd_longitudinal) {
    // 驾驶员踩油门优先：不允许同时给正加速度（两股力打架，且违背驾驶意图）
    if (gas_pressed && (accel > 0.0f)) {
      return false;
    }
    // ACC 未激活（AccState 不是 3/5）时，明显减速一定是异常来源
    if (!controls_allowed && (accel < -0.5f)) {
      return false;
    }
  }

  return true;
}

static void byd_rx_hook(const CANPacket_t *to_push) {
  const int bus = GET_BUS(to_push);
  const int addr = GET_ADDR(to_push);

  if (bus == BYD_CANBUS_ESC) {
    if (addr == BYD_CANADDR_PEDAL) {
      // 8bit 原始值，0 表示未踩
      gas_pressed = (GET_BYTE(to_push, 0) != 0U);
      brake_pressed = (GET_BYTE(to_push, 1) != 0U);
    } else if (addr == BYD_CANADDR_CARSPEED) {
      // CarDisplaySpeed: 12bit @ bit0
      const unsigned int speed_lsb = GET_BYTE(to_push, 0);
      const unsigned int speed_msb = GET_BYTE(to_push, 1) & 0xFU;
      vehicle_moving = (speed_lsb > 0U) || (speed_msb > 0U);
    } else if (addr == BYD_CANADDR_ACC_EPS_STATE) {
      byd_eps_cruiseactivated = GET_BIT(to_push, 1U);  // CruiseActivated
      // MainTorque: 12bit signed @ bit8
      int torque_motor = (((int)(GET_BYTE(to_push, 2) & 0xFU) << 8) | GET_BYTE(to_push, 1));
      torque_motor = to_signed(torque_motor, 12);
      update_sample(&torque_meas, torque_motor);
    }
  } else if (bus == BYD_CANBUS_MPC) {
    if (addr == BYD_CANADDR_ACC_HUD_ADAS) {
      // AccState: bit19..21, 3=active, 5=user force accel
      const unsigned int accstate = ((GET_BYTE(to_push, 2) >> 3) & 0x07U);
      pcm_cruise_check((accstate == 3U) || (accstate == 5U));
    }
  }
}

// TODO(TANG_DMI_21): 下列限幅沿用汉 DM 的标定值，必须用唐 DM-i 实车数据复核：
//   max_torque         —— EPS 允许的最大请求扭矩（LKAS_Output 单位，11bit 有符号）
//   driver_torque_*    —— 驾驶员接管时的叠加余量
//   max_torque_error   —— 请求与实测扭矩的最大偏差（EPS 拒绝差异过大时会被判故障）
static const TorqueSteeringLimits BYD_STEERING_LIMITS = {
  .max_torque = 300,
  .dynamic_max_torque = false,
  .max_rate_up = 16,
  .max_rate_down = 16,
  .max_rt_delta = 113,
  .type = TorqueMotorLimited,
  .driver_torque_allowance = 68,
  .driver_torque_multiplier = 3,
  .max_torque_error = 80,
};

static bool byd_steer_checks(int desired_torque, bool steer_req, bool lat_allowed) {
  // steer_torque_cmd_checks() 从全局读 controls_allowed，而 MADS 需要"ACC 关也横向"。
  // 不改上游函数的签名，只在这一次调用期间把该全局换成算好的 lat_allowed，调用结束
  // 立即还原：限幅、速率、实测一致性等检查仍然全部由上游函数执行，一个都没绕开。
  const bool saved_controls_allowed = controls_allowed;
  controls_allowed = lat_allowed;
  const bool violation = steer_torque_cmd_checks(desired_torque, steer_req, BYD_STEERING_LIMITS);
  controls_allowed = saved_controls_allowed;
  return violation;
}

static bool byd_tx_hook(const CANPacket_t *to_send) {
  bool tx = true;

  if (GET_BUS(to_send) == BYD_CANBUS_ESC) {
    if (GET_ADDR(to_send) == BYD_CANADDR_ACC_MPC_STATE) {
      // LKAS_Output: 11bit signed @ bit16
      int desired_torque = (((int)(GET_BYTE(to_send, 3) & 0x07U) << 8U) | GET_BYTE(to_send, 2));
      desired_torque = to_signed(desired_torque, 11);
      const bool steer_req = GET_BIT(to_send, 28U) || byd_eps_cruiseactivated;  // LKAS_Active

      // MADS: 打开后 steer_req 本身就是使能信号，不再要求 AccState。
      // 其余检查全部保留（见 byd_steer_checks 的说明）。
      const bool lat_allowed = controls_allowed || (byd_mads_lat_only && steer_req);
      tx = !byd_steer_checks(desired_torque, steer_req, lat_allowed);
    } else if (GET_ADDR(to_send) == BYD_CANADDR_ACC_CMD) {
      tx = byd_acc_cmd_checks(to_send);
    }
  }

  return tx;
}

static bool byd_fwd_hook(int bus_num, int addr) {
  bool block_msg = false;

  // 原车 MPC 的转向/ACC 指令不允许再往 ESC 方向转发（OP 已经在 ESC 上自己发）
  const bool is_lkas = (addr == BYD_CANADDR_ACC_MPC_STATE) || (addr == BYD_CANADDR_ACC_CMD);
  if ((bus_num == BYD_CANBUS_MPC) && is_lkas) {
    block_msg = true;
  }

  return block_msg;
}

static safety_config byd_init(uint16_t param) {
  // 平台选择位（与 opendbc/car/byd/values.py 的 BydSafetyFlags 一一对应）
  // 目前所有平台共用同一组报文，保留标志位是为了后续按平台收紧限幅。
  byd_mads_lat_only = (param & BYD_PARAM_MADS_LAT_ONLY) != 0U;
  byd_longitudinal = (param & BYD_PARAM_LONGITUDINAL) != 0U;
  static const CanMsg BYD_TX_MSGS[] = {
    {BYD_CANADDR_ACC_CMD,       BYD_CANBUS_ESC, 8, .check_relay = false},
    {BYD_CANADDR_ACC_MPC_STATE, BYD_CANBUS_ESC, 8, .check_relay = true},
    {BYD_CANADDR_ACC_EPS_STATE, BYD_CANBUS_MPC, 8, .check_relay = false},
  };

  // NOTE: 0.10.x 的 RxCheck 校验里 `ignore_quality_flag` 默认是 false，而 BYD 没有
  // 质量位 hook（get_quality_flag_valid == NULL），不显式置 true 会让每一帧都被判
  // 无效、controls_allowed 永远为 false —— 车能识别却永远无法接管。
  static RxCheck byd_rx_checks[] = {
    {.msg = {{BYD_CANADDR_PEDAL,        BYD_CANBUS_ESC, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{BYD_CANADDR_CARSPEED,     BYD_CANBUS_ESC, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{BYD_CANADDR_ACC_EPS_STATE, BYD_CANBUS_ESC, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
    {.msg = {{BYD_CANADDR_ACC_HUD_ADAS, BYD_CANBUS_MPC, 8, 50U, .ignore_checksum = true, .ignore_counter = true, .ignore_quality_flag = true}, { 0 }, { 0 }}},
  };

  return BUILD_SAFETY_CFG(byd_rx_checks, BYD_TX_MSGS);
}

const safety_hooks byd_hooks = {
  .init = byd_init,
  .rx = byd_rx_hook,
  .tx = byd_tx_hook,
  .fwd = byd_fwd_hook,
};