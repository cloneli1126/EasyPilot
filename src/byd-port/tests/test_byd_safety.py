"""BYD safety-mode tests driven through opendbc's own `libsafety.so`.

Why this exists: `byd.h` is C code that decides whether openpilot may move the
wheel.  Until it is exercised, "it compiles" means nothing.  opendbc ships a
harness that compiles the whole safety tree into a shared library; upstream's
`tests/test_*.py` drive it through cffi, but we only need `ctypes` (stdlib), so
these tests run anywhere a compiled `libsafety.so` exists -- including a plain
WSL box without scons, cffi, pytest or capnp.

Build (from the opendbc repo root):

    gcc -shared -fPIC -std=gnu11 -nostdlib -fno-builtin -Wall -Wextra \\
        -Wno-pointer-to-int-cast -Wno-unused-parameter -O0 -g -DALLOW_DEBUG \\
        -I. -Iopendbc/safety \\
        -o opendbc/safety/tests/libsafety/libsafety.so \\
        opendbc/safety/tests/libsafety/safety.c

Run:

    python test_byd_safety.py --so <path-to-libsafety.so> [-v]
"""

from __future__ import annotations

import argparse
import ctypes
import struct
import sys

SAFETY_BYD = 35          # opendbc/safety/declarations.h
MADS_BIT = 0x20          # BydSafetyFlags.MADS_LAT_ONLY
LONG_BIT = 0x40          # BydSafetyFlags.LONGITUDINAL
BUS_ESC, BUS_MRR, BUS_MPC = 0, 1, 2

ADDR_CARSPEED = 0x121
ADDR_IPB = 0x1F0
ADDR_ACC_MPC_STATE = 0x316
ADDR_ACC_EPS_STATE = 0x318
ADDR_ACC_HUD_ADAS = 0x32D
ADDR_ACC_CMD = 0x32E
ADDR_PEDAL = 0x342

# CANPacket_t layout (opendbc/safety/can.h, CAN_PACKET_VERSION 4) as GCC actually
# lays it out for `packed, aligned(4)` -- verified against a C probe, because the
# obvious reading is wrong:
#   bits 0..10  : fd:1 bus:3 data_len_code:4 rejected:1 returned:1 extended:1
#   bits 11..39 : addr:29
#   byte 5      : checksum
#   bytes 6..69 : data[64]     (sizeof == 72 with the alignment padding)
PKT_SIZE = 72
HEAD_BYTES = 5


def make_pkt(addr: int, bus: int, data: list[int], fd: int = 0, extended: int = 0,
             rejected: int = 0, returned: int = 0) -> ctypes.Array:
    head = ((fd & 0x1)
            | ((bus & 0x7) << 1)
            | ((len(data) & 0xF) << 4)
            | ((rejected & 0x1) << 8)
            | ((returned & 0x1) << 9)
            | ((extended & 0x1) << 10)
            | ((addr & 0x1FFFFFFF) << 11))
    buf = bytearray(PKT_SIZE)
    buf[0:HEAD_BYTES] = head.to_bytes(HEAD_BYTES, "little")
    buf[HEAD_BYTES] = 0                                   # checksum
    buf[HEAD_BYTES + 1:HEAD_BYTES + 1 + len(data)] = bytes(data)
    return ctypes.create_string_buffer(bytes(buf), PKT_SIZE)


