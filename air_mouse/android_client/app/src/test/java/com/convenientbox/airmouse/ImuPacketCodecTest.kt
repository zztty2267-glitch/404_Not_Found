package com.convenientbox.airmouse

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream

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

    @Test
    fun btFrameCodecEncodesAndReadsMultiFrames() {
        val imuFrame = BtFrameCodec.encodeImuFrame(
            seq = 7L,
            flags = ImuPacketCodec.FLAG_CLUTCH_ACTIVE,
            gx = 0.25f,
            gy = -0.5f,
            gz = 1.25f,
            gravX = 0.0f,
            gravY = 9.8f,
            gravZ = 0.0f,
            dtSeconds = 0.0083,
        )
        assertEquals(34, imuFrame.size)
        val hex = imuFrame.joinToString("") { "%02x".format(it) }
        // 3 字节头 (0x01, 0x001f) + 31 字节 IMU 主体
        assertEquals(
            "011f0007000000010000803e000000bf0000a03f00000000cdcc1c41000000005300",
            hex,
        )

        val jsonFrame = BtFrameCodec.encodeJsonFrame("""{"type":"ping"}""")
        val stream = ByteArrayInputStream(imuFrame + jsonFrame)
        val first = BtFrameCodec.readFrame(stream)
        val second = BtFrameCodec.readFrame(stream)
        val eof = BtFrameCodec.readFrame(stream)

        assertNotNull(first)
        assertEquals(BtFrameCodec.FRAME_IMU, first!!.first)
        assertEquals(31, first.second.size)

        assertNotNull(second)
        assertEquals(BtFrameCodec.FRAME_JSON, second!!.first)
        assertEquals("""{"type":"ping"}""", String(second.second, Charsets.UTF_8))
        assertNull(eof)
    }

    @Test
    fun parseDualModeAndCertPinConfig() {
        val fakePin = "a".repeat(64)
        val cfg = PairingConfig.parseFromQr(
            "https://192.168.137.1:8765/?token=tok&hp=8764&up=8766&sp=8765&fp=$fakePin&bt=AA:BB:CC:DD:EE:FF"
        )
        assertNotNull(cfg)
        assertFalse(cfg!!.isBluetooth)
        assertEquals("192.168.137.1", cfg.ip)
        assertEquals(8765, cfg.httpsPort)
        assertEquals(fakePin, cfg.normalizedCertPin)
        assertEquals("AA:BB:CC:DD:EE:FF", cfg.btAddress)

        val btOnly = PairingConfig.parseFromQr(
            "bt://AABBCCDDEEFF?uuid=${BtFrameCodec.AIR_MOUSE_BT_UUID}&bt=AA:BB:CC:DD:EE:FF&name=LabPC"
        )
        assertNotNull(btOnly)
        assertTrue(btOnly!!.isBluetooth)
        assertEquals("AA:BB:CC:DD:EE:FF", btOnly.btAddress)
        assertEquals("LabPC", btOnly.btName)

        val btWithToken = PairingConfig.parseFromQr(
            "bt://AABBCCDDEEFF?name=LabPC&token=bt_tok_99"
        )
        assertNotNull(btWithToken)
        assertEquals("bt_tok_99", btWithToken!!.token)

        // 对抗性校验：拒绝 http:// 明文协议、userinfo/@ 注入及带换行的 Token
        assertNull(PairingConfig.parseFromQr("http://192.168.1.10:8764/?token=abc"))
        assertNull(PairingConfig.parseFromQr("https://192.168.1.1@evil.com:8765/?token=abc"))
        assertNull(PairingConfig.parseFromQr("""{"ip":"192.168.1.1/path","token":"xyz"}"""))
        assertFalse(PairingConfig.isValidHost("192.168.1.1:8765"))
        assertFalse(PairingConfig.isValidToken("bad token\n"))
        assertTrue(PairingConfig.isValidHost("192.168.137.1"))

        // ImuPacketCodec.packImuBody 公共编码与蓝牙帧头前 31 字节完全一致
        val sharedBody = ImuPacketCodec.packImuBody(7L, ImuPacketCodec.FLAG_CLUTCH_ACTIVE, 0.25f, -0.5f, 1.25f, 0f, 9.8f, 0f, 0.0083)
        assertArrayEquals(sharedBody, BtFrameCodec.packImuBody(7L, ImuPacketCodec.FLAG_CLUTCH_ACTIVE, 0.25f, -0.5f, 1.25f, 0f, 9.8f, 0f, 0.0083))
    }
}
