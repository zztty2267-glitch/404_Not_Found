package com.convenientbox.airmouse

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.json.JSONObject
import java.net.URI
import java.net.URLDecoder
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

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
        private const val MAX_QR_LENGTH = 4096

        private val IPV4_OCTET_REGEX = Regex("^(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]?\\d)$")
        private val RFC1123_LABEL_REGEX = Regex("^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
        private val IPV6_BRACKET_REGEX = Regex("^\\[[0-9A-Fa-f:]+(%[A-Za-z0-9_.-]+)?]$")

        /**
         * 校验主机地址是否为合法 IPv4、方括号 IPv6 或 RFC1123 主机名（杜绝 URL userinfo/路径注入）。
         */
        fun isValidHost(raw: String): Boolean {
            val host = raw.trim()
            if (host.isEmpty() || host.length > 253) return false
            if (host.any { it.isWhitespace() || it in charArrayOf('/', '\\', '?', '#', '@') }) {
                return false
            }
            if (host.startsWith("[")) {
                return host.contains(':') && IPV6_BRACKET_REGEX.matches(host)
            }
            if (host.contains(':')) return false
            val ipv4Parts = host.split('.')
            if (ipv4Parts.size == 4 && ipv4Parts.all { it.all(Char::isDigit) }) {
                return ipv4Parts.all { IPV4_OCTET_REGEX.matches(it) }
            }
            if (host.startsWith('.') || host.endsWith('.')) return false
            val labels = host.split('.')
            return labels.all { RFC1123_LABEL_REGEX.matches(it) }
        }

        /**
         * 校验配对令牌格式：仅允许可见 ASCII（0x21..0x7E），防止换行或非法头部触发崩溃/注入。
         */
        fun isValidToken(raw: String): Boolean {
            val tok = raw.trim()
            return tok.length in 1..512 && tok.all { it.code in 0x21..0x7E }
        }

        /**
         * 规范化 SHA-256 证书指纹（去除冒号与空格并转为 64 位小写 hex；格式非法返回空串）。
         */
        fun normalizeSha256Hex(raw: String): String {
            val cleaned = raw.trim().replace(":", "").replace(" ", "").lowercase()
            val valid = cleaned.length == 64 && cleaned.all { it in '0'..'9' || it in 'a'..'f' }
            return if (valid) cleaned else ""
        }

        /**
         * 规范化并校验蓝牙 MAC 地址，非法时返回空串。
         */
        fun formatCompactMac(compact: String): String {
            val hex = compact.replace(":", "").replace("-", "").trim().uppercase()
            if (hex.length != 12 || !hex.all { it in '0'..'9' || it in 'A'..'F' }) return ""
            return hex.chunked(2).joinToString(":")
        }

        /**
         * 解析 PC 端生成的二维码内容（仅白名单允许 bt:// 与 https:// 及合法 JSON 载荷）。
         */
        fun parseFromQr(raw: String): PairingConfig? {
            if (raw.length > MAX_QR_LENGTH) return null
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
                    val rawBtMac = obj.optString("bt", obj.optString("bt_mac", "")).trim()
                    val btMac = formatCompactMac(rawBtMac)
                    val btName = obj.optString("bt_name", "").trim()

                    if ((mode == TRANSPORT_BLUETOOTH || ip.isEmpty()) && rawBtMac.isNotEmpty()) {
                        if (btMac.isEmpty()) return null
                        if (token.isNotEmpty() && !isValidToken(token)) return null
                        return PairingConfig(
                            ip = if (isValidHost(ip)) ip else "",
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
                    if (!isValidHost(ip) || !isValidToken(token)) null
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
                if (uri.rawUserInfo != null) return null
                val scheme = uri.scheme?.trim()?.lowercase().orEmpty()
                val queryParams = parseQuery(uri.rawQuery.orEmpty())
                if (scheme == "bt") {
                    val btFromQuery = formatCompactMac(queryParams["bt"].orEmpty())
                    val btMac = btFromQuery.ifEmpty { formatCompactMac(uri.host.orEmpty()) }
                    if (btMac.isEmpty()) return null
                    val btToken = queryParams["token"].orEmpty().trim()
                    if (btToken.isNotEmpty() && !isValidToken(btToken)) return null
                    val btName = queryParams["name"].orEmpty().trim()
                    return PairingConfig(
                        token = btToken,
                        btAddress = btMac,
                        btName = btName,
                        transport = TRANSPORT_BLUETOOTH,
                    )
                }

                // 仅允许加密 https 配对码，拒绝 http/ftp/file 等非安全 scheme
                if (scheme != "https") return null
                val host = uri.host?.trim().orEmpty()
                if (!isValidHost(host)) return null

                val token = queryParams["token"].orEmpty().trim()
                if (!isValidToken(token)) return null

                val hpFromQuery = queryParams["hp"]?.toIntOrNull()
                val spFromQuery = queryParams["sp"]?.toIntOrNull()
                val upFromQuery = queryParams["up"]?.toIntOrNull()
                val httpPort = if (hpFromQuery != null && hpFromQuery in 1..65535) hpFromQuery else 8764
                val httpsPort = when {
                    spFromQuery != null && spFromQuery in 1..65535 -> spFromQuery
                    uri.port in 1..65535 -> uri.port
                    else -> 8765
                }
                val udpPort = if (upFromQuery != null && upFromQuery in 1..65535) upFromQuery else 8766
                val fp = normalizeSha256Hex(queryParams["fp"].orEmpty().ifEmpty { queryParams["cert_sha256"].orEmpty() })
                val btMac = formatCompactMac(queryParams["bt"].orEmpty())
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

    private fun getOrCreateTokenKey(): SecretKey? {
        return try {
            val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
            val alias = "convenientbox_airmouse_token_key"
            (ks.getKey(alias, null) as? SecretKey)?.let { return it }
            val keyGen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            val spec = KeyGenParameterSpec.Builder(
                alias,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build()
            keyGen.init(spec)
            keyGen.generateKey()
        } catch (_: Exception) {
            null
        }
    }

    private fun encryptToken(plain: String): String? {
        if (plain.isEmpty()) return ""
        val key = getOrCreateTokenKey() ?: return null
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key)
            val ivB64 = Base64.encodeToString(cipher.iv, Base64.NO_WRAP)
            val ctB64 = Base64.encodeToString(cipher.doFinal(plain.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
            "$ivB64:$ctB64"
        } catch (_: Exception) {
            null
        }
    }

    private fun decryptToken(encoded: String): String? {
        val parts = encoded.split(":", limit = 2)
        if (parts.size != 2) return null
        val key = getOrCreateTokenKey() ?: return null
        return try {
            val iv = Base64.decode(parts[0], Base64.NO_WRAP)
            val ct = Base64.decode(parts[1], Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, iv))
            String(cipher.doFinal(ct), Charsets.UTF_8)
        } catch (_: Exception) {
            null
        }
    }

    private fun readStoredToken(): String {
        val enc = prefs.getString("token_enc", "").orEmpty()
        if (enc.isNotEmpty()) {
            decryptToken(enc)?.let { return it }
        }
        val legacy = prefs.getString("token", "").orEmpty()
        if (legacy.isNotEmpty()) {
            val migrated = encryptToken(legacy)
            if (migrated != null) {
                prefs.edit().putString("token_enc", migrated).remove("token").apply()
            }
        }
        return legacy
    }

    var lastConfig: PairingConfig?
        get() {
            val transport = prefs.getString("transport", PairingConfig.TRANSPORT_WIFI).orEmpty()
            val btAddress = PairingConfig.formatCompactMac(prefs.getString("bt_address", "").orEmpty())
            val btName = prefs.getString("bt_name", "").orEmpty()
            val ip = prefs.getString("ip", "").orEmpty().trim()
            val token = readStoredToken().trim()
            val certSha256 = PairingConfig.normalizeSha256Hex(prefs.getString("cert_sha256", "").orEmpty())
            val httpPort = prefs.getInt("http_port", 8764).takeIf { it in 1..65535 } ?: 8764
            val httpsPort = prefs.getInt("https_port", 8765).takeIf { it in 1..65535 } ?: 8765
            val udpPort = prefs.getInt("udp_port", 8766).takeIf { it in 1..65535 } ?: 8766

            if (transport == PairingConfig.TRANSPORT_BLUETOOTH) {
                if (btAddress.isEmpty()) return null
                return PairingConfig(
                    ip = if (PairingConfig.isValidHost(ip)) ip else "",
                    httpPort = httpPort,
                    udpPort = udpPort,
                    token = if (PairingConfig.isValidToken(token)) token else "",
                    httpsPort = httpsPort,
                    certSha256 = certSha256,
                    btAddress = btAddress,
                    btName = btName,
                    transport = PairingConfig.TRANSPORT_BLUETOOTH,
                )
            }
            if (!PairingConfig.isValidHost(ip) || !PairingConfig.isValidToken(token)) return null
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
                    remove("token_enc")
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
                    val encToken = encryptToken(value.token)
                    if (encToken != null) {
                        putString("token_enc", encToken)
                        remove("token")
                    } else {
                        putString("token", value.token)
                    }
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
