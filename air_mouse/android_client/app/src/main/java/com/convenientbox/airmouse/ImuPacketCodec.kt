package com.convenientbox.airmouse

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import kotlin.math.roundToInt

/**
 * 与 PC 端 python/air_mouse_engine.py 严格对齐的 39 字节小端 UDP 二进制帧编解码器。
 *
 * 帧结构 (<IBffffffH8s):
 * - seq (u32, 4B)
 * - flags (u8, 1B): bit0=CLUTCH_ACTIVE, bit1=IOS_COORD, bit2=FREE_MODE
 * - gx, gy, gz, grav_x, grav_y, grav_z (6 * f32, 24B)
 * - dt_100us (u16, 2B): 帧间隔以 0.1ms 为单位，范围 1..65535
 * - hmac_trunc (8B): HMAC-SHA256(sessionKey, body[0..31]) 的前 8 字节
 */
object ImuPacketCodec {
    const val PACKET_SIZE = 39
    const val BODY_SIZE = 31

    const val FLAG_CLUTCH_ACTIVE = 1 shl 0
    const val FLAG_IOS_COORD = 1 shl 1
    const val FLAG_FREE_MODE = 1 shl 2

    data class UnpackedImuPacket(
        val seq: Long,
        val flags: Int,
        val gx: Float,
        val gy: Float,
        val gz: Float,
        val gravX: Float,
        val gravY: Float,
        val gravZ: Float,
        val dtSeconds: Double,
    )

    /**
     * 从配对 Token 派生 32 字节会话密钥（SHA-256 UTF-8）。
     */
    fun deriveSessionKey(token: String): ByteArray {
        val digest = MessageDigest.getInstance("SHA-256")
        return digest.digest(token.toByteArray(Charsets.UTF_8))
    }

    private val hmacThreadLocal = object : ThreadLocal<Pair<ByteArray, Mac>>() {}

    /**
     * 计算前 8 字节截断 HMAC-SHA256 签名（线程内复用已初始化的 Mac 实例，降低 120Hz 分配开销）。
     */
    fun computeTruncatedHmac(body: ByteArray, sessionKey: ByteArray): ByteArray {
        val cached = hmacThreadLocal.get()
        val mac = if (cached != null && cached.first.contentEquals(sessionKey)) {
            cached.second
        } else {
            val fresh = Mac.getInstance("HmacSHA256")
            fresh.init(SecretKeySpec(sessionKey, "HmacSHA256"))
            hmacThreadLocal.set(sessionKey.copyOf() to fresh)
            fresh
        }
        val full = mac.doFinal(body)
        return full.copyOfRange(0, 8)
    }

    fun finiteOrZero(v: Float): Float = if (v.isFinite()) v else 0f

    /**
     * 打包 31 字节小端 IMU 数据主体，供 UDP 与蓝牙 RFCOMM 帧编码共用。
     */
    fun packImuBody(
        seq: Long,
        flags: Int,
        gx: Float,
        gy: Float,
        gz: Float,
        gravX: Float,
        gravY: Float,
        gravZ: Float,
        dtSeconds: Double,
    ): ByteArray {
        val safeDt = if (dtSeconds.isFinite()) dtSeconds else 0.0083
        val dt100us = (safeDt * 10000.0).roundToInt().coerceIn(1, 65535)
        val bodyBuf = ByteBuffer.allocate(BODY_SIZE).order(ByteOrder.LITTLE_ENDIAN)
        bodyBuf.putInt((seq and 0xFFFFFFFFL).toInt())
        bodyBuf.put((flags and 0xFF).toByte())
        bodyBuf.putFloat(finiteOrZero(gx))
        bodyBuf.putFloat(finiteOrZero(gy))
        bodyBuf.putFloat(finiteOrZero(gz))
        bodyBuf.putFloat(finiteOrZero(gravX))
        bodyBuf.putFloat(finiteOrZero(gravY))
        bodyBuf.putFloat(finiteOrZero(gravZ))
        bodyBuf.putShort((dt100us and 0xFFFF).toShort())
        return bodyBuf.array()
    }

    /**
     * 打包 39 字节 UDP IMU 数据帧（对传感器 NaN/Inf 做安全兜底，永不抛异常）。
     */
    fun packImuPacket(
        seq: Long,
        flags: Int,
        gx: Float,
        gy: Float,
        gz: Float,
        gravX: Float,
        gravY: Float,
        gravZ: Float,
        dtSeconds: Double,
        sessionKey: ByteArray,
    ): ByteArray {
        val body = packImuBody(seq, flags, gx, gy, gz, gravX, gravY, gravZ, dtSeconds)
        val tag = computeTruncatedHmac(body, sessionKey)

        val packet = ByteArray(PACKET_SIZE)
        System.arraycopy(body, 0, packet, 0, BODY_SIZE)
        System.arraycopy(tag, 0, packet, BODY_SIZE, 8)
        return packet
    }

    /**
     * 验签并解包 39 字节帧，供本地单测验证字节级一致性。
     */
    fun verifyAndUnpack(raw: ByteArray, sessionKey: ByteArray): UnpackedImuPacket? {
        if (raw.size != PACKET_SIZE) return null
        val body = raw.copyOfRange(0, BODY_SIZE)
        val tag = raw.copyOfRange(BODY_SIZE, PACKET_SIZE)
        val expected = computeTruncatedHmac(body, sessionKey)
        if (!MessageDigest.isEqual(tag, expected)) return null

        val buf = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN)
        val seq = buf.int.toLong() and 0xFFFFFFFFL
        val flags = buf.get().toInt() and 0xFF
        val gx = buf.float
        val gy = buf.float
        val gz = buf.float
        val gravX = buf.float
        val gravY = buf.float
        val gravZ = buf.float
        val dt100us = buf.short.toInt() and 0xFFFF
        return UnpackedImuPacket(
            seq = seq,
            flags = flags,
            gx = gx,
            gy = gy,
            gz = gz,
            gravX = gravX,
            gravY = gravY,
            gravZ = gravZ,
            dtSeconds = dt100us / 10000.0,
        )
    }
}
