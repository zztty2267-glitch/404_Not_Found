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
    val ip: String,
    val httpPort: Int = 8764,
    val udpPort: Int = 8766,
    val token: String,
) {
    companion object {
        /**
         * 解析 PC 端生成的二维码内容（兼容带 &hp=&up= 的 URL 与 JSON 载荷）。
         */
        fun parseFromQr(raw: String): PairingConfig? {
            val trimmed = raw.trim()
            if (trimmed.isEmpty()) return null

            if (trimmed.startsWith("{")) {
                return try {
                    val obj = JSONObject(trimmed)
                    val ip = obj.optString("ip", "").trim()
                    val token = obj.optString("token", "").trim()
                    val httpPort = obj.optInt("http_port", 8764)
                    val udpPort = obj.optInt("udp_port", 8766)
                    if (ip.isEmpty() || token.isEmpty() || ip.any { it.isWhitespace() }) null
                    else if (httpPort !in 1..65535 || udpPort !in 1..65535) null
                    else PairingConfig(ip = ip, httpPort = httpPort, udpPort = udpPort, token = token)
                } catch (_: Exception) {
                    null
                }
            }

            return try {
                val uri = URI(trimmed)
                val host = uri.host?.trim().orEmpty()
                if (host.isEmpty()) return null

                val queryParams = parseQuery(uri.rawQuery.orEmpty())
                val token = queryParams["token"].orEmpty().trim()
                if (token.isEmpty()) return null

                val hpFromQuery = queryParams["hp"]?.toIntOrNull()
                val upFromQuery = queryParams["up"]?.toIntOrNull()
                val httpPort = when {
                    hpFromQuery != null && hpFromQuery in 1..65535 -> hpFromQuery
                    uri.scheme.equals("http", ignoreCase = true) && uri.port in 1..65535 -> uri.port
                    else -> 8764
                }
                val udpPort = if (upFromQuery != null && upFromQuery in 1..65535) upFromQuery else 8766

                PairingConfig(ip = host, httpPort = httpPort, udpPort = udpPort, token = token)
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
            val ip = prefs.getString("ip", "").orEmpty()
            val token = prefs.getString("token", "").orEmpty()
            if (ip.isEmpty() || token.isEmpty()) return null
            return PairingConfig(
                ip = ip,
                httpPort = prefs.getInt("http_port", 8764),
                udpPort = prefs.getInt("udp_port", 8766),
                token = token,
            )
        }
        set(value) {
            prefs.edit().apply {
                if (value == null) {
                    remove("ip")
                    remove("token")
                } else {
                    putString("ip", value.ip)
                    putInt("http_port", value.httpPort)
                    putInt("udp_port", value.udpPort)
                    putString("token", value.token)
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
        get() = prefs.getBoolean("free_mode", false)
        set(value) = prefs.edit().putBoolean("free_mode", value).apply()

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
