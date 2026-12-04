package com.convenientbox.airmouse

import java.io.EOFException
import java.io.IOException
import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.roundToInt

/**
 * 与 PC 端 python/air_mouse_bt.py 逐字节对齐的蓝牙 RFCOMM 二进制分帧编解码器。
 *
 * 帧头结构 (<BH，3 字节小端):
 * - frameType (u8, 1B): 0x01=IMU, 0x02=JSON, 0x03=PING, 0x04=PONG
 * - payloadLen (u16, 2B): 0..65535
 */
object BtFrameCodec {
    const val AIR_MOUSE_BT_UUID = "9a8c2f40-6d3b-4c71-b812-3f6a7c8d9e01"

    const val FRAME_IMU = 0x01
    const val FRAME_JSON = 0x02
    const val FRAME_PING = 0x03
    const val FRAME_PONG = 0x04

    const val HEADER_SIZE = 3
    const val IMU_BODY_SIZE = ImuPacketCodec.BODY_SIZE
    const val MAX_PAYLOAD_BYTES = 65535

    private fun finiteOrZero(v: Float): Float = if (v.isFinite()) v else 0f

    /**
     * 打包 31 字节蓝牙 IMU 数据主体（与 UDP 帧签名之前的前 31 字节结构完全同构）。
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
        val buf = ByteBuffer.allocate(IMU_BODY_SIZE).order(ByteOrder.LITTLE_ENDIAN)
        buf.putInt((seq and 0xFFFFFFFFL).toInt())
        buf.put((flags and 0xFF).toByte())
        buf.putFloat(finiteOrZero(gx))
        buf.putFloat(finiteOrZero(gy))
        buf.putFloat(finiteOrZero(gz))
        buf.putFloat(finiteOrZero(gravX))
        buf.putFloat(finiteOrZero(gravY))
        buf.putFloat(finiteOrZero(gravZ))
        buf.putShort((dt100us and 0xFFFF).toShort())
        return buf.array()
    }

    /**
     * 将任意载荷封装为 3 字节小端帧头 + 载荷的完整字节数组。
     */
    fun encodeFrame(frameType: Int, payload: ByteArray = ByteArray(0)): ByteArray {
        require(frameType in FRAME_IMU..FRAME_PONG) { "非法蓝牙帧类型: $frameType" }
        require(payload.size <= MAX_PAYLOAD_BYTES) { "蓝牙帧载荷超限: ${payload.size}" }
        val buf = ByteBuffer.allocate(HEADER_SIZE + payload.size).order(ByteOrder.LITTLE_ENDIAN)
        buf.put((frameType and 0xFF).toByte())
        buf.putShort((payload.size and 0xFFFF).toShort())
        buf.put(payload)
        return buf.array()
    }

    fun encodeImuFrame(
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
        val body = packImuBody(seq, flags, gx, gy, gz, gravX, gravY, gravZ, dtSeconds)
        return encodeFrame(FRAME_IMU, body)
    }

    fun encodeJsonFrame(jsonText: String): ByteArray {
        return encodeFrame(FRAME_JSON, jsonText.toByteArray(Charsets.UTF_8))
    }

    @Throws(IOException::class)
    private fun readFully(input: InputStream, target: ByteArray, length: Int): Boolean {
        var offset = 0
        while (offset < length) {
            val read = input.read(target, offset, length - offset)
            if (read < 0) {
                if (offset == 0) return false
                throw EOFException("蓝牙流在半帧处意外结束")
            }
            offset += read
        }
        return true
    }

    /**
     * 从蓝牙 RFCOMM 输入流同步读取下一完整帧；正常流结束返回 null。
     */
    @Throws(IOException::class)
    fun readFrame(input: InputStream): Pair<Int, ByteArray>? {
        val hdr = ByteArray(HEADER_SIZE)
        if (!readFully(input, hdr, HEADER_SIZE)) return null
        val buf = ByteBuffer.wrap(hdr).order(ByteOrder.LITTLE_ENDIAN)
        val frameType = buf.get().toInt() and 0xFF
        val payloadLen = buf.short.toInt() and 0xFFFF
        if (frameType !in FRAME_IMU..FRAME_PONG) {
            throw IOException("收到非法蓝牙帧类型: $frameType")
        }
        if (payloadLen > MAX_PAYLOAD_BYTES) {
            throw IOException("蓝牙帧长度超出上限: $payloadLen")
        }
        val payload = ByteArray(payloadLen)
        if (payloadLen > 0 && !readFully(input, payload, payloadLen)) {
            throw EOFException("蓝牙帧载荷未完整接收")
        }
        return frameType to payload
    }
}
