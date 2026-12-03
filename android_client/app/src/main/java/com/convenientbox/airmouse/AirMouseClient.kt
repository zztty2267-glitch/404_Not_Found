package com.convenientbox.airmouse

import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.URLEncoder
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.min
import kotlin.math.pow

/**
 * PC 服务端双通道客户端：
 * - WebSocket 控制通道（按键、滚轮、中文文本、快捷键、配置同步）
 * - 单线程 UDP 数据报通道（120Hz 高频 IMU 帧，零队头阻塞）
 */
class AirMouseClient(
    private val listener: Listener,
) {
    interface Listener {
        fun onConnectionStateChanged(connected: Boolean, message: String)
        fun onAuthError(message: String)
        fun onServerConfigReceived(sensitivity: Int?, freeMode: Boolean?)
    }

    private val mainHandler = Handler(Looper.getMainLooper())
    private val httpClient = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .connectTimeout(4, TimeUnit.SECONDS)
        .build()

    private val udpExecutor = Executors.newSingleThreadExecutor()
    private val scheduler = Executors.newSingleThreadScheduledExecutor()
    private val udpSeq = AtomicLong(0L)
    private val manualDisconnect = AtomicBoolean(false)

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

    private var reconnectAttempt = 0
    private var reconnectTask: ScheduledFuture<*>? = null

    fun connect(config: PairingConfig) {
        manualDisconnect.set(false)
        reconnectAttempt = 0
        reconnectTask?.cancel(false)
        currentConfig = config
        sessionKey = ImuPacketCodec.deriveSessionKey(config.token)
        closeSocketsOnly()

        udpExecutor.execute {
            try {
                udpAddress = InetAddress.getByName(config.ip)
                udpSocket = DatagramSocket()
                udpSeq.set(0L)
            } catch (_: Exception) {
                udpAddress = null
            }
        }
        openWebSocket(config)
    }

    fun disconnect() {
        manualDisconnect.set(true)
        reconnectTask?.cancel(false)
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

    private fun openWebSocket(config: PairingConfig) {
        if (manualDisconnect.get()) return
        notifyState(false, "正在连接 ${config.ip}...")
        val encodedToken = URLEncoder.encode(config.token, "UTF-8")
        val url = "ws://${config.ip}:${config.httpPort}/ws?token=$encodedToken"
        val request = Request.Builder().url(url).build()
        webSocket = httpClient.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                isConnected = true
                reconnectAttempt = 0
                notifyState(true, "已连接 ${config.ip}")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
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
                isConnected = false
                if (!manualDisconnect.get()) {
                    scheduleReconnect()
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                isConnected = false
                if (response?.code == 403) {
                    manualDisconnect.set(true)
                    mainHandler.post { listener.onAuthError("Token 失效或错误，请重新扫码") }
                    return
                }
                if (!manualDisconnect.get()) {
                    scheduleReconnect()
                }
            }
        })
    }

    private fun scheduleReconnect() {
        val cfg = currentConfig ?: return
        val delayMs = min(5000.0, 600.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
        reconnectAttempt += 1
        notifyState(false, "已断开，${delayMs / 1000.0}s 后重连...")
        reconnectTask?.cancel(false)
        reconnectTask = scheduler.schedule({ openWebSocket(cfg) }, delayMs, TimeUnit.MILLISECONDS)
    }

    private fun closeSocketsOnly() {
        try {
            webSocket?.close(1000, "client reset")
        } catch (_: Exception) {
        }
        webSocket = null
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
        val cfg = currentConfig ?: return
        val key = sessionKey
        if (key.isEmpty()) return
        val seq = udpSeq.incrementAndGet()
        var flags = 0
        if (clutchActive) flags = flags or ImuPacketCodec.FLAG_CLUTCH_ACTIVE
        if (freeMode) flags = flags or ImuPacketCodec.FLAG_FREE_MODE

        udpExecutor.execute {
            val sock = udpSocket ?: return@execute
            val addr = udpAddress ?: return@execute
            try {
                val pkt = ImuPacketCodec.packImuPacket(
                    seq = seq,
                    flags = flags,
                    gx = gx,
                    gy = gy,
                    gz = gz,
                    gravX = gravX,
                    gravY = gravY,
                    gravZ = gravZ,
                    dtSeconds = dtSeconds,
                    sessionKey = key,
                )
                sock.send(DatagramPacket(pkt, pkt.size, addr, cfg.udpPort))
            } catch (_: Exception) {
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