class LibSafety:
    def __init__(self, so_path: str) -> None:
        lib = ctypes.CDLL(so_path)
        self.lib = lib
        for name in ("safety_rx_hook", "safety_tx_hook"):
            getattr(lib, name).argtypes = [ctypes.c_void_p]
            getattr(lib, name).restype = ctypes.c_bool
        lib.safety_fwd_hook.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.safety_fwd_hook.restype = ctypes.c_int
        lib.set_safety_hooks.argtypes = [ctypes.c_uint16, ctypes.c_uint16]
        lib.set_safety_hooks.restype = ctypes.c_int
        for name in ("set_controls_allowed", "set_relay_malfunction", "set_gas_pressed_prev",
                     "set_cruise_engaged_prev"):
            getattr(lib, name).argtypes = [ctypes.c_bool]
        for name in ("set_torque_meas", "set_torque_driver"):
            getattr(lib, name).argtypes = [ctypes.c_int, ctypes.c_int]
        for name in ("set_desired_torque_last", "set_rt_torque_last"):
            getattr(lib, name).argtypes = [ctypes.c_int]
        for name in ("get_controls_allowed", "get_gas_pressed_prev", "get_brake_pressed_prev",
                     "get_acc_main_on", "get_vehicle_moving", "get_cruise_engaged_prev"):
            getattr(lib, name).restype = ctypes.c_bool
        for name in ("get_current_safety_mode", "get_current_safety_param"):
            getattr(lib, name).restype = ctypes.c_int

    def rx(self, addr: int, bus: int, data: list[int]) -> bool:
        return bool(self.lib.safety_rx_hook(make_pkt(addr, bus, data)))

    def tx_allowed(self, addr: int, bus: int, data: list[int]) -> bool:
        return bool(self.lib.safety_tx_hook(make_pkt(addr, bus, data)))

    def fwd_blocked(self, bus: int, addr: int) -> bool:
        # safety_fwd_hook returns the destination bus, or -1 when the frame is dropped
        return self.lib.safety_fwd_hook(bus, addr) == -1

    def tick(self, us: int = 1_000_000) -> None:
        """Advance the fake clock.

        `rt_torque_last` only refreshes when more than MAX_RT_INTERVAL has
        elapsed, so without ticking every |torque| > max_rt_delta looks like a
        real-time violation.
        """
        self._timer += us
        self.lib.set_timer(self._timer)

    def init_byd(self, param: int = 0) -> int:
        self._timer = 0
        self.lib.set_timer(0)
        return self.lib.set_safety_hooks(SAFETY_BYD, param)


# ------------------------------------------------------------------ frames
def f_pedal(gas: bool = False, brake: bool = False) -> list[int]:
    d = [0] * 8
    d[0] = int(gas)
    d[1] = int(brake)
    return d


def f_carspeed(moving: bool = True) -> list[int]:
    d = [0] * 8
    d[0] = 1 if moving else 0
    return d


def f_eps_state(cruise_activated: bool = False, torque_meas: int = 0) -> list[int]:
    d = [0] * 8
    if cruise_activated:
        d[0] |= 0x02                      # CruiseActivated @ bit1
    v = torque_meas & 0x0FFF
    d[1] = v & 0xFF                       # MainTorque 12 bit signed @ bit8
    d[2] = (v >> 8) & 0x0F
    return d


def f_hud_adas(acc_state: int) -> list[int]:
    d = [0] * 8
    d[2] = (acc_state & 0x07) << 3        # AccState @ bits 19..21
    return d


def f_lkas(torque: int = 0, active: bool = False) -> list[int]:
    d = [0] * 8
    v = torque & 0x07FF
    d[2] = v & 0xFF                       # LKAS_Output 11 bit signed @ bit16
    d[3] = ((v >> 8) & 0x07) | (0x10 if active else 0)   # LKAS_Active @ bit28
    return d


def f_acc_cmd(accel: float = 0.0, acc_active: bool = False) -> list[int]:
    """ACC_CMD with AccelCmd encoded: phys = raw * 0.05 - 5."""
    d = [0] * 8
    d[0] = max(0, min(255, int(round((accel + 5.0) / 0.05))))
    if acc_active:
        d[5] |= 0x10                      # AccControlActive @ bit44 (byte5 bit4)
    return d


# ------------------------------------------------------------------- setup
L: LibSafety


def arm(torque: int) -> None:
    """Pretend the previous frame and the EPS measurement both match `torque`.

    `steer_torque_cmd_checks` rejects requests that stray more than
    `max_torque_error` (80) from the measured torque, and also rate-limits
    against `rt_torque_last`, which only refreshes once MAX_RT_INTERVAL has
    passed -- hence the clock tick.
    """
    L.tick()
    L.lib.set_desired_torque_last(torque)
    L.lib.set_rt_torque_last(torque)
    L.lib.set_torque_driver(0, 0)
    L.lib.set_torque_meas(torque, torque)


