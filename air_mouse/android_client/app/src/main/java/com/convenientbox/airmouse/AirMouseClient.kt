package com.convenientbox.airmouse

import android.content.Context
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
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager
import kotlin.math.min
import kotlin.math.pow

/**
 * PC 服务端安全双模客户端（蓝牙 RFCOMM 主力 + WSS 证书钉扎加密 Wi-Fi 备选）：
 * - 蓝牙模式下完全零网络依赖（不走校园网），通过点对点蓝牙链路加密传输 IMU 与控制帧；
 * - Wi-Fi 模式下强制使用 wss:// + SHA-256 叶证书指纹钉扎 + Authorization Bearer 请求头鉴权，
 *   彻底杜绝明文 WebSocket 控制与 URL Token 嗅探；配合 39 字节 HMAC-SHA256 认证 UDP 流实现高帧率跟手体验。
 */
class AirMouseClient(
    context: Context,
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

    private val appContext = context.applicationContext
    private val mainHandler = Handler(Looper.getMainLooper())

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

    private var pinnedHttpClient: OkHttpClient? = null
    private var pinnedClientKey: String = ""

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    var isConnecting: Boolean = false
        private set

    private var reconnectAttempt = 0
    private var reconnectTask: ScheduledFuture<*>? = null

    private val btTransport = BluetoothAirMouseTransport(
        appContext,
        object : BluetoothAirMouseTransport.Callbacks {
            override fun onStateChanged(connected: Boolean, message: String) {
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                isConnected = connected
                isConnecting = !connected && message.contains("正在")
                notifyState(connected, message)
            }

            override fun onError(message: String) {
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                isConnecting = false
                isConnected = false
                mainHandler.post { listener.onAuthError(message) }
            }

            override fun onConfigJson(jsonText: String) {
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                handleServerTextMessage(jsonText)
            }
        },
    )

    fun connect(config: PairingConfig) {
        val epoch = connectionEpoch.incrementAndGet()
        manualDisconnect.set(false)
        reconnectAttempt = 0
        reconnectTask?.cancel(false)
        currentConfig = config
        pendingImu.set(null)

        if (config.isBluetooth) {
            isConnecting = true
            isConnected = false
            sessionKey = ByteArray(0)
            closeSocketsOnly()
            btTransport.connect(config.btAddress, config.btName)
            return
        }

        btTransport.disconnect()
        val pinHex = config.normalizedCertPin
        if (pinHex.isEmpty()) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            closeSocketsOnly()
            mainHandler.post {
                listener.onAuthError("缺少 TLS 证书指纹（拒绝不安全明文连接），请重新扫码或补全指纹")
            }
            return
        }

        isConnecting = true
        isConnected = false
        sessionKey = ImuPacketCodec.deriveSessionKey(config.token)
        closeSocketsOnly()

        udpExecutor.execute {
            if (epoch != connectionEpoch.get()) return@execute
            recreateUdpSocket(config.ip)
        }
        openWebSocket(config, pinHex, epoch)
    }

    /**
     * 仅在未主动断开且当前既未连接也未正在握手中时恢复连接（供 onResume 幂等调用）。
     */
    fun reconnectIfNeeded(config: PairingConfig) {
        if (manualDisconnect.get() || isConnected || isConnecting) return
        if (config.isBluetooth) {
            currentConfig = config
            btTransport.reconnectIfNeeded(config.btAddress, config.btName)
            return
        }
        connect(config)
    }

    fun disconnect() {
        connectionEpoch.incrementAndGet()
        manualDisconnect.set(true)
        isConnecting = false
        reconnectTask?.cancel(false)
        pendingImu.set(null)
        btTransport.disconnect()
        closeSocketsOnly()
        isConnected = false
        notifyState(false, "未连接")
    }

    fun release() {
        disconnect()
        btTransport.release()
        udpExecutor.shutdownNow()
        scheduler.shutdownNow()
        releasePinnedClient()
    }

    private fun releasePinnedClient() {
        val old = pinnedHttpClient
        pinnedHttpClient = null
        pinnedClientKey = ""
        if (old != null) {
            try {
                old.dispatcher.executorService.shutdown()
                old.connectionPool.evictAll()
            } catch (_: Exception) {
            }
        }
    }

    private fun hexToBytes(hex: String): ByteArray {
        val out = ByteArray(hex.length / 2)
        for (i in out.indices) {
            val hi = Character.digit(hex[i * 2], 16)
            val lo = Character.digit(hex[i * 2 + 1], 16)
            out[i] = ((hi shl 4) or lo).toByte()
        }
        return out
    }

    private fun buildPinnedOkHttpClient(expectedSha256Hex: String, expectedHost: String): OkHttpClient {
        val key = "$expectedHost|$expectedSha256Hex"
        pinnedHttpClient?.let { existing ->
            if (pinnedClientKey == key) return existing
        }
        releasePinnedClient()

        val expectedDigest = hexToBytes(expectedSha256Hex)
        val sha256 = MessageDigest.getInstance("SHA-256")
        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) = Unit

            override fun checkServerTrusted(chain: Array<out X509Certificate>, authType: String) {
                if (chain.isEmpty()) {
                    throw CertificateException("服务端未提供 TLS 证书")
                }
                chain[0].checkValidity()
                val actualDigest = synchronized(sha256) {
                    sha256.reset()
                    sha256.digest(chain[0].encoded)
                }
                if (!MessageDigest.isEqual(actualDigest, expectedDigest)) {
                    throw CertificateException("服务端 TLS 证书 SHA-256 指纹不匹配，疑似中间人劫持")
                }
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }

        val sslContext = SSLContext.getInstance("TLS")
        sslContext.init(null, arrayOf<TrustManager>(trustManager), null)
        val hostVerifier = HostnameVerifier { hostname, _ ->
            hostname.equals(expectedHost, ignoreCase = true)
        }

        val client = OkHttpClient.Builder()
            .pingInterval(15, TimeUnit.SECONDS)
            .connectTimeout(4, TimeUnit.SECONDS)
            .sslSocketFactory(sslContext.socketFactory, trustManager)
            .hostnameVerifier(hostVerifier)
            .build()
        pinnedHttpClient = client
        pinnedClientKey = key
        return client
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

    private fun openWebSocket(config: PairingConfig, pinHex: String, epoch: Long) {
        if (manualDisconnect.get() || epoch != connectionEpoch.get()) return
        isConnecting = true
        notifyState(false, "正在加密连接 ${config.ip}...")

        val client = try {
            buildPinnedOkHttpClient(pinHex, config.ip)
        } catch (exc: Exception) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            mainHandler.post { listener.onAuthError("TLS 安全上下文初始化失败: ${exc.message}") }
            return
        }

        // 强制 wss:// 加密通道，并通过 Authorization Bearer 请求头鉴权（绝不在 URL 暴露 Token）
        val url = "wss://${config.ip}:${config.httpsPort}/ws"
        val request = Request.Builder()
            .url(url)
            .addHeader("Authorization", "Bearer ${config.token}")
            .build()

        lateinit var newSocket: WebSocket
        newSocket = client.newWebSocket(request, object : WebSocketListener() {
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
                notifyState(true, "已加密连接 ${config.ip}")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (isStale()) return
                handleServerTextMessage(text)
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
                if (response?.code == 403 || response?.code == 426) {
                    manualDisconnect.set(true)
                    mainHandler.post { listener.onAuthError("认证或安全协议校验失败，请重新扫码") }
                    return
                }
                if (t is CertificateException || t.cause is CertificateException) {
                    manualDisconnect.set(true)
                    mainHandler.post { listener.onAuthError("证书指纹核验失败（PC 已重启重签证书或存在劫持），请重新扫码") }
                    return
                }
                if (!manualDisconnect.get()) {
                    scheduleReconnect(epoch)
                }
            }
        })
        webSocket = newSocket
    }

    private fun handleServerTextMessage(text: String) {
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

    private fun scheduleReconnect(epoch: Long) {
        val cfg = currentConfig ?: return
        if (cfg.isBluetooth || epoch != connectionEpoch.get()) return
        val pinHex = cfg.normalizedCertPin
        if (pinHex.isEmpty()) return

        val delayMs = min(5000.0, 600.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
        reconnectAttempt += 1
        notifyState(false, "已断开，${delayMs / 1000.0}s 后重连...")
        reconnectTask?.cancel(false)
        reconnectTask = scheduler.schedule(
            { openWebSocket(cfg, pinHex, epoch) },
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
        val cfg = currentConfig
        if (cfg?.isBluetooth == true) {
            btTransport.sendJson(payload.toString())
        } else {
            webSocket?.send(payload.toString())
        }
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

        var flags = 0
        if (clutchActive) flags = flags or ImuPacketCodec.FLAG_CLUTCH_ACTIVE
        if (freeMode) flags = flags or ImuPacketCodec.FLAG_FREE_MODE

        if (cfg.isBluetooth) {
            btTransport.sendImu(gx, gy, gz, gravX, gravY, gravZ, dtSeconds, flags)
            return
        }

        val key = sessionKey
        if (key.isEmpty()) return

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
