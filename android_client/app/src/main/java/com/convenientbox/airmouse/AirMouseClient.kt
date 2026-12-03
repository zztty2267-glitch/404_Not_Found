package com.convenientbox.airmouse

import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.URLEncoder
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.min
import kotlin.math.pow

/**
 * PC 服务端双通道客户端：
 * - WebSocket 控制通道（按键、滚轮、中文文本、快捷键、配置同步），带 Epoch 防旧连接竞态
 * - 单线程 UDP 数据报通道（120Hz 高频 IMU 帧，最新帧覆盖防积压、断网自动重建套接字）
 */
class AirMouseClient(
    private val listener: Listener,
) {
    interface Listener {
        fun onConnectionStateChanged(connected: Boolean, message: String)
        fun onAuthError(message: String)
        fun onServerConfigReceived(sensitivity: Int?, freeMode: Boolean?)
    }

    private data class PendingImu(
        val flags: Int,
        val gx: Float,
        val gy: Float,
        val gz: Float,
        val gravX: Float,
        val gravY: Float,
        val gravZ: Float,
        val dtSeconds: Double,
    )

    private val mainHandler = Handler(Looper.getMainLooper())
    private val httpClient = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .connectTimeout(4, TimeUnit.SECONDS)
        .build()

    private val udpExecutor = Executors.newSingleThreadExecutor()
    private val scheduler = Executors.newSingleThreadScheduledExecutor()
    private val connectionEpoch = AtomicLong(0L)
    private val manualDisconnect = AtomicBoolean(false)
    private val pendingImu = AtomicReference<PendingImu?>(null)
    private val udpDrainScheduled = AtomicBoolean(false)

    // 仅在 udpExecutor 单线程内读写，保证发送序列号严格单调递增不乱序
    private var udpSeqCounter = 0L

    @Volatile
    private var currentConfig: PairingConfig? = null

    @Volatile
    private var sessionKey: ByteArray = ByteArray(0)

    @Volatile
    private var udpAddress: InetAddress? = null

    @Volatile
    private var udpSocket: DatagramSocket? = null

    @Volatile
    private var webSocket: WebSocket? = null

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    var isConnecting: Boolean = false
        private set

    private var reconnectAttempt = 0
    private var reconnectTask: ScheduledFuture<*>? = null

    fun connect(config: PairingConfig) {
        val epoch = connectionEpoch.incrementAndGet()
        manualDisconnect.set(false)
        isConnecting = true
        isConnected = false
        reconnectAttempt = 0
        reconnectTask?.cancel(false)
        currentConfig = config
        sessionKey = ImuPacketCodec.deriveSessionKey(config.token)
        pendingImu.set(null)
        closeSocketsOnly()

        udpExecutor.execute {
            if (epoch != connectionEpoch.get()) return@execute
            recreateUdpSocket(config.ip)
        }
        openWebSocket(config, epoch)
    }

    /**
     * 仅在未主动断开且当前既未连接也未正在握手中时恢复连接（供 onResume 幂等调用）。
     */
    fun reconnectIfNeeded(config: PairingConfig) {
        if (manualDisconnect.get() || isConnected || isConnecting) return
        connect(config)
    }

    fun disconnect() {
        connectionEpoch.incrementAndGet()
        manualDisconnect.set(true)
        isConnecting = false
        reconnectTask?.cancel(false)
        pendingImu.set(null)
        closeSocketsOnly()
        isConnected = false
        notifyState(false, "未连接")
    }

    fun release() {
        disconnect()
        udpExecutor.shutdownNow()
        scheduler.shutdownNow()
        httpClient.dispatcher.executorService.shutdown()
    }

    private fun recreateUdpSocket(ip: String) {
        try {
            udpSocket?.close()
        } catch (_: Exception) {
        }
        udpSocket = null
        try {
            udpAddress = InetAddress.getByName(ip)
            udpSocket = DatagramSocket()
            udpSeqCounter = 0L
        } catch (_: Exception) {
            udpAddress = null
            udpSocket = null
        }
    }

    private fun openWebSocket(config: PairingConfig, epoch: Long) {
        if (manualDisconnect.get() || epoch != connectionEpoch.get()) return
        isConnecting = true
        notifyState(false, "正在连接 ${config.ip}...")
        val encodedToken = URLEncoder.encode(config.token, "UTF-8")
        val url = "ws://${config.ip}:${config.httpPort}/ws?token=$encodedToken"
        val request = Request.Builder().url(url).build()

        lateinit var newSocket: WebSocket
        newSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            private fun isStale(): Boolean {
                return epoch != connectionEpoch.get() || webSocket !== newSocket
            }

            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (isStale()) {
                    webSocket.close(1000, "stale")
                    return
                }
                isConnecting = false
                isConnected = true
                reconnectAttempt = 0
                udpExecutor.execute {
                    if (epoch == connectionEpoch.get()) {
                        recreateUdpSocket(config.ip)
                    }
                }
                notifyState(true, "已连接 ${config.ip}")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (isStale()) return
                try {
                    val obj = JSONObject(text)
                    if (obj.optString("type") == "config") {
                        val data = obj.optJSONObject("data")
                        val sens = if (data != null && data.has("sensitivity")) {
                            data.optDouble("sensitivity", 950.0).toInt()
                        } else null
                        val free = if (data != null && data.has("free_mode")) {
                            data.optBoolean("free_mode")
                        } else null
                        mainHandler.post { listener.onServerConfigReceived(sens, free) }
                    }
                } catch (_: Exception) {
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (isStale()) return
                isConnecting = false
                isConnected = false
                if (!manualDisconnect.get()) {
                    scheduleReconnect(epoch)
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (isStale()) return
                isConnecting = false
                isConnected = false
                if (response?.code == 403) {
                    manualDisconnect.set(true)
                    mainHandler.post { listener.onAuthError("Token 失效或错误，请重新扫码") }
                    return
                }
                if (!manualDisconnect.get()) {
                    scheduleReconnect(epoch)
                }
            }
        })
        webSocket = newSocket
    }

    private fun scheduleReconnect(epoch: Long) {
        val cfg = currentConfig ?: return
        if (epoch != connectionEpoch.get()) return
        val delayMs = min(5000.0, 600.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
        reconnectAttempt += 1
        notifyState(false, "已断开，${delayMs / 1000.0}s 后重连...")
        reconnectTask?.cancel(false)
        reconnectTask = scheduler.schedule(
            { openWebSocket(cfg, epoch) },
            delayMs,
            TimeUnit.MILLISECONDS,
        )
    }

    private fun closeSocketsOnly() {
        val oldWs = webSocket
        webSocket = null
        try {
            oldWs?.close(1000, "client reset")
        } catch (_: Exception) {
        }
        udpExecutor.execute {
            try {
                udpSocket?.close()
            } catch (_: Exception) {
            }
            udpSocket = null
        }
    }

    private fun notifyState(connected: Boolean, msg: String) {
        mainHandler.post { listener.onConnectionStateChanged(connected, msg) }
    }

    private fun sendJson(payload: JSONObject) {
        webSocket?.send(payload.toString())
    }

    fun sendImu(
        gx: Float,
        gy: Float,
        gz: Float,
        gravX: Float,
        gravY: Float,
        gravZ: Float,
        dtSeconds: Double,
        clutchActive: Boolean,
        freeMode: Boolean,
    ) {
        if (!isConnected) return
        val cfg = currentConfig ?: return
        val key = sessionKey
        if (key.isEmpty()) return

        var flags = 0
        if (clutchActive) flags = flags or ImuPacketCodec.FLAG_CLUTCH_ACTIVE
        if (freeMode) flags = flags or ImuPacketCodec.FLAG_FREE_MODE

        pendingImu.set(
            PendingImu(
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
        if (udpDrainScheduled.compareAndSet(false, true)) {
            udpExecutor.execute { drainPendingUdp(cfg.ip, cfg.udpPort, key) }
        }
    }

    private fun drainPendingUdp(ip: String, udpPort: Int, key: ByteArray) {
        try {
            while (true) {
                val item = pendingImu.getAndSet(null) ?: break
                var sock = udpSocket
                var addr = udpAddress
                if (sock == null || sock.isClosed || addr == null) {
                    recreateUdpSocket(ip)
                    sock = udpSocket
                    addr = udpAddress
                }
                if (sock == null || addr == null) continue

                udpSeqCounter += 1L
                val pkt = ImuPacketCodec.packImuPacket(
                    seq = udpSeqCounter,
                    flags = item.flags,
                    gx = item.gx,
                    gy = item.gy,
                    gz = item.gz,
                    gravX = item.gravX,
                    gravY = item.gravY,
                    gravZ = item.gravZ,
                    dtSeconds = item.dtSeconds,
                    sessionKey = key,
                )
                try {
                    sock.send(DatagramPacket(pkt, pkt.size, addr, udpPort))
                } catch (_: IOException) {
                    // 切网或底层网络切换导致旧套接字失效时，立即自愈重建
                    recreateUdpSocket(ip)
                }
            }
        } catch (_: Exception) {
        } finally {
            udpDrainScheduled.set(false)
            if (pendingImu.get() != null && udpDrainScheduled.compareAndSet(false, true)) {
                udpExecutor.execute { drainPendingUdp(ip, udpPort, key) }
            }
        }
    }

    fun sendTouchMove(dx: Float, dy: Float) {
        sendJson(
            JSONObject()
                .put("type", "touch_move")
                .put("dx", dx.toDouble())
                .put("dy", dy.toDouble())
        )
    }

    fun sendMouseButton(button: String, action: String) {
        sendJson(
            JSONObject()
                .put("type", "mouse_button")
                .put("button", button)
                .put("action", action)
        )
    }

    fun sendWheel(dy: Int, dx: Int = 0) {
        sendJson(
            JSONObject()
                .put("type", "wheel")
                .put("dy", dy)
                .put("dx", dx)
        )
    }

    fun sendText(text: String) {
        if (text.isEmpty()) return
        sendJson(
            JSONObject()
                .put("type", "text")
                .put("text", text)
        )
    }

    fun sendKeyCombo(name: String) {
        sendJson(
            JSONObject()
                .put("type", "key_combo")
                .put("name", name)
        )
    }

    fun sendRecenter() {
        sendJson(JSONObject().put("type", "recenter"))
    }

    fun sendConfigUpdate(
        sensitivity: Int? = null,
        freeMode: Boolean? = null,
        invertX: Boolean? = null,
        invertY: Boolean? = null,
    ) {
        val data = JSONObject()
        if (sensitivity != null) data.put("sensitivity", sensitivity)
        if (freeMode != null) data.put("free_mode", freeMode)
        if (invertX != null) data.put("invert_x", invertX)
        if (invertY != null) data.put("invert_y", invertY)
        if (data.length() > 0) {
            sendJson(JSONObject().put("type", "config").put("data", data))
        }
    }
}