def fresh(param: int = 0) -> None:
    """Re-init the mode and bring the car to 'ACC active, no faults' state."""
    assert L.init_byd(param) == 0
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal())
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(True))
    L.rx(ADDR_ACC_EPS_STATE, BUS_ESC, f_eps_state(False, 0))
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(3))     # ACC active -> controls_allowed
    assert L.lib.get_controls_allowed() is True


def fresh_mads(acc_state: int = 0) -> None:
    """MADS enabled (safety param bit), ACC in whatever state the caller wants."""
    assert L.init_byd(MADS_BIT) == 0
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal())
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(True))
    L.rx(ADDR_ACC_EPS_STATE, BUS_ESC, f_eps_state(False, 0))
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(acc_state))


def acc_off() -> None:
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(0))
    assert L.lib.get_controls_allowed() is False


def fresh_long(acc_state: int = 3) -> None:
    """纵向校验放开（safety param bit），ACC 默认处于激活态。"""
    assert L.init_byd(LONG_BIT) == 0
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal())
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(True))
    L.rx(ADDR_ACC_EPS_STATE, BUS_ESC, f_eps_state(False, 0))
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(acc_state))


# ------------------------------------------------------------------- tests
def test_mode_registers():
    assert L.init_byd() == 0
    assert L.lib.get_current_safety_mode() == SAFETY_BYD
    assert L.lib.get_current_safety_param() == 0


def test_pedal_decoding():
    fresh()
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal(gas=True, brake=False))
    assert L.lib.get_gas_pressed_prev() is True
    assert L.lib.get_brake_pressed_prev() is False
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal(gas=False, brake=True))
    assert L.lib.get_brake_pressed_prev() is True


def test_speed_decoding():
    fresh()
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(True))
    assert L.lib.get_vehicle_moving() is True
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(False))
    assert L.lib.get_vehicle_moving() is False


def test_controls_allowed_follows_acc_state():
    fresh()
    assert L.lib.get_controls_allowed() is True
    acc_off()
    # user force accel (state 5) also counts as engaged
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(5))
    assert L.lib.get_controls_allowed() is True


def test_zero_torque_always_allowed():
    fresh()
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(0, False)) is True


def test_torque_without_steer_req_rejected():
    """LKAS_Active low + EPS not reporting cruise => request/torque mismatch."""
    fresh()
    L.lib.set_desired_torque_last(90)
    L.lib.set_torque_meas(90, 90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, False)) is False


def test_torque_with_steer_req_allowed():
    fresh()
    L.lib.set_desired_torque_last(90)
    L.lib.set_torque_meas(90, 90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, True)) is True


def test_eps_cruise_activated_counts_as_steer_req():
    """BYD quirk: while LKAS is working the EPS sets CruiseActivated, and the
    firmware then accepts torque even with LKAS_Active low."""
    fresh()
    L.rx(ADDR_ACC_EPS_STATE, BUS_ESC, f_eps_state(True, 0))
    L.lib.set_desired_torque_last(90)
    L.lib.set_torque_meas(90, 90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, False)) is True


def test_torque_over_max_rejected():
    fresh()
    arm(290)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(300, True)) is True
    arm(300)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(400, True)) is False


def test_rate_limit_rejected():
    """max_rate_up is 16 units/frame: a jump from 0 to 200 must be refused."""
    fresh()
    arm(0)
    L.lib.set_torque_meas(200, 200)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(200, True)) is False
    # ramping in steps of 16 is fine
    ok = True
    for t in range(16, 161, 16):
        arm(t - 16)
        L.lib.set_torque_meas(t, t)
        ok &= L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(t, True))
    assert ok is True


def test_torque_rejected_when_controls_not_allowed():
    """Stock behaviour, MADS bit clear: no torque while ACC is off."""
    fresh()
    acc_off()
    arm(90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, True)) is False


def test_mads_param_off_keeps_stock_rule():
    """Same as above but with the bit explicitly clear -- pins the default."""
    fresh(0)
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(0))
    assert L.lib.get_controls_allowed() is False
    arm(90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, True)) is False


def test_mads_allows_torque_without_acc():
    fresh_mads(acc_state=0)
    assert L.lib.get_controls_allowed() is False
    arm(90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, True)) is True


def test_mads_still_requires_steer_req():
    """The request bit *is* the enable: torque without LKAS_Active stays rejected."""
    fresh_mads(acc_state=0)
    arm(90)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(100, False)) is False


