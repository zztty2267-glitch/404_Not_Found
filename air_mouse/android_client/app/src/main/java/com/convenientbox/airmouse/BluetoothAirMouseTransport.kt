package com.convenientbox.airmouse

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import java.io.IOException
import java.io.OutputStream
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.math.min
import kotlin.math.pow

/**
 * 蓝牙 RFCOMM 加密点对点传输通道：
 * - 完全绕过校园网 Wi-Fi，不占设备额度、不暴露任何网络端口；
 * - 使用系统已配对记录 + 标准服务 UUID 创建链路加密 RFCOMM 会话；
 * - 采用高优控制帧队列 + 最新 IMU 帧覆盖槽分离调度，避免 120Hz 传感器流阻塞键鼠点击或中文打字。
 */
class BluetoothAirMouseTransport(
    private val context: Context,
    private val callbacks: Callbacks,
) {
    interface Callbacks {
        fun onStateChanged(connected: Boolean, message: String)
        fun onError(message: String)
        fun onConfigJson(jsonText: String)
    }

    private data class PendingBtImu(
        val flags: Int,
        val gx: Float,
        val gy: Float,
        val gz: Float,
        val gravX: Float,
        val gravY: Float,
        val gravZ: Float,
        val dtSeconds: Double,
    )

    private val connectExecutor = Executors.newSingleThreadExecutor()
    private val writeExecutor = Executors.newSingleThreadExecutor()
    private val scheduler = Executors.newSingleThreadScheduledExecutor()

    private val sessionEpoch = AtomicLong(0L)
    private val manualDisconnect = AtomicBoolean(false)
    private val controlQueue = ConcurrentLinkedQueue<ByteArray>()
    private val pendingImu = AtomicReference<PendingBtImu?>(null)
    private val drainScheduled = AtomicBoolean(false)
    private val socketLock = ReentrantLock()

    private var seqCounter = 0L
    private var reconnectAttempt = 0
    private var reconnectTask: ScheduledFuture<*>? = null

    @Volatile
    private var activeSocket: BluetoothSocket? = null

    @Volatile
    private var activeOutput: OutputStream? = null

    @Volatile
    private var currentAddress: String = ""

    @Volatile
    private var currentNameHint: String = ""

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    var isConnecting: Boolean = false
        private set

    fun hasConnectPermission(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.BLUETOOTH_CONNECT,
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    @SuppressLint("MissingPermission")
    fun connect(btAddress: String, btNameHint: String = "") {
        val cleanedAddr = btAddress.trim().uppercase()
        if (cleanedAddr.isEmpty()) {
            callbacks.onError("缺少电脑蓝牙 MAC 地址，请点击「蓝牙」选择已配对电脑")
            return
        }
        if (!hasConnectPermission()) {
            callbacks.onError("尚未授予蓝牙连接权限，请点击顶部「蓝牙」授权后连接")
            return
        }

        val epoch = sessionEpoch.incrementAndGet()
        manualDisconnect.set(false)
        reconnectAttempt = 0
        reconnectTask?.cancel(false)
        currentAddress = cleanedAddr
        currentNameHint = btNameHint
        isConnected = false
        isConnecting = true
        controlQueue.clear()
        pendingImu.set(null)
        closeActiveSocket()

        val displayName = btNameHint.ifEmpty { cleanedAddr }
        callbacks.onStateChanged(false, "正在蓝牙连接 $displayName...")

        connectExecutor.execute {
            openAndServe(cleanedAddr, displayName, epoch)
        }
    }

    fun reconnectIfNeeded(btAddress: String, btNameHint: String = "") {
        if (manualDisconnect.get() || isConnected || isConnecting) return
        connect(btAddress, btNameHint)
    }

    fun disconnect() {
        sessionEpoch.incrementAndGet()
        manualDisconnect.set(true)
        isConnecting = false
        isConnected = false
        reconnectTask?.cancel(false)
        controlQueue.clear()
        pendingImu.set(null)
        closeActiveSocket()
        callbacks.onStateChanged(false, "蓝牙已断开")
    }

    fun release() {
        disconnect()
        connectExecutor.shutdownNow()
        writeExecutor.shutdownNow()
        scheduler.shutdownNow()
    }

    fun sendJson(jsonText: String) {
        if (!isConnected) return
        controlQueue.offer(BtFrameCodec.encodeJsonFrame(jsonText))
        scheduleWriteDrain()
    }

    fun sendImu(
        gx: Float,
        gy: Float,
        gz: Float,
        gravX: Float,
        gravY: Float,
        gravZ: Float,
        dtSeconds: Double,
        flags: Int,
    ) {
        if (!isConnected) return
        pendingImu.set(
            PendingBtImu(
                flags = flags,
                gx = gx,
                gy = gy,
                gz = gz,
                gravX = gravX,
                gravY = gravY,
                gravZ = gravZ,
                dtSeconds = dtSeconds,
            )
        )
        scheduleWriteDrain()
    }

    private fun scheduleWriteDrain() {
        if (drainScheduled.compareAndSet(false, true)) {
            writeExecutor.execute { drainWrites() }
        }
    }

    private fun drainWrites() {
        try {
            while (true) {
                val out = activeOutput ?: break
                val ctrlFrame = controlQueue.poll()
                if (ctrlFrame != null) {
                    out.write(ctrlFrame)
                    out.flush()
                    continue
                }
                val imu = pendingImu.getAndSet(null) ?: break
                seqCounter += 1L
                val imuFrame = BtFrameCodec.encodeImuFrame(
                    seq = seqCounter,
                    flags = imu.flags,
                    gx = imu.gx,
                    gy = imu.gy,
                    gz = imu.gz,
                    gravX = imu.gravX,
                    gravY = imu.gravY,
                    gravZ = imu.gravZ,
                    dtSeconds = imu.dtSeconds,
                )
                out.write(imuFrame)
                out.flush()
            }
        } catch (_: IOException) {
            closeActiveSocket()
        } catch (_: Exception) {
        } finally {
            drainScheduled.set(false)
            if (activeOutput != null && (controlQueue.isNotEmpty() || pendingImu.get() != null)) {
                scheduleWriteDrain()
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun openAndServe(btAddress: String, displayName: String, epoch: Long) {
        if (manualDisconnect.get() || epoch != sessionEpoch.get()) return
        val adapter = (context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter
        if (adapter == null) {
            isConnecting = false
            manualDisconnect.set(true)
            callbacks.onError("此设备不支持蓝牙模块")
            return
        }
        if (!adapter.isEnabled) {
            isConnecting = false
            callbacks.onStateChanged(false, "手机蓝牙未开启，请先打开蓝牙")
            return
        }

        var sock: BluetoothSocket? = null
        try {
            val device = adapter.getRemoteDevice(btAddress)
            sock = device.createRfcommSocketToServiceRecord(
                UUID.fromString(BtFrameCodec.AIR_MOUSE_BT_UUID)
            )
            sock.connect()
            if (epoch != sessionEpoch.get() || manualDisconnect.get()) {
                try {
                    sock.close()
                } catch (_: IOException) {
                }
                return
            }

            socketLock.withLock {
                activeSocket = sock
                activeOutput = sock.outputStream
            }
            seqCounter = 0L
            isConnecting = false
            isConnected = true
            reconnectAttempt = 0
            callbacks.onStateChanged(true, "蓝牙已连接 $displayName")

            val input = sock.inputStream
            while (epoch == sessionEpoch.get() && !manualDisconnect.get()) {
                val frame = BtFrameCodec.readFrame(input) ?: break
                val (ftype, payload) = frame
                if (ftype == BtFrameCodec.FRAME_JSON && payload.isNotEmpty()) {
                    callbacks.onConfigJson(String(payload, Charsets.UTF_8))
                }
            }
        } catch (_: SecurityException) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            callbacks.onError("缺少蓝牙连接权限，请在系统设置授权后重试")
            return
        } catch (_: IllegalArgumentException) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            callbacks.onError("蓝牙 MAC 地址格式无效: $btAddress")
            return
        } catch (_: IOException) {
            // 连接断开或服务端未就绪，交由统一重连逻辑处理
        } finally {
            closeActiveSocket()
            if (epoch == sessionEpoch.get()) {
                isConnecting = false
                isConnected = false
                if (!manualDisconnect.get()) {
                    scheduleReconnect(epoch)
                }
            }
        }
    }

    private fun scheduleReconnect(epoch: Long) {
        if (epoch != sessionEpoch.get() || manualDisconnect.get()) return
        val addr = currentAddress
        if (addr.isEmpty()) return
        val delayMs = min(5000.0, 800.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
        reconnectAttempt += 1
        callbacks.onStateChanged(false, "蓝牙已断开，${delayMs / 1000.0}s 后重连...")
        reconnectTask?.cancel(false)
        reconnectTask = scheduler.schedule(
            {
                if (epoch == sessionEpoch.get() && !manualDisconnect.get()) {
                    isConnecting = true
                    connectExecutor.execute {
                        openAndServe(addr, currentNameHint.ifEmpty { addr }, epoch)
                    }
                }
            },
            delayMs,
            TimeUnit.MILLISECONDS,
        )
    }

    private fun closeActiveSocket() {
        socketLock.withLock {
            val s = activeSocket
            activeSocket = null
            activeOutput = null
            if (s != null) {
                try {
                    s.close()
                } catch (_: IOException) {
                }
            }
        }
    }
}
