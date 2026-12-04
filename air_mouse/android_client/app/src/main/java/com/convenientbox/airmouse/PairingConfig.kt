package com.convenientbox.airmouse

import android.content.Context
import android.content.SharedPreferences
import org.json.JSONObject
import java.net.URI
import java.net.URLDecoder

/**
 * PC 服务端配对连接信息。
 */
data class PairingConfig(
    val ip: String = "",
    val httpPort: Int = 8764,
    val udpPort: Int = 8766,
    val token: String = "",
    val httpsPort: Int = 8765,
    val certSha256: String = "",
    val btAddress: String = "",
    val btName: String = "",
    val transport: String = TRANSPORT_WIFI,
) {
    val isBluetooth: Boolean
        get() = transport == TRANSPORT_BLUETOOTH && btAddress.isNotBlank()

    val normalizedCertPin: String
        get() = normalizeSha256Hex(certSha256)

    companion object {
        const val TRANSPORT_WIFI = "wifi"
        const val TRANSPORT_BLUETOOTH = "bluetooth"

        /**
         * 规范化 SHA-256 证书指纹（去除冒号与空格并转为 64 位小写 hex；格式非法返回空串）。
         */
        fun normalizeSha256Hex(raw: String): String {
            val cleaned = raw.trim().replace(":", "").replace(" ", "").lowercase()
            val valid = cleaned.length == 64 && cleaned.all { it in '0'..'9' || it in 'a'..'f' }
            return if (valid) cleaned else ""
        }

        private fun formatCompactMac(compact: String): String {
            val hex = compact.replace(":", "").replace("-", "").trim().uppercase()
            if (hex.length != 12 || !hex.all { it in '0'..'9' || it in 'A'..'F' }) return ""
            return hex.chunked(2).joinToString(":")
        }

        /**
         * 解析 PC 端生成的二维码内容（兼容 bt:// 蓝牙直连、带 &sp=&fp=&bt= 的 HTTPS URL 与 JSON 载荷）。
         */
        fun parseFromQr(raw: String): PairingConfig? {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) return null

            if (trimmed.startsWith("{")) {
                return try {
                    val obj = JSONObject(trimmed)
                    val mode = obj.optString("mode", "").trim().lowercase()
                    val ip = obj.optString("ip", "").trim()
                    val token = obj.optString("token", "").trim()
                    val httpPort = obj.optInt("http_port", 8764)
                    val httpsPort = obj.optInt("https_port", 8765)
                    val udpPort = obj.optInt("udp_port", 8766)
                    val fp = normalizeSha256Hex(obj.optString("fp", obj.optString("cert_sha256", "")))
                    val btMac = obj.optString("bt", obj.optString("bt_mac", "")).trim().uppercase()
                    val btName = obj.optString("bt_name", "").trim()

                    if ((mode == TRANSPORT_BLUETOOTH || ip.isEmpty()) && btMac.isNotEmpty()) {
                        return PairingConfig(
                            ip = ip,
                            httpPort = if (httpPort in 1..65535) httpPort else 8764,
                            udpPort = if (udpPort in 1..65535) udpPort else 8766,
                            token = token,
                            httpsPort = if (httpsPort in 1..65535) httpsPort else 8765,
                            certSha256 = fp,
                            btAddress = btMac,
                            btName = btName,
                            transport = TRANSPORT_BLUETOOTH,
                        )
                    }
                    if (ip.isEmpty() || token.isEmpty() || ip.any { it.isWhitespace() }) null
                    else if (httpPort !in 1..65535 || httpsPort !in 1..65535 || udpPort !in 1..65535) null
                    else PairingConfig(
                        ip = ip,
                        httpPort = httpPort,
                        udpPort = udpPort,
                        token = token,
                        httpsPort = httpsPort,
                        certSha256 = fp,
                        btAddress = btMac,
                        btName = btName,
                        transport = TRANSPORT_WIFI,
                    )
                } catch (_: Exception) {
                    null
                }
            }

            return try {
                val uri = URI(trimmed)
                val queryParams = parseQuery(uri.rawQuery.orEmpty())
                if (uri.scheme.equals("bt", ignoreCase = true)) {
                    val btFromQuery = queryParams["bt"].orEmpty().trim().uppercase()
                    val btMac = btFromQuery.ifEmpty { formatCompactMac(uri.host.orEmpty()) }
                    if (btMac.isEmpty()) return null
                    val btName = queryParams["name"].orEmpty().trim()
                    return PairingConfig(
                        btAddress = btMac,
                        btName = btName,
                        transport = TRANSPORT_BLUETOOTH,
                    )
                }

                val host = uri.host?.trim().orEmpty()
                if (host.isEmpty()) return null

                val token = queryParams["token"].orEmpty().trim()
                if (token.isEmpty()) return null

                val hpFromQuery = queryParams["hp"]?.toIntOrNull()
                val spFromQuery = queryParams["sp"]?.toIntOrNull()
                val upFromQuery = queryParams["up"]?.toIntOrNull()
                val httpPort = when {
                    hpFromQuery != null && hpFromQuery in 1..65535 -> hpFromQuery
                    uri.scheme.equals("http", ignoreCase = true) && uri.port in 1..65535 -> uri.port
                    else -> 8764
                }
                val httpsPort = when {
                    spFromQuery != null && spFromQuery in 1..65535 -> spFromQuery
                    uri.scheme.equals("https", ignoreCase = true) && uri.port in 1..65535 -> uri.port
                    else -> 8765
                }
                val udpPort = if (upFromQuery != null && upFromQuery in 1..65535) upFromQuery else 8766
                val fp = normalizeSha256Hex(queryParams["fp"].orEmpty().ifEmpty { queryParams["cert_sha256"].orEmpty() })
                val btMac = queryParams["bt"].orEmpty().trim().uppercase()
                val btName = queryParams["name"].orEmpty().trim()

                PairingConfig(
                    ip = host,
                    httpPort = httpPort,
                    udpPort = udpPort,
                    token = token,
                    httpsPort = httpsPort,
                    certSha256 = fp,
                    btAddress = btMac,
                    btName = btName,
                    transport = TRANSPORT_WIFI,
                )
            } catch (_: Exception) {
                null
            }
        }

        private fun parseQuery(rawQuery: String): Map<String, String> {
            if (rawQuery.isEmpty()) return emptyMap()
            val result = mutableMapOf<String, String>()
            for (pair in rawQuery.split("&")) {
                val idx = pair.indexOf('=')
                if (idx <= 0) continue
                val key = URLDecoder.decode(pair.substring(0, idx), "UTF-8")
                val value = URLDecoder.decode(pair.substring(idx + 1), "UTF-8")
                result[key] = value
            }
            return result
        }
    }
}

