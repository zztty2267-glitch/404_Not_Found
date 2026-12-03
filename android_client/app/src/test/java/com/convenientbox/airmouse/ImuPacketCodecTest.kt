package com.convenientbox.airmouse

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * 验证 Kotlin 端 39 字节 IMU 二进制协议、跨语言测试向量与二维码解析逻辑。
 */
class ImuPacketCodecTest {

    @Test
    fun packMatchesPythonReferenceVector() {
        val key = ImuPacketCodec.deriveSessionKey("demo-token-2026")
        val packet = ImuPacketCodec.packImuPacket(
            seq = 7L,
            flags = ImuPacketCodec.FLAG_CLUTCH_ACTIVE,
            gx = 0.25f,
            gy = -0.5f,
            gz = 1.25f,
            gravX = 0.0f,
            gravY = 9.8f,
            gravZ = 0.0f,
            dtSeconds = 0.0083,
            sessionKey = key,
        )

        assertEquals(39, packet.size)
        val hex = packet.joinToString("") { "%02x".format(it) }
        // 与 python/air_mouse_engine.py 实算结果完全一致
        assertEquals(
            "07000000010000803e000000bf0000a03f00000000cdcc1c41000000005300c08c5058debaecb0",
            hex,
        )

        val unpacked = ImuPacketCodec.verifyAndUnpack(packet, key)
        assertNotNull(unpacked)
        assertEquals(7L, unpacked!!.seq)
        assertEquals(ImuPacketCodec.FLAG_CLUTCH_ACTIVE, unpacked.flags)
        assertEquals(0.25f, unpacked.gx, 1e-5f)

        // 篡改后验签必须失败
        val tampered = packet.copyOf()
        tampered[10] = (tampered[10].toInt() xor 0xFF).toByte()
        assertNull(ImuPacketCodec.verifyAndUnpack(tampered, key))
    }

    @Test
    fun parsePairingConfigFromUrlAndJson() {
        val fromHttpsUrl = PairingConfig.parseFromQr(
            "https://192.168.31.88:8765/?token=abc_123&hp=8764&up=8766"
        )
        assertNotNull(fromHttpsUrl)
        assertEquals("192.168.31.88", fromHttpsUrl!!.ip)
        assertEquals(8764, fromHttpsUrl.httpPort)
        assertEquals(8766, fromHttpsUrl.udpPort)
        assertEquals("abc_123", fromHttpsUrl.token)

        val fromJson = PairingConfig.parseFromQr(
            """{"v":1,"ip":"10.0.0.12","http_port":9001,"udp_port":9003,"token":"xyz"}"""
        )
        assertNotNull(fromJson)
        assertEquals("10.0.0.12", fromJson!!.ip)
        assertEquals(9001, fromJson.httpPort)
        assertEquals(9003, fromJson.udpPort)
        assertEquals("xyz", fromJson.token)

        assertNull(PairingConfig.parseFromQr("https://192.168.1.1/no_token"))
        // 对抗性校验：JSON 中端口越界必须被拒绝
        assertNull(
            PairingConfig.parseFromQr(
                """{"v":1,"ip":"10.0.0.12","http_port":99999,"udp_port":8766,"token":"xyz"}"""
            )
        )
    }

    @Test
    fun packSanitizesNonFiniteValues() {
        val key = ImuPacketCodec.deriveSessionKey("demo-token-2026")
        val packet = ImuPacketCodec.packImuPacket(
            seq = 1L,
            flags = 0,
            gx = Float.NaN,
            gy = Float.POSITIVE_INFINITY,
            gz = 0.1f,
            gravX = Float.NEGATIVE_INFINITY,
            gravY = 9.8f,
            gravZ = 0.0f,
            dtSeconds = Double.NaN,
            sessionKey = key,
        )
        assertEquals(39, packet.size)
        val unpacked = ImuPacketCodec.verifyAndUnpack(packet, key)
        assertNotNull(unpacked)
        assertEquals(0f, unpacked!!.gx, 1e-6f)
        assertEquals(0f, unpacked.gy, 1e-6f)
    }
}
