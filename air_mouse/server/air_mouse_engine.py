"""空中飞鼠核心算法引擎与 UDP 二进制帧协议。

包含：
1. One-Euro 自适应低通滤波器（低速抑抖、高速零拖尾）
2. 在线陀螺仪零偏校准与连续软死区
3. 基于重力向量的无万向锁 Roll/Tilt 补偿
4. 非线性指针加速曲线与亚像素残差累加器
5. 海森堡点击防抖（预按压时间回溯 + 按压冻结 + 拖拽自动解锁 + 抬起衰减）
6. 39 字节 UDP 二进制 IMU 帧封包与 HMAC-SHA256 防重放校验
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import hashlib
import hmac
import math
import struct
import time


# UDP 紧凑二进制 IMU 帧结构（小端序，固定 39 字节）：
# seq(u32) + flags(u8) + gx,gy,gz,grav_x,grav_y,grav_z(6*f32) + dt_100us(u16) + hmac_trunc(8B)
IMU_PACKET_STRUCT = struct.Struct("<IBffffffH8s")
IMU_BODY_STRUCT = struct.Struct("<IBffffffH")

FLAG_CLUTCH_ACTIVE = 1 << 0
FLAG_IOS_COORD = 1 << 1
FLAG_FREE_MODE = 1 << 2

VALID_MOUSE_BUTTONS = frozenset({"left", "right", "middle"})

CONFIG_FLOAT_BOUNDS: dict[str, tuple[float, float]] = {
    "sensitivity": (100.0, 4000.0),
    "touch_sensitivity": (0.1, 8.0),
    "min_cutoff": (0.05, 10.0),
    "beta": (0.0, 2.0),
    "d_cutoff": (0.1, 10.0),
    "deadzone_rad": (0.0, 0.5),
    "accel_base": (0.1, 5.0),
    "accel_extra": (0.0, 8.0),
    "accel_v0": (0.0, 5.0),
    "accel_v1": (0.1, 20.0),
    "accel_power": (0.1, 5.0),
    "bias_still_rad": (0.001, 0.5),
    "bias_still_ms": (50.0, 5000.0),
    "bias_ema_alpha": (0.0001, 0.5),
    "click_freeze_ms": (0.0, 500.0),
    "rollback_window_ms": (0.0, 150.0),
    "drag_unlock_deg": (0.5, 20.0),
    "release_damp_ms": (0.0, 200.0),
}


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else (high if value > high else value)


def _normalize3(vx: float, vy: float, vz: float) -> tuple[float, float, float] | None:
    norm = math.sqrt(vx * vx + vy * vy + vz * vz)
    if norm < 1e-6:
        return None
    inv = 1.0 / norm
    return (vx * inv, vy * inv, vz * inv)


class OneEuroFilter:
    """One-Euro 自适应低通滤波器（Casiez et al., CHI 2012）。"""

    def __init__(
        self,
        min_cutoff: float = 0.75,
        beta: float = 0.02,
        d_cutoff: float = 1.0,
    ) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._initialized = False
        self._x_prev = 0.0
        self._dx_prev = 0.0

    @staticmethod
    def _alpha(dt: float, cutoff: float) -> float:
        tau = 1.0 / (2.0 * math.pi * max(cutoff, 1e-4))
        return 1.0 / (1.0 + tau / dt)

    def reset(self) -> None:
        """重置滤波状态，避免离合器松开再按时残留历史速度。"""
        self._initialized = False
        self._x_prev = 0.0
        self._dx_prev = 0.0

    def filter(self, value: float, dt: float) -> float:
        """执行单步自适应滤波，dt 单位为秒（遇到 NaN/Inf 时保持上一帧稳态）。"""
        val = float(value)
        dt_val = float(dt)
        if not (math.isfinite(val) and math.isfinite(dt_val)):
            return self._x_prev
        dt_safe = _clamp(dt_val, 1e-4, 0.1)
        if not self._initialized:
            self._initialized = True
            self._x_prev = val
            self._dx_prev = 0.0
            return self._x_prev

        dx = (val - self._x_prev) / dt_safe
        a_d = self._alpha(dt_safe, self.d_cutoff)
        dx_hat = a_d * dx + (1.0 - a_d) * self._dx_prev

        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = self._alpha(dt_safe, cutoff)
        x_hat = a * val + (1.0 - a) * self._x_prev

        self._x_prev = x_hat
        self._dx_prev = dx_hat
        return x_hat


@dataclass
class AirMouseConfig:
    """空中飞鼠信号处理与防抖配置参数。"""

    sensitivity: float = 950.0
    min_cutoff: float = 0.75
    beta: float = 0.02
    d_cutoff: float = 1.0
    deadzone_rad: float = 0.015
    accel_base: float = 0.85
    accel_extra: float = 1.65
    accel_v0: float = 0.25
    accel_v1: float = 3.5
    accel_power: float = 1.45
    click_freeze_ms: float = 130.0
    rollback_window_ms: float = 55.0
    drag_unlock_deg: float = 2.8
    release_damp_ms: float = 40.0
    invert_x: bool = False
    invert_y: bool = False
    touch_sensitivity: float = 1.4
    free_mode: bool = False
    bias_still_rad: float = 0.05
    bias_still_ms: float = 350.0
    bias_ema_alpha: float = 0.01


class AirMouseProcessor:
    """空中飞鼠状态机与信号处理流水线。"""

    def __init__(self, config: AirMouseConfig | None = None) -> None:
        self.config = config or AirMouseConfig()
        self._filter_yaw = OneEuroFilter(
            min_cutoff=self.config.min_cutoff,
            beta=self.config.beta,
            d_cutoff=self.config.d_cutoff,
        )
        self._filter_pitch = OneEuroFilter(
            min_cutoff=self.config.min_cutoff,
            beta=self.config.beta,
            d_cutoff=self.config.d_cutoff,
        )
        self._bias = [0.0, 0.0, 0.0]
        self._still_accum_s = 0.0
        self._last_grav_norm: tuple[float, float, float] | None = None
        self._last_right_axis: tuple[float, float, float] = (1.0, 0.0, 0.0)

        self._rem_x = 0.0
        self._rem_y = 0.0
        self._was_active = False

        # 最近 120ms 的浮点像素位移环形缓存，用于预按压回溯
        self._history: deque[tuple[float, float, float]] = deque(maxlen=64)
        self._pressed_buttons: set[str] = set()
        self._freeze_until = 0.0
        self._frozen_angle_rad = 0.0
        self._damp_until = 0.0

    def update_config(self, **kwargs: float | bool) -> None:
        """热更新配置参数并做有限性与安全范围钳位，防止极端配置破坏手感。"""
        for key, value in kwargs.items():
            if not hasattr(self.config, key):
                continue
            if isinstance(getattr(self.config, key), bool):
                setattr(self.config, key, bool(value))
            else:
                fval = float(value)
                if not math.isfinite(fval):
                    continue
                if key in CONFIG_FLOAT_BOUNDS:
                    lo, hi = CONFIG_FLOAT_BOUNDS[key]
                    fval = _clamp(fval, lo, hi)
                setattr(self.config, key, fval)
        self._filter_yaw.min_cutoff = self.config.min_cutoff
        self._filter_yaw.beta = self.config.beta
        self._filter_yaw.d_cutoff = self.config.d_cutoff
        self._filter_pitch.min_cutoff = self.config.min_cutoff
        self._filter_pitch.beta = self.config.beta
        self._filter_pitch.d_cutoff = self.config.d_cutoff

    def reset_motion_state(self) -> None:
        """清空滤波器、亚像素残差及位移历史（离合器松开或归中时调用）。"""
        self._filter_yaw.reset()
        self._filter_pitch.reset()
        self._rem_x = 0.0
        self._rem_y = 0.0
        self._history.clear()

    def release_all_buttons(self) -> None:
        """断连或重置时清除按下与防抖冻结状态。"""
        self._pressed_buttons.clear()
        self._freeze_until = 0.0
        self._frozen_angle_rad = 0.0
        self._damp_until = 0.0
        self.reset_motion_state()

    def _update_bias(
        self,
        gx: float,
        gy: float,
        gz: float,
        grav_norm: tuple[float, float, float],
        dt: float,
    ) -> tuple[float, float, float]:
        """在确认静止超过阈值时间后，用低权重 EMA 缓慢吸收陀螺仪温漂。"""
        raw_mag = math.sqrt(gx * gx + gy * gy + gz * gz)
        grav_delta = 0.0
        if self._last_grav_norm is not None:
            dx = grav_norm[0] - self._last_grav_norm[0]
            dy = grav_norm[1] - self._last_grav_norm[1]
            dz = grav_norm[2] - self._last_grav_norm[2]
            grav_delta = math.sqrt(dx * dx + dy * dy + dz * dz)
        self._last_grav_norm = grav_norm

        if raw_mag < self.config.bias_still_rad and grav_delta < 0.025:
            self._still_accum_s += dt
            if self._still_accum_s >= self.config.bias_still_ms / 1000.0:
                a = self.config.bias_ema_alpha
                self._bias[0] = (1.0 - a) * self._bias[0] + a * gx
                self._bias[1] = (1.0 - a) * self._bias[1] + a * gy
                self._bias[2] = (1.0 - a) * self._bias[2] + a * gz
        else:
            self._still_accum_s = 0.0

        return (gx - self._bias[0], gy - self._bias[1], gz - self._bias[2])

    def _project_gravity_axes(
        self,
        wx: float,
        wy: float,
        wz: float,
        grav_norm: tuple[float, float, float],
    ) -> tuple[float, float]:
        """利用重力向量点积投影消除倾斜/斜握造成的指针斜飘，无万向锁。"""
        gx_u, gy_u, gz_u = grav_norm
        # 绕世界正上重力轴旋转 -> 水平偏航角速度
        omega_yaw = wx * gx_u + wy * gy_u + wz * gz_u

        # 机身前向向量 f = (0, 1, 0)，计算水平右轴 r = normalize(f x g_hat)
        # (0, 1, 0) x (gx_u, gy_u, gz_u) = (gz_u, 0, -gx_u)
        dot_fg = gy_u
        if abs(dot_fg) > 0.95:
            rx, ry, rz = self._last_right_axis
        else:
            right_norm = _normalize3(gz_u, 0.0, -gx_u)
            if right_norm is None:
                rx, ry, rz = self._last_right_axis
            else:
                # 手机接近垂直平面时防止跨越 90 度导致水平右轴瞬间翻转
                prev_rx, prev_ry, prev_rz = self._last_right_axis
                if abs(gz_u) < 0.15 and (
                    right_norm[0] * prev_rx + right_norm[1] * prev_ry + right_norm[2] * prev_rz
                ) < 0.0:
                    rx, ry, rz = prev_rx, prev_ry, prev_rz
                else:
                    rx, ry, rz = right_norm
                    self._last_right_axis = right_norm

        omega_pitch = wx * rx + wy * ry + wz * rz
        return omega_yaw, omega_pitch

    def _apply_soft_deadzone(self, yaw: float, pitch: float) -> tuple[float, float]:
        """二维连续软死区：消除微颤同时避免起手阶跃跳变。"""
        mag = math.hypot(yaw, pitch)
        dz = self.config.deadzone_rad
        if mag <= dz or mag < 1e-9:
            return 0.0, 0.0
        scale = (mag - dz) / mag
        return yaw * scale, pitch * scale

    def _gain_curve(self, speed_rad: float) -> float:
        """非线性指针速度增益曲线：兼顾精细点击与快速跨屏。"""
        cfg = self.config
        span = max(cfg.accel_v1 - cfg.accel_v0, 1e-4)
        t = _clamp((speed_rad - cfg.accel_v0) / span, 0.0, 1.0)
        return cfg.accel_base + cfg.accel_extra * (t ** cfg.accel_power)

    def _prune_history(self, now: float) -> None:
        cutoff = now - 0.15
        while self._history and self._history[0][0] < cutoff:
            self._history.popleft()

    def process_imu(
        self,
        gx: float,
        gy: float,
        gz: float,
        grav_x: float,
        grav_y: float,
        grav_z: float,
        dt: float,
        *,
        clutch_active: bool = True,
        is_ios_coord: bool = False,
        now: float | None = None,
    ) -> tuple[int, int]:
        """处理一帧 IMU 数据并返回需注入的整数像素增量 (dx, dy)。"""
        if not all(math.isfinite(float(v)) for v in (gx, gy, gz, grav_x, grav_y, grav_z, dt)):
            return (0, 0)
        ts = time.monotonic() if now is None else float(now)
        dt_safe = _clamp(float(dt), 1e-4, 0.1)

        # iOS CoreMotion 的 gravity 指向地心（向下），统一翻转为指向天空（向上）
        if is_ios_coord:
            grav_x, grav_y, grav_z = -grav_x, -grav_y, -grav_z

        grav_norm = _normalize3(grav_x, grav_y, grav_z)
        if grav_norm is None:
            grav_norm = self._last_grav_norm or (0.0, 0.0, 1.0)

        # 离合关闭时仅做静止零偏观测，清空滤波器和残差不输出移动
        active = bool(clutch_active or self.config.free_mode or self._pressed_buttons)
        cx, cy, cz = self._update_bias(gx, gy, gz, grav_norm, dt_safe)
        if not active:
            if self._was_active:
                self.reset_motion_state()
            self._was_active = False
            return (0, 0)
        self._was_active = True

        omega_yaw, omega_pitch = self._project_gravity_axes(cx, cy, cz, grav_norm)
        omega_yaw, omega_pitch = self._apply_soft_deadzone(omega_yaw, omega_pitch)

        # 检查是否处于按压点击防抖冻结期
        if ts < self._freeze_until:
            self._frozen_angle_rad += math.hypot(omega_yaw, omega_pitch) * dt_safe
            if (
                self._pressed_buttons
                and math.degrees(self._frozen_angle_rad) >= self.config.drag_unlock_deg
            ):
                # 按住移动超过阈值，自动解锁进入拖拽模式
                self._freeze_until = 0.0
                self._filter_yaw.reset()
                self._filter_pitch.reset()
            else:
                return (0, 0)

        filt_yaw = self._filter_yaw.filter(omega_yaw, dt_safe)
        filt_pitch = self._filter_pitch.filter(omega_pitch, dt_safe)

        speed = math.hypot(filt_yaw, filt_pitch)
        gain = self._gain_curve(speed) * self.config.sensitivity
        if ts < self._damp_until:
            gain *= 0.3

        sign_x = 1.0 if self.config.invert_x else -1.0
        sign_y = 1.0 if self.config.invert_y else -1.0

        float_dx = sign_x * filt_yaw * dt_safe * gain
        float_dy = sign_y * filt_pitch * dt_safe * gain

        self._prune_history(ts)
        self._history.append((ts, float_dx, float_dy))

        total_x = float_dx + self._rem_x
        total_y = float_dy + self._rem_y
        int_dx = int(math.trunc(total_x))
        int_dy = int(math.trunc(total_y))
        self._rem_x = total_x - int_dx
        self._rem_y = total_y - int_dy
        return (int_dx, int_dy)

    def process_touchpad(
        self,
        dx: float,
        dy: float,
        *,
        now: float | None = None,
    ) -> tuple[int, int]:
        """处理触控板相对滑移（无陀螺仪时使用）。"""
        fdx = float(dx)
        fdy = float(dy)
        if not (math.isfinite(fdx) and math.isfinite(fdy)):
            return (0, 0)
        ts = time.monotonic() if now is None else float(now)
        if ts < self._freeze_until:
            return (0, 0)
        scale = self.config.touch_sensitivity
        if ts < self._damp_until:
            scale *= 0.3
        total_x = fdx * scale + self._rem_x
        total_y = fdy * scale + self._rem_y
        int_dx = int(math.trunc(total_x))
        int_dy = int(math.trunc(total_y))
        self._rem_x = total_x - int_dx
        self._rem_y = total_y - int_dy
        return (int_dx, int_dy)

    def on_button_down(
        self,
        button: str,
        *,
        now: float | None = None,
    ) -> tuple[int, int]:
        """按键按下时触发预按压微动回溯与冻结窗，返回需回退的像素补偿 (dx, dy)。"""
        btn = str(button).strip().lower()
        if btn not in VALID_MOUSE_BUTTONS:
            return (0, 0)
        # 幂等防重入：同一按键已按下时不再重复回溯和冻结，保护进行中的拖拽
        if btn in self._pressed_buttons:
            return (0, 0)

        ts = time.monotonic() if now is None else float(now)
        window_start = ts - (self.config.rollback_window_ms / 1000.0)
        sum_dx = 0.0
        sum_dy = 0.0
        kept: deque[tuple[float, float, float]] = deque(maxlen=64)
        for item_ts, fdx, fdy in self._history:
            if item_ts >= window_start:
                sum_dx += fdx
                sum_dy += fdy
            else:
                kept.append((item_ts, fdx, fdy))
        self._history = kept

        self._pressed_buttons.add(btn)
        self._freeze_until = ts + (self.config.click_freeze_ms / 1000.0)
        self._frozen_angle_rad = 0.0
        self._rem_x = 0.0
        self._rem_y = 0.0

        # 仅回溯合理的微抖范围，避免极端情况下大幅跳回
        back_dx = int(round(_clamp(-sum_dx, -40.0, 40.0)))
        back_dy = int(round(_clamp(-sum_dy, -40.0, 40.0)))
        return (back_dx, back_dy)

    def on_button_up(
        self,
        button: str,
        *,
        now: float | None = None,
    ) -> None:
        """按键抬起时解除拖拽态，并施加短暂回弹衰减保护双击定位。"""
        btn = str(button).strip().lower()
        if btn not in VALID_MOUSE_BUTTONS:
            return
        ts = time.monotonic() if now is None else float(now)
        self._pressed_buttons.discard(btn)
        if not self._pressed_buttons:
            self._freeze_until = 0.0
            self._frozen_angle_rad = 0.0
            self._damp_until = ts + (self.config.release_damp_ms / 1000.0)


def compute_packet_hmac(body: bytes, session_key: bytes) -> bytes:
    """计算 8 字节截断 HMAC-SHA256 校验码。"""
    return hmac.new(session_key, body, hashlib.sha256).digest()[:8]


def pack_imu_packet(
    seq: int,
    flags: int,
    gx: float,
    gy: float,
    gz: float,
    grav_x: float,
    grav_y: float,
    grav_z: float,
    dt_seconds: float,
    session_key: bytes,
) -> bytes:
    """打包 39 字节二进制 UDP IMU 帧。"""
    dt_100us = int(_clamp(round(dt_seconds * 10000.0), 1, 65535))
    body = IMU_BODY_STRUCT.pack(
        seq & 0xFFFFFFFF,
        flags & 0xFF,
        float(gx),
        float(gy),
        float(gz),
        float(grav_x),
        float(grav_y),
        float(grav_z),
        dt_100us,
    )
    tag = compute_packet_hmac(body, session_key)
    return body + tag


def unpack_imu_body(
    body: bytes,
    *,
    min_dt: float = 0.0001,
    max_dt: float = 0.1,
) -> tuple[int, int, float, float, float, float, float, float, float] | None:
    """统一解包 31 字节 IMU 数据主体并校验有限性，供 UDP 与蓝牙帧共用。"""
    if len(body) != IMU_BODY_STRUCT.size:
        return None
    seq, flags, gx, gy, gz, grav_x, grav_y, grav_z, dt_100us = IMU_BODY_STRUCT.unpack(body)
    if not all(math.isfinite(v) for v in (gx, gy, gz, grav_x, grav_y, grav_z)):
        return None
    dt_seconds = _clamp(dt_100us / 10000.0, min_dt, max_dt)
    return (seq, flags, gx, gy, gz, grav_x, grav_y, grav_z, dt_seconds)


class ReplayWindow:
    """支持 uint32 回绕与 64 帧乱序容忍的 UDP 防重放滑动窗口。"""

    def __init__(self, window_size: int = 64) -> None:
        self.window_size = max(1, min(64, int(window_size)))
        self.initialized = False
        self.highest_seq = 0
        self.bitmap = 0
        self.last_seen_ts = 0.0

    def accept(self, seq: int, *, now: float | None = None) -> bool:
        s = int(seq) & 0xFFFFFFFF
        if not self.initialized:
            self.initialized = True
            self.highest_seq = s
            self.bitmap = 1
            self.last_seen_ts = time.monotonic() if now is None else float(now)
            return True

        # 有符号 32 位回绕差值：> 0 表示新于当前最大序号
        diff = (s - self.highest_seq) & 0xFFFFFFFF
        if diff == 0:
            return False
        if diff < 0x80000000:
            if diff >= self.window_size:
                self.bitmap = 1
            else:
                self.bitmap = ((self.bitmap << diff) | 1) & ((1 << self.window_size) - 1)
            self.highest_seq = s
            self.last_seen_ts = time.monotonic() if now is None else float(now)
            return True

        # 迟到包：back = highest_seq - s（处于 1..window_size-1 内则查重）
        back = (self.highest_seq - s) & 0xFFFFFFFF
        if back >= self.window_size:
            return False
        bit = 1 << back
        if self.bitmap & bit:
            return False
        self.bitmap |= bit
        self.last_seen_ts = time.monotonic() if now is None else float(now)
        return True


def unpack_and_verify_imu_packet(
    raw: bytes,
    session_key: bytes,
    last_seq: int = -1,
    *,
    replay_window: ReplayWindow | None = None,
) -> tuple[int, int, float, float, float, float, float, float, float] | None:
    """解析并校验 39 字节 UDP IMU 帧，失败或重放返回 None。"""
    if len(raw) != IMU_PACKET_STRUCT.size:
        return None
    body = raw[: IMU_BODY_STRUCT.size]
    tag = raw[IMU_BODY_STRUCT.size :]
    expected = compute_packet_hmac(body, session_key)
    if not hmac.compare_digest(tag, expected):
        return None

    unpacked = unpack_imu_body(body)
    if unpacked is None:
        return None
    seq = unpacked[0]
    if replay_window is not None:
        if not replay_window.accept(seq):
            return None
    elif seq <= last_seq:
        return None
    return unpacked