def test_mads_still_rate_limited():
    fresh_mads(acc_state=0)
    arm(0)
    L.lib.set_torque_meas(200, 200)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(200, True)) is False


def test_mads_still_max_torque_limited():
    fresh_mads(acc_state=0)
    arm(290)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(300, True)) is True
    arm(300)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(400, True)) is False


def test_non_whitelisted_message_rejected():
    fresh()
    assert L.tx_allowed(ADDR_IPB, BUS_ESC, [0] * 8) is False


def test_fwd_blocks_stock_lkas_and_acc():
    fresh()
    assert L.fwd_blocked(BUS_MPC, ADDR_ACC_MPC_STATE) is True
    assert L.fwd_blocked(BUS_MPC, ADDR_ACC_CMD) is True
    # other ids keep flowing
    assert L.fwd_blocked(BUS_MPC, ADDR_IPB) is False
    assert L.fwd_blocked(BUS_ESC, ADDR_ACC_MPC_STATE) is False


# ------------------------------------------------------- 纵向：ACC_CMD 校验
def test_acc_cmd_nominal_allowed_in_stock_mode():
    fresh()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(0.0)) is True
    # 未开放纵向时，原车 ACC 的减速帧要能透传出去
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-2.0)) is True


def test_acc_cmd_over_max_rejected_in_stock_mode():
    fresh()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(2.5)) is False


def test_acc_cmd_under_min_rejected_in_stock_mode():
    fresh()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-3.8)) is False


def test_acc_cmd_bounds_are_inclusive():
    fresh()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(2.0)) is True
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-3.5)) is True


def test_long_param_allows_braking_with_acc_on():
    fresh_long()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-2.0, acc_active=True)) is True
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(1.5, acc_active=True)) is True


def test_long_rejects_positive_accel_on_gas():
    fresh_long()
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal(gas=True))
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(1.0, acc_active=True)) is False


def test_long_still_allows_braking_on_gas():
    fresh_long()
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal(gas=True))
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-1.0, acc_active=True)) is True


def test_long_rejects_braking_without_acc():
    fresh_long()
    acc_off()
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-2.0)) is False


def test_long_tolerates_small_negative_without_acc():
    fresh_long()
    acc_off()
    # 阈值内的小负值放行：ACC 刚掉的瞬间会有抖动，不该整帧丢
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-0.4)) is True


def test_mads_bit_keeps_stock_longitudinal_rules():
    fresh_mads(acc_state=0)
    # MADS 只管横向。纵向仍走"透传原车帧"的宽松语义：
    # 范围内放行（原车可能正在刹车），物理范围之外一律拦。
    # 对照组：test_long_rejects_braking_without_acc —— 同一场景开了纵向位就会被拒。
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-2.0)) is True
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(2.5)) is False
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-3.8)) is False


def test_long_and_mads_bits_combine():
    assert L.init_byd(MADS_BIT | LONG_BIT) == 0
    L.rx(ADDR_PEDAL, BUS_ESC, f_pedal())
    L.rx(ADDR_CARSPEED, BUS_ESC, f_carspeed(True))
    L.rx(ADDR_ACC_EPS_STATE, BUS_ESC, f_eps_state(False, 0))
    L.rx(ADDR_ACC_HUD_ADAS, BUS_MPC, f_hud_adas(0))     # ACC 关
    assert L.lib.get_controls_allowed() is False
    # 横向：MADS 位仍能让 steer_req 通过
    arm(50)
    assert L.tx_allowed(ADDR_ACC_MPC_STATE, BUS_ESC, f_lkas(50, active=True)) is True
    # 纵向：ACC 关着，减速帧仍被拦
    assert L.tx_allowed(ADDR_ACC_CMD, BUS_ESC, f_acc_cmd(-2.0)) is False


def main() -> int:
    global L
    ap = argparse.ArgumentParser()
    ap.add_argument("--so", required=True, help="path to compiled libsafety.so")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    L = LibSafety(args.so)
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as e:                      # noqa: BLE001 - report, don't abort
            failed += 1
            print(f"FAIL {name}: {e!r}")
        else:
            if args.verbose:
                print(f"ok   {name}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())