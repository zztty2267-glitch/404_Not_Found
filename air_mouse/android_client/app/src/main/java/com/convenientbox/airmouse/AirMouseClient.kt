package com.convenientbox.airmouse

import android.content.Context
import android.os.Handler
import android.os.Looper
import okhttp3.ConnectionSpec
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.internal.tls.OkHostnameVerifier
import org.json.JSONObject
import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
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
    private val released = AtomicBoolean(false)
    private val pendingImu = AtomicReference<PendingImu?>(null)
    private val udpDrainScheduled = AtomicBoolean(false)
    private val clientLock = Any()
    private val reconnectLock = Any()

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

    private fun safeExecuteUdp(task: () -> Unit) {
        if (released.get() || udpExecutor.isShutdown) return
        try {
            udpExecutor.execute(task)
        } catch (_: RejectedExecutionException) {
            udpDrainScheduled.set(false)
        }
    }

    private fun safeScheduleReconnect(delayMs: Long, task: () -> Unit): ScheduledFuture<*>? {
        if (released.get() || scheduler.isShutdown) return null
        return try {
            scheduler.schedule(task, delayMs, TimeUnit.MILLISECONDS)
        } catch (_: RejectedExecutionException) {
            null
        }
    }

    private val btTransport = BluetoothAirMouseTransport(
        appContext,
        object : BluetoothAirMouseTransport.Callbacks {
            override fun onStateChanged(connected: Boolean, connecting: Boolean, message: String) {
                if (released.get()) return
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                isConnected = connected
                isConnecting = connecting
                notifyState(connected, message)
            }

            override fun onError(message: String) {
                if (released.get()) return
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                manualDisconnect.set(true)
                isConnecting = false
                isConnected = false
                mainHandler.post {
                    if (!released.get()) listener.onAuthError(message)
                }
            }

            override fun onConfigJson(jsonText: String) {
                if (released.get()) return
                val cfg = currentConfig
                if (cfg?.isBluetooth != true) return
                handleServerTextMessage(jsonText)
            }
        },
    )

    fun connect(config: PairingConfig) {
        if (released.get()) return
        val epoch = connectionEpoch.incrementAndGet()
        manualDisconnect.set(false)
        synchronized(reconnectLock) {
            reconnectAttempt = 0
            reconnectTask?.cancel(false)
            reconnectTask = null
        }
        currentConfig = config
        pendingImu.set(null)

        if (config.isBluetooth) {
            isConnecting = true
            isConnected = false
            sessionKey = ByteArray(0)
            closeSocketsOnly()
            btTransport.connect(config.btAddress, config.btName, config.token)
            return
        }

        btTransport.disconnect(notifyState = false)
        if (!PairingConfig.isValidHost(config.ip) || !PairingConfig.isValidToken(config.token)) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            closeSocketsOnly()
            mainHandler.post {
                if (!released.get()) {
                    listener.onAuthError("服务器地址或配对令牌格式无效，请重新扫码")
                }
            }
            return
        }

        val pinHex = config.normalizedCertPin
        if (pinHex.isEmpty()) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            closeSocketsOnly()
            mainHandler.post {
                if (!released.get()) {
                    listener.onAuthError("缺少 TLS 证书指纹（拒绝不安全明文连接），请重新扫码或补全指纹")
                }
            }
            return
        }

        isConnecting = true
        isConnected = false
        sessionKey = ImuPacketCodec.deriveSessionKey(config.token)
        closeSocketsOnly()

        safeExecuteUdp {
            if (epoch != connectionEpoch.get()) return@safeExecuteUdp
            recreateUdpSocket(config.ip, resetSeq = true)
        }
        openWebSocket(config, pinHex, epoch)
    }

    /**
     * 仅在未主动断开且当前既未连接也未正在握手中时恢复连接（供 onResume 幂等调用）。
     */
    fun reconnectIfNeeded(config: PairingConfig) {
        if (released.get() || manualDisconnect.get() || isConnected || isConnecting) return
        if (config.isBluetooth) {
            currentConfig = config
            btTransport.reconnectIfNeeded(config.btAddress, config.btName, config.token)
            return
        }
        connect(config)
    }

    fun disconnect(notifyUi: Boolean = true) {
        connectionEpoch.incrementAndGet()
        manualDisconnect.set(true)
        isConnecting = false
        synchronized(reconnectLock) {
            reconnectTask?.cancel(false)
            reconnectTask = null
        }
        pendingImu.set(null)
        btTransport.disconnect(notifyState = false)
        closeSocketsOnly()
        isConnected = false
        if (notifyUi && !released.get()) {
            notifyState(false, "未连接")
        }
    }

    fun release() {
        released.set(true)
        disconnect(notifyUi = false)
        mainHandler.removeCallbacksAndMessages(null)
        btTransport.release()
        udpExecutor.shutdownNow()
        scheduler.shutdownNow()
        releasePinnedClient()
    }

    private fun releasePinnedClient() {
        val old: OkHttpClient?
        synchronized(clientLock) {
            old = pinnedHttpClient
            pinnedHttpClient = null
            pinnedClientKey = ""
        }
        if (old != null) {
            try {
                old.dispatcher.executorService.shutdown()
                old.connectionPool.evictAll()
            } catch (_: Exception) {
            }
        }
    }

    private fun hexToBytes(hex: String): ByteArray {
        require(hex.length == 64 && hex.length % 2 == 0) { "SHA-256 指纹长度无效" }
        val out = ByteArray(hex.length / 2)
        for (i in out.indices) {
            val hi = Character.digit(hex[i * 2], 16)
            val lo = Character.digit(hex[i * 2 + 1], 16)
            require(hi >= 0 && lo >= 0) { "SHA-256 指纹包含非法十六进制字符" }
            out[i] = ((hi shl 4) or lo).toByte()
        }
        return out
    }

    private fun buildPinnedOkHttpClient(expectedSha256Hex: String, expectedHost: String): OkHttpClient {
        val key = "$expectedHost|$expectedSha256Hex"
        synchronized(clientLock) {
            pinnedHttpClient?.let { existing ->
                if (pinnedClientKey == key) return existing
            }
        }
        releasePinnedClient()

        val expectedDigest = hexToBytes(expectedSha256Hex)
        val sha256 = MessageDigest.getInstance("SHA-256")
        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>, authType: String) {
                throw CertificateException("客户端模式不校验证书客户端链")
            }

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
        val hostVerifier = HostnameVerifier { hostname, session ->
            val rawExpected = expectedHost.removePrefix("[").removeSuffix("]")
            (hostname.equals(expectedHost, ignoreCase = true) || hostname.equals(rawExpected, ignoreCase = true)) &&
                OkHostnameVerifier.verify(rawExpected, session)
        }

        val built = OkHttpClient.Builder()
            .pingInterval(15, TimeUnit.SECONDS)
            .connectTimeout(4, TimeUnit.SECONDS)
            .followRedirects(false)
            .followSslRedirects(false)
            .connectionSpecs(listOf(ConnectionSpec.RESTRICTED_TLS, ConnectionSpec.MODERN_TLS))
            .sslSocketFactory(sslContext.socketFactory, trustManager)
            .hostnameVerifier(hostVerifier)
            .build()
        synchronized(clientLock) {
            pinnedHttpClient = built
            pinnedClientKey = key
        }
        return built
    }

    private fun recreateUdpSocket(ip: String, resetSeq: Boolean = false) {
        try {
            udpSocket?.close()
        } catch (_: Exception) {
        }
        udpSocket = null
        try {
            udpAddress = InetAddress.getByName(ip)
            udpSocket = DatagramSocket()
            if (resetSeq) {
                udpSeqCounter = 0L
            }
        } catch (_: Exception) {
            udpAddress = null
            udpSocket = null
        }
    }

    private fun openWebSocket(config: PairingConfig, pinHex: String, epoch: Long) {
        if (released.get() || manualDisconnect.get() || epoch != connectionEpoch.get()) return
        isConnecting = true
        notifyState(false, "正在加密连接 ${config.ip}...")

        val client = try {
            buildPinnedOkHttpClient(pinHex, config.ip)
        } catch (exc: Exception) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            mainHandler.post {
                if (!released.get()) listener.onAuthError("TLS 安全上下文初始化失败: ${exc.message}")
            }
            return
        }

        // 强制 wss:// 加密通道，并通过 Authorization Bearer 请求头鉴权（绝不在 URL 暴露 Token）
        val request = try {
            val url = "wss://${config.ip}:${config.httpsPort}/ws"
            Request.Builder()
                .url(url)
                .addHeader("Authorization", "Bearer ${config.token}")
                .build()
        } catch (exc: IllegalArgumentException) {
            isConnecting = false
            isConnected = false
            manualDisconnect.set(true)
            mainHandler.post {
                if (!released.get()) listener.onAuthError("连接地址或安全令牌包含非法字符: ${exc.message}")
            }
            return
        }

        client.newWebSocket(request, object : WebSocketListener() {
            private fun isEpochExpired(ws: WebSocket): Boolean {
                val activeWs = webSocket
                return released.get() || epoch != connectionEpoch.get() || (activeWs != null && activeWs !== ws)
            }

            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (released.get() || manualDisconnect.get() || epoch != connectionEpoch.get()) {
                    webSocket.close(1000, "stale")
                    return
                }
                this@AirMouseClient.webSocket = webSocket
                isConnecting = false
                isConnected = true
                synchronized(reconnectLock) {
                    reconnectAttempt = 0
                }
                safeExecuteUdp {
                    if (epoch == connectionEpoch.get()) {
                        recreateUdpSocket(config.ip, resetSeq = false)
                    }
                }
                notifyState(true, "已加密连接 ${config.ip}")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (isEpochExpired(webSocket)) return
                handleServerTextMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (isEpochExpired(webSocket)) return
                if (this@AirMouseClient.webSocket === webSocket) {
                    this@AirMouseClient.webSocket = null
                }
                isConnecting = false
                isConnected = false
                if (!manualDisconnect.get() && !released.get()) {
                    scheduleReconnect(epoch)
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (isEpochExpired(webSocket)) return
                if (this@AirMouseClient.webSocket === webSocket) {
                    this@AirMouseClient.webSocket = null
                }
                isConnecting = false
                isConnected = false
                if (response?.code == 403 || response?.code == 426) {
                    manualDisconnect.set(true)
                    mainHandler.post {
                        if (!released.get()) listener.onAuthError("认证或安全协议校验失败，请重新扫码")
                    }
                    return
                }
                if (t is CertificateException || t.cause is CertificateException) {
                    manualDisconnect.set(true)
                    mainHandler.post {
                        if (!released.get()) {
                            listener.onAuthError("证书指纹核验失败（PC 已重启重签证书或存在劫持），请重新扫码")
                        }
                    }
                    return
                }
                if (!manualDisconnect.get() && !released.get()) {
                    scheduleReconnect(epoch)
                }
            }
        })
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
        if (released.get() || manualDisconnect.get()) return
        val cfg = currentConfig ?: return
        if (cfg.isBluetooth || epoch != connectionEpoch.get()) return
        val pinHex = cfg.normalizedCertPin
        if (pinHex.isEmpty()) return

        synchronized(reconnectLock) {
            val delayMs = min(5000.0, 600.0 * 1.5.pow(reconnectAttempt.toDouble())).toLong()
            reconnectAttempt += 1
            notifyState(false, "已断开，${delayMs / 1000.0}s 后重连...")
            reconnectTask?.cancel(false)
            reconnectTask = safeScheduleReconnect(delayMs) {
                openWebSocket(cfg, pinHex, epoch)
            }
        }
    }

    private fun closeSocketsOnly() {
        val oldWs = webSocket
        webSocket = null
        try {
            oldWs?.close(1000, "client reset")
        } catch (_: Exception) {
        }
        safeExecuteUdp {
            try {
                udpSocket?.close()
            } catch (_: Exception) {
            }
            udpSocket = null
        }
    }

    private fun notifyState(connected: Boolean, msg: String) {
        if (released.get()) return
        mainHandler.post {
            if (!released.get()) listener.onConnectionStateChanged(connected, msg)
        }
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
            val epoch = connectionEpoch.get()
            safeExecuteUdp { drainPendingUdp(epoch) }
        }
    }

    private fun drainPendingUdp(epoch: Long) {
        try {
            while (!released.get() && isConnected && !manualDisconnect.get() && epoch == connectionEpoch.get()) {
                val item = pendingImu.getAndSet(null) ?: break
                val cfg = currentConfig ?: break
                val key = sessionKey
                if (cfg.isBluetooth || key.isEmpty()) break

                var sock = udpSocket
                var addr = udpAddress
                if (sock == null || sock.isClosed || addr == null) {
                    recreateUdpSocket(cfg.ip, resetSeq = false)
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
                    sock.send(DatagramPacket(pkt, pkt.size, addr, cfg.udpPort))
                } catch (_: IOException) {
                    // 切网或底层网络切换导致旧套接字失效时，自愈重建且保持序列号单调递增
                    recreateUdpSocket(cfg.ip, resetSeq = false)
                }
            }
        } catch (_: Exception) {
        } finally {
            udpDrainScheduled.set(false)
            if (!released.get() && isConnected && !manualDisconnect.get() &&
                epoch == connectionEpoch.get() && pendingImu.get() != null &&
                udpDrainScheduled.compareAndSet(false, true)
            ) {
                safeExecuteUdp { drainPendingUdp(epoch) }
            }
        }
    }

    fun sendTouchMove(dx: Float, dy: Float) {
        if (!dx.isFinite() || !dy.isFinite()) return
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
        val safeText = if (text.length > 4096) text.substring(0, 4096) else text
        sendJson(
            JSONObject()
                .put("type", "text")
                .put("text", safeText)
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
