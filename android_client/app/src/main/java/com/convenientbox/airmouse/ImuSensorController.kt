package com.convenientbox.airmouse

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager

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

    private var started = false
    private var wasEmittingActive = false
    private var hasGravitySample = false
    private var lastGyroTimestampNs = 0L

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
            sm.registerListener(this, sensor, periodUs)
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
    }

    fun setClutchActive(active: Boolean) {
        clutchActive = active
    }

    fun setFreeMode(enabled: Boolean) {
        freeMode = enabled
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {
        // 无需处理精度回调
    }

    override fun onSensorChanged(event: SensorEvent) {
        when (event.sensor.type) {
            Sensor.TYPE_GRAVITY -> {
                gravX = event.values[0]
                gravY = event.values[1]
                gravZ = event.values[2]
                hasGravitySample = true
            }

            Sensor.TYPE_ACCELEROMETER -> {
                if (!hasGravitySample) {
                    gravX = event.values[0]
                    gravY = event.values[1]
                    gravZ = event.values[2]
                    hasGravitySample = true
                } else {
                    val alpha = 0.85f
                    gravX = alpha * gravX + (1f - alpha) * event.values[0]
                    gravY = alpha * gravY + (1f - alpha) * event.values[1]
                    gravZ = alpha * gravZ + (1f - alpha) * event.values[2]
                }
            }

            Sensor.TYPE_GYROSCOPE -> {
                val nowNs = event.timestamp
                val dt = if (lastGyroTimestampNs > 0L) {
                    ((nowNs - lastGyroTimestampNs) / 1_000_000_000.0).coerceIn(0.001, 0.1)
                } else {
                    0.0083
                }
                lastGyroTimestampNs = nowNs

                val clutch = clutchActive
                val active = clutch || freeMode
                if (active) {
                    wasEmittingActive = true
                    client.sendImu(
                        gx = event.values[0],
                        gy = event.values[1],
                        gz = event.values[2],
                        gravX = gravX,
                        gravY = gravY,
                        gravZ = gravZ,
                        dtSeconds = dt,
                        clutchActive = clutch,
                        freeMode = freeMode,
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
