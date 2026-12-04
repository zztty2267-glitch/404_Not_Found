package com.convenientbox.airmouse

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.io.IOException
import java.io.OutputStream
import java.util.UUID
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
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
        fun onStateChanged(connected: Boolean, connecting: Boolean, message: String)
        fun onError(message: String)
        fun onConfigJson(jsonText: String)
    }

    companion object {
        fun isPermissionGranted(context: Context): Boolean {
            return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                ContextCompat.checkSelfPermission(
                    context,
                    Manifest.permission.BLUETOOTH_CONNECT,
                ) == PackageManager.PERMISSION_GRANTED
            } else {
                true
            }
        }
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
    private val released = AtomicBoolean(false)
    private val controlQueue = ConcurrentLinkedQueue<ByteArray>()
    private val pendingImu = AtomicReference<PendingBtImu?>(null)
    private val drainScheduled = AtomicBoolean(false)
    private val socketLock = ReentrantLock()
    private val reconnectLock = Any()

    private val seqCounter = AtomicLong(0L)
    private var reconnectAttempt = 0
    private var reconnectTask: ScheduledFuture<*>? = null
    private var heartbeatTask: ScheduledFuture<*>? = null

    @Volatile
    private var activeSocket: BluetoothSocket? = null

    @Volatile
    private var activeOutput: OutputStream? = null

    @Volatile
    private var currentAddress: String = ""

    @Volatile
    private var currentNameHint: String = ""

    @Volatile
    private var currentAuthToken: String = ""

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    var isConnecting: Boolean = false
        private set

    fun hasConnectPermission(): Boolean = isPermissionGranted(context)

    private fun safeExecuteConnect(task: () -> Unit) {
        if (released.get() || connectExecutor.isShutdown) return
        try {
            connectExecutor.execute(task)
        } catch (_: RejectedExecutionException) {
        }
    }

    private fun safeExecuteWrite(task: () -> Unit) {
        if (released.get() || writeExecutor.isShutdown) return
        try {
            writeExecutor.execute(task)
        } catch (_: RejectedExecutionException) {
            drainScheduled.set(false)
        }
    }

    private fun safeSchedule(delayMs: Long, task: () -> Unit): ScheduledFuture<*>? {
        if (released.get() || scheduler.isShutdown) return null
        return try {
            scheduler.schedule(task, delayMs, TimeUnit.MILLISECONDS)
        } catch (_: RejectedExecutionException) {
            null
        }
    }

    private fun stopHeartbeat() {
        synchronized(reconnectLock) {
            heartbeatTask?.cancel(false)
            heartbeatTask = null
        }
    }

    private fun startHeartbeat(epoch: Long) {
        stopHeartbeat()
        if (released.get() || scheduler.isShutdown) return
        try {
            synchronized(reconnectLock) {
                heartbeatTask = scheduler.scheduleWithFixedDelay(
                    {
                        if (!released.get() && epoch == sessionEpoch.get() && isConnected) {
                            controlQueue.offer(BtFrameCodec.encodeFrame(BtFrameCodec.FRAME_PING))
                            scheduleWriteDrain()
                        }
                    },
                    10_000L,
                    10_000L,
                    TimeUnit.MILLISECONDS,
                )
            }
        } catch (_: RejectedExecutionException) {
        }
    }

    @SuppressLint("MissingPermission")
    fun connect(btAddress: String, btNameHint: String = "", authToken: String = "") {
        if (released.get()) return
        val cleanedAddr = PairingConfig.formatCompactMac(btAddress)
        if (cleanedAddr.isEmpty()) {
            manualDisconnect.set(true)
            isConnecting = false
            isConnected = false
            callbacks.onError("缺少有效的电脑蓝牙 MAC 地址，请点击「蓝牙」选择已配对电脑")
            return
        }
        if (!hasConnectPermission()) {
            manualDisconnect.set(true)
            isConnecting = false
            isConnected = false
            callbacks.onError("尚未授予蓝牙连接权限，请点击顶部「蓝牙」授权后连接")
            return
        }

        val epoch = sessionEpoch.incrementAndGet()
        manualDisconnect.set(false)
        synchronized(reconnectLock) {
            reconnectAttempt = 0
            reconnectTask?.cancel(false)
            reconnectTask = null
        }
        stopHeartbeat()
        currentAddress = cleanedAddr
        currentNameHint = btNameHint
        currentAuthToken = authToken.trim()
        isConnected = false
        isConnecting = true
        controlQueue.clear()
        pendingImu.set(null)
        closeActiveSocket()

        val displayName = btNameHint.ifEmpty { cleanedAddr }
        callbacks.onStateChanged(false, true, "正在蓝牙连接 $displayName...")

        safeExecuteConnect {
            openAndServe(cleanedAddr, displayName, epoch)
        }
    }

    fun reconnectIfNeeded(btAddress: String, btNameHint: String = "", authToken: String = "") {
        if (released.get() || manualDisconnect.get() || isConnected || isConnecting) return
        connect(btAddress, btNameHint, authToken)
    }

    fun disconnect(notifyState: Boolean = true) {
        sessionEpoch.incrementAndGet()
        manualDisconnect.set(true)
        isConnecting = false
        isConnected = false
        synchronized(reconnectLock) {
            reconnectTask?.cancel(false)
            reconnectTask = null
        }
        stopHeartbeat()
        controlQueue.clear()
        pendingImu.set(null)
        closeActiveSocket()
        if (notifyState && !released.get()) {
            callbacks.onStateChanged(false, false, "蓝牙已断开")
        }
    }

    fun release() {
        released.set(true)
        disconnect(notifyState = false)
        connectExecutor.shutdownNow()
        writeExecutor.shutdownNow()
        scheduler.shutdownNow()
    }

    fun sendJson(jsonText: String) {
        if (!isConnected || released.get()) return
        val payload = jsonText.toByteArray(Charsets.UTF_8)
        if (payload.size > BtFrameCodec.MAX_PAYLOAD_BYTES) return
        controlQueue.offer(BtFrameCodec.encodeFrame(BtFrameCodec.FRAME_JSON, payload))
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
        if (released.get()) return
        if (drainScheduled.compareAndSet(false, true)) {
            safeExecuteWrite { drainWrites() }
        }
    }

    private fun drainWrites() {
        try {
            while (!released.get()) {
                val out = activeOutput ?: break
                val ctrlFrame = controlQueue.poll()
                if (ctrlFrame != null) {
                    out.write(ctrlFrame)
                    out.flush()
                    continue
                }
                val imu = pendingImu.getAndSet(null) ?: break
                val seq = seqCounter.incrementAndGet()
                val imuFrame = BtFrameCodec.encodeImuFrame(
                    seq = seq,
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
            if (!released.get() && activeOutput != null && (controlQueue.isNotEmpty() || pendingImu.get() != null)) {
                scheduleWriteDrain()
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun openAndServe(btAddress: String, displayName: String, epoch: Long) {
        if (released.get() || manualDisconnect.get() || epoch != sessionEpoch.get()) return
        val adapter = (context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter
        if (adapter == null) {
            isConnecting = false
            manualDisconnect.set(true)
            callbacks.onError("此设备不支持蓝牙模块")
            return
        }
        if (!adapter.isEnabled) {
            isConnecting = false
            callbacks.onStateChanged(false, false, "手机蓝牙未开启，请先打开蓝牙")
            return
        }

        var sock: BluetoothSocket? = null
        try {
            val device = adapter.getRemoteDevice(btAddress)
            if (device.bondState != BluetoothDevice.BOND_BONDED) {
                isConnecting = false
                isConnected = false
                manualDisconnect.set(true)
                callbacks.onError("电脑尚未与手机完成蓝牙系统配对，请先在系统蓝牙配对后重试")
                return
            }
            sock = device.createRfcommSocketToServiceRecord(
                UUID.fromString(BtFrameCodec.AIR_MOUSE_BT_UUID)
            )
            // 先在锁内登记 activeSocket，确保握手阻塞期间 disconnect()/切换设备可立即关闭 socket 打断 connect()
            val registered = socketLock.withLock {
                if (released.get() || epoch != sessionEpoch.get() || manualDisconnect.get()) {
                    false
                } else {
                    activeSocket = sock
                    true
                }
            }
            if (!registered) {
                try {
                    sock.close()
                } catch (_: IOException) {
                }
                return
            }

            sock.connect()
            if (released.get() || epoch != sessionEpoch.get() || manualDisconnect.get()) {
                closeActiveSocket()
                return
            }

            socketLock.withLock {
                if (activeSocket !== sock || epoch != sessionEpoch.get() || manualDisconnect.get()) {
                    return
                }
                activeOutput = sock.outputStream
            }
            seqCounter.set(0L)
            isConnecting = false
            isConnected = true
            synchronized(reconnectLock) {
                reconnectAttempt = 0
            }

            // 若二维码携带配对令牌，首帧发送应用层 auth 校验握手
            val authToken = currentAuthToken
            if (authToken.isNotEmpty()) {
                val authPayload = JSONObject().put("type", "auth").put("token", authToken).toString()
                controlQueue.offer(BtFrameCodec.encodeJsonFrame(authPayload))
                scheduleWriteDrain()
            }

            startHeartbeat(epoch)
            callbacks.onStateChanged(true, false, "蓝牙已连接 $displayName")

            val input = sock.inputStream
            while (!released.get() && epoch == sessionEpoch.get() && !manualDisconnect.get()) {
                val frame = BtFrameCodec.readFrame(input) ?: break
                val (ftype, payload) = frame
                when (ftype) {
                    BtFrameCodec.FRAME_PING -> {
                        controlQueue.offer(BtFrameCodec.encodeFrame(BtFrameCodec.FRAME_PONG))
                        scheduleWriteDrain()
                    }

                    BtFrameCodec.FRAME_JSON -> {
                        if (payload.isNotEmpty()) {
                            val jsonStr = String(payload, Charsets.UTF_8)
                            val authErrReason = parseAuthErrorReason(jsonStr)
                            if (authErrReason != null) {
                                manualDisconnect.set(true)
                                isConnecting = false
                                isConnected = false
                                callbacks.onError(authErrReason)
                                break
                            }
                            callbacks.onConfigJson(jsonStr)
                        }
                    }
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
            stopHeartbeat()
            closeActiveSocket()
            if (epoch == sessionEpoch.get()) {
                isConnecting = false
                isConnected = false
                if (!manualDisconnect.get() && !released.get()) {
                    scheduleReconnect(epoch)
                }
            }
        }
    }

    private fun parseAuthErrorReason(jsonText: String): String? {
        return try {
            val obj = JSONObject(jsonText)
            if (obj.optString("type") == "auth_error") {
                obj.optString("reason").ifBlank { "蓝牙配对令牌校验失败，请重新扫码配对" }
            } else {
                null
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun scheduleReconnect(epoch: Long) {
        if (released.get() || epoch != sessionEpoch.get() || manualDisconnect.get()) return
        val addr = currentAddress
        if (addr.isEmpty()) return
        val delayMs: Long
        synchronized(reconnectLock) {
            delayMs = min(5000.0, 800.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
            reconnectAttempt += 1
            reconnectTask?.cancel(false)
            callbacks.onStateChanged(false, false, "蓝牙已断开，${delayMs / 1000.0}s 后重连...")
            reconnectTask = safeSchedule(delayMs) {
                if (!released.get() && epoch == sessionEpoch.get() && !manualDisconnect.get()) {
                    isConnecting = true
                    callbacks.onStateChanged(false, true, "正在蓝牙重连 ${currentNameHint.ifEmpty { addr }}...")
                    safeExecuteConnect {
                        openAndServe(addr, currentNameHint.ifEmpty { addr }, epoch)
                    }
                }
            }
        }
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