/**
 * 本地偏好设置持久化仓库。
 */
class PrefsStore(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("air_mouse_prefs", Context.MODE_PRIVATE)

    var lastConfig: PairingConfig?
        get() {
            val transport = prefs.getString("transport", PairingConfig.TRANSPORT_WIFI).orEmpty()
            val btAddress = prefs.getString("bt_address", "").orEmpty()
            val btName = prefs.getString("bt_name", "").orEmpty()
            val ip = prefs.getString("ip", "").orEmpty()
            val token = prefs.getString("token", "").orEmpty()
            val certSha256 = prefs.getString("cert_sha256", "").orEmpty()
            val httpPort = prefs.getInt("http_port", 8764)
            val httpsPort = prefs.getInt("https_port", 8765)
            val udpPort = prefs.getInt("udp_port", 8766)

            if (transport == PairingConfig.TRANSPORT_BLUETOOTH) {
                if (btAddress.isEmpty()) return null
                return PairingConfig(
                    ip = ip,
                    httpPort = httpPort,
                    udpPort = udpPort,
                    token = token,
                    httpsPort = httpsPort,
                    certSha256 = certSha256,
                    btAddress = btAddress,
                    btName = btName,
                    transport = PairingConfig.TRANSPORT_BLUETOOTH,
                )
            }
            if (ip.isEmpty() || token.isEmpty()) return null
            return PairingConfig(
                ip = ip,
                httpPort = httpPort,
                udpPort = udpPort,
                token = token,
                httpsPort = httpsPort,
                certSha256 = certSha256,
                btAddress = btAddress,
                btName = btName,
                transport = PairingConfig.TRANSPORT_WIFI,
            )
        }
        set(value) {
            prefs.edit().apply {
                if (value == null) {
                    remove("ip")
                    remove("token")
                    remove("cert_sha256")
                    remove("bt_address")
                    remove("bt_name")
                    remove("transport")
                } else {
                    putString("transport", value.transport)
                    putString("ip", value.ip)
                    putInt("http_port", value.httpPort)
                    putInt("https_port", value.httpsPort)
                    putInt("udp_port", value.udpPort)
                    putString("token", value.token)
                    putString("cert_sha256", value.certSha256)
                    putString("bt_address", value.btAddress)
                    putString("bt_name", value.btName)
                }
            }.apply()
        }

    var sensitivity: Int
        get() = prefs.getInt("sensitivity", 950)
        set(value) = prefs.edit().putInt("sensitivity", value.coerceIn(400, 2000)).apply()

    var volumeKeysEnabled: Boolean
        get() = prefs.getBoolean("volume_keys_enabled", true)
        set(value) = prefs.edit().putBoolean("volume_keys_enabled", value).apply()

    var swapVolumeKeys: Boolean
        get() = prefs.getBoolean("swap_volume_keys", false)
        set(value) = prefs.edit().putBoolean("swap_volume_keys", value).apply()

    var freeMode: Boolean
        get() = prefs.getBoolean("one_hand_free_mode", true)
        set(value) = prefs.edit().putBoolean("one_hand_free_mode", value).apply()

    var dimScreen: Boolean
        get() = prefs.getBoolean("dim_screen", false)
        set(value) = prefs.edit().putBoolean("dim_screen", value).apply()

    var invertX: Boolean
        get() = prefs.getBoolean("invert_x", false)
        set(value) = prefs.edit().putBoolean("invert_x", value).apply()

    var invertY: Boolean
        get() = prefs.getBoolean("invert_y", false)
        set(value) = prefs.edit().putBoolean("invert_y", value).apply()

    var realtimeIme: Boolean
        get() = prefs.getBoolean("realtime_ime", true)
        set(value) = prefs.edit().putBoolean("realtime_ime", value).apply()
}
