package com.convenientbox.airmouse

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.SystemClock
import kotlin.math.abs
import kotlin.math.sqrt

/**
 * 120Hz 原生陀螺仪 + 重力矢量传感器采集控制器。
 *
 * 优先使用硬件/融合 TYPE_GRAVITY；若部分低端设备缺失该虚拟传感器，
 * 自动回退为 TYPE_ACCELEROMETER 一阶低通重力估计；若部分系统限制高采样率权限，自动降级 GAME 档。
 */
class ImuSensorController(
    context: Context,
    private val client: AirMouseClient,
) : SensorEventListener {

    private val sensorManager = context.getSystemService(Context.SENSOR_SERVICE) as? SensorManager
    private val gyroSensor: Sensor? = sensorManager?.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
    private val gravitySensor: Sensor? = sensorManager?.getDefaultSensor(Sensor.TYPE_GRAVITY)
    private val accelSensor: Sensor? =
        if (gravitySensor == null) sensorManager?.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) else null

    val hasGyroscope: Boolean
        get() = gyroSensor != null

    @Volatile
    private var clutchActive = false

    @Volatile
    private var freeMode = false

    @Volatile
    private var manualPaused = false

    @Volatile
    private var clickFreezeUntilNs = 0L

    @Volatile
    var isAutoRestFrozen: Boolean = false
        private set

    /** 平放静置冻结状态变化回调（可能在传感器线程触发，调用方需 post 到主线程） */
    var onAutoRestStateChanged: ((Boolean) -> Unit)? = null

    private var started = false
    private var wasEmittingActive = false
    private var hasGravitySample = false
    private var lastGyroTimestampNs = 0L
    private var restingStartNs = 0L

    private var gravX = 0f
    private var gravY = 0f
    private var gravZ = 9.8f

    fun start() {
        val sm = sensorManager ?: return
        val gyro = gyroSensor ?: return
        if (started) return
        started = true
        lastGyroTimestampNs = 0L
        val periodUs = 8333
        registerWithFallback(sm, gyro, periodUs)
        if (gravitySensor != null) {
            registerWithFallback(sm, gravitySensor, periodUs)
        } else if (accelSensor != null) {
            registerWithFallback(sm, accelSensor, periodUs)
        }
    }

    private fun registerWithFallback(sm: SensorManager, sensor: Sensor, periodUs: Int) {
        try {
            if (!sm.registerListener(this, sensor, periodUs)) {
                sm.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
            }
        } catch (_: SecurityException) {
            try {
                sm.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
            } catch (_: Throwable) {
            }
        } catch (_: IllegalArgumentException) {
            try {
                sm.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
            } catch (_: Throwable) {
            }
        }
    }

    fun stop() {
        if (!started) return
        started = false
        sensorManager?.unregisterListener(this)
        lastGyroTimestampNs = 0L
        wasEmittingActive = false
        hasGravitySample = false
        clickFreezeUntilNs = 0L
        restingStartNs = 0L
        setAutoRestFrozen(false)
    }

    fun setClutchActive(active: Boolean) {
        clutchActive = active
    }

    fun setFreeMode(enabled: Boolean) {
        freeMode = enabled
        if (!enabled) {
            restingStartNs = 0L
            setAutoRestFrozen(false)
        }
    }

    /** 设置临时手动暂停（如按住中键手腕复位或输入法聚焦打字期间） */
    fun setManualPaused(paused: Boolean) {
        manualPaused = paused
        if (paused) {
            restingStartNs = 0L
            setAutoRestFrozen(false)
        }
    }

    /** 点击/轻触前短时冻结陀螺仪偏移，避免拇指按压屏幕导致指针滑偏目标 */
    fun freezeForClick(durationMs: Long = 130L) {
        if (durationMs <= 0L) return
        clickFreezeUntilNs = SystemClock.elapsedRealtimeNanos() + durationMs * 1_000_000L
    }

    /** 立即解除点击防抖冻结（例如进入连续拖拽模式后需立刻跟手移动） */
    fun clearClickFreeze() {
        clickFreezeUntilNs = 0L
    }

    private fun setAutoRestFrozen(frozen: Boolean) {
        if (isAutoRestFrozen == frozen) return
        isAutoRestFrozen = frozen
        onAutoRestStateChanged?.invoke(frozen)
    }

    private fun updateAutoRestState(nowElapsedNs: Long, gx: Float, gy: Float, gz: Float) {
        if (!freeMode || manualPaused || clutchActive || !hasGravitySample) {
            restingStartNs = 0L
            setAutoRestFrozen(false)
            return
        }
        val omega = sqrt(gx * gx + gy * gy + gz * gz)
        if (isAutoRestFrozen) {
            // 滞回防抖：拿起倾斜或较明显转动后再解冻，避免桌面微震反复开关
            if (abs(gravZ) < 8.5f || omega > 0.18f) {
                restingStartNs = 0L
                setAutoRestFrozen(false)
            }
            return
        }
        val isFlatAndStill = abs(gravZ) > 8.9f && omega < 0.08f
        if (isFlatAndStill) {
            if (restingStartNs == 0L) {
                restingStartNs = nowElapsedNs
            } else if (nowElapsedNs - restingStartNs >= 600_000_000L) {
                setAutoRestFrozen(true)
            }
        } else {
            restingStartNs = 0L
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {
        // 无需处理精度回调
    }

    override fun onSensorChanged(event: SensorEvent) {
        when (event.sensor.type) {
            Sensor.TYPE_GRAVITY -> {
                val vx = event.values[0]
                val vy = event.values[1]
                val vz = event.values[2]
                if (!vx.isFinite() || !vy.isFinite() || !vz.isFinite()) return
                gravX = vx
                gravY = vy
                gravZ = vz
                hasGravitySample = true
            }

            Sensor.TYPE_ACCELEROMETER -> {
                val vx = event.values[0]
                val vy = event.values[1]
                val vz = event.values[2]
                if (!vx.isFinite() || !vy.isFinite() || !vz.isFinite()) return
                if (!hasGravitySample) {
                    gravX = vx
                    gravY = vy
                    gravZ = vz
                    hasGravitySample = true
                } else {
                    val alpha = 0.85f
                    gravX = alpha * gravX + (1f - alpha) * vx
                    gravY = alpha * gravY + (1f - alpha) * vy
                    gravZ = alpha * gravZ + (1f - alpha) * vz
                }
            }

            Sensor.TYPE_GYROSCOPE -> {
                val rawGx = event.values[0]
                val rawGy = event.values[1]
                val rawGz = event.values[2]
                if (!rawGx.isFinite() || !rawGy.isFinite() || !rawGz.isFinite()) return
                val nowNs = event.timestamp
                val dt = if (lastGyroTimestampNs > 0L) {
                    ((nowNs - lastGyroTimestampNs) / 1_000_000_000.0).coerceIn(0.001, 0.1)
                } else {
                    0.0083
                }
                lastGyroTimestampNs = nowNs

                val nowElapsedNs = SystemClock.elapsedRealtimeNanos()
                updateAutoRestState(nowElapsedNs, rawGx, rawGy, rawGz)

                val clutch = clutchActive
                val isFree = freeMode
                val clickFrozen = clickFreezeUntilNs > nowElapsedNs
                val active = (clutch || isFree) && !manualPaused && !clickFrozen && !isAutoRestFrozen
                if (active) {
                    wasEmittingActive = true
                    client.sendImu(
                        gx = rawGx,
                        gy = rawGy,
                        gz = rawGz,
                        gravX = gravX,
                        gravY = gravY,
                        gravZ = gravZ,
                        dtSeconds = dt,
                        clutchActive = clutch,
                        freeMode = isFree,
                    )
                } else if (wasEmittingActive) {
                    wasEmittingActive = false
                    client.sendImu(
                        gx = 0f,
                        gy = 0f,
                        gz = 0f,
                        gravX = gravX,
                        gravY = gravY,
                        gravZ = gravZ,
                        dtSeconds = dt,
                        clutchActive = false,
                        freeMode = false,
                    )
                }
            }
        }
    }
}
