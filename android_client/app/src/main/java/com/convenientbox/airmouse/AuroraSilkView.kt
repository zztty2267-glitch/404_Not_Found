package com.convenientbox.airmouse

import android.content.Context
import android.graphics.Canvas
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.RuntimeShader
import android.graphics.Shader
import android.os.Build
import android.os.SystemClock
import android.util.AttributeSet
import android.view.Choreographer
import android.view.View
import androidx.annotation.RequiresApi
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

/**
 * 全出血曜石丝绸流光背景画布。
 *
 * 视觉原则：
 * - 以深空曜石黑 (#05070B) 为基底，叠加低饱和深靛、雾钴与幽微冰青丝绸光带
 * - Android 13+ (API 33+) 启用原生 AGSL RuntimeShader 域扭曲着色器，呈现连续光学流光
 * - Android 8–12 (API 26–32) 无缝降级为硬件加速 Canvas 多层径向流光，保证全机型流畅零崩溃
 * - 极暗省电模式或退居后台时自动停帧，零额外电量损耗
 */
class AuroraSilkView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : View(context, attrs, defStyleAttr) {

    private interface SilkRenderer {
        fun render(
            canvas: Canvas,
            width: Float,
            height: Float,
            timeSec: Float,
            focusX: Float,
            focusY: Float,
            intensity: Float,
            pulse: Float,
            pulseX: Float,
            pulseY: Float,
        )
    }

    @RequiresApi(Build.VERSION_CODES.TIRAMISU)
    private class AgslSilkRenderer : SilkRenderer {
        private val shader = RuntimeShader(AGSL_SILK_SRC)
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            isDither = true
        }

        override fun render(
            canvas: Canvas,
            width: Float,
            height: Float,
            timeSec: Float,
            focusX: Float,
            focusY: Float,
            intensity: Float,
            pulse: Float,
            pulseX: Float,
            pulseY: Float,
        ) {
            shader.setFloatUniform("u_resolution", max(1f, width), max(1f, height))
            shader.setFloatUniform("u_time", timeSec)
            shader.setFloatUniform("u_focus", focusX, focusY)
            shader.setFloatUniform("u_intensity", intensity)
            shader.setFloatUniform("u_pulse", pulse)
            shader.setFloatUniform("u_pulse_origin", pulseX, pulseY)
            paint.shader = shader
            canvas.drawRect(0f, 0f, width, height, paint)
        }
    }

    private class CanvasSilkRenderer : SilkRenderer {
        private val basePaint = Paint()
        private val silkPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            isDither = true
        }
        private val pulsePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            isDither = true
        }
        private val shaderMatrix = Matrix()

        // 预创建单位基准径向渐变，渲染帧内仅通过 Matrix 变换与 Paint.alpha 零分配更新
        private val indigoShader = RadialGradient(
            0f,
            0f,
            1f,
            intArrayOf(0xFF163168.toInt(), 0x6E0D1B38, 0x0005070B),
            floatArrayOf(0f, 0.52f, 1f),
            Shader.TileMode.CLAMP,
        )
        private val tealShader = RadialGradient(
            0f,
            0f,
            1f,
            intArrayOf(0xFF1C5A68.toInt(), 0x5C10283E, 0x0005070B),
            floatArrayOf(0f, 0.55f, 1f),
            Shader.TileMode.CLAMP,
        )
        private val silverGlowShader = RadialGradient(
            0f,
            0f,
            1f,
            intArrayOf(0xFF6FA8E8.toInt(), 0x0005070B),
            floatArrayOf(0f, 1f),
            Shader.TileMode.CLAMP,
        )
        private val pulseRingShader = RadialGradient(
            0f,
            0f,
            1f,
            intArrayOf(0x0005070B, 0xFFB8DCFF.toInt(), 0x0005070B),
            floatArrayOf(0.35f, 0.72f, 1f),
            Shader.TileMode.CLAMP,
        )

        override fun render(
            canvas: Canvas,
            width: Float,
            height: Float,
            timeSec: Float,
            focusX: Float,
            focusY: Float,
            intensity: Float,
            pulse: Float,
            pulseX: Float,
            pulseY: Float,
        ) {
            basePaint.color = 0xFF05070B.toInt()
            canvas.drawRect(0f, 0f, width, height, basePaint)

            val minDim = max(1f, min(width, height))
            val lift = 1f + intensity * 0.45f

            // 第一束：深靛主光带
            val c1x = width * (0.28f + 0.14f * sin(timeSec * 0.23f) + (focusX - 0.5f) * 0.12f)
            val c1y = height * (0.26f + 0.12f * cos(timeSec * 0.19f) + (focusY - 0.5f) * 0.10f)
            val r1 = minDim * 0.92f
            shaderMatrix.setScale(r1, r1)
            shaderMatrix.postTranslate(c1x, c1y)
            indigoShader.setLocalMatrix(shaderMatrix)
            silkPaint.shader = indigoShader
            silkPaint.alpha = (255f * (0.42f * lift).coerceIn(0f, 1f)).toInt()
            canvas.drawRect(0f, 0f, width, height, silkPaint)

            // 第二束：幽微冰青丝绸呼吸光带
            val c2x = width * (0.76f + 0.12f * cos(timeSec * 0.17f))
            val c2y = height * (0.58f + 0.14f * sin(timeSec * 0.21f))
            val r2 = minDim * 0.85f
            shaderMatrix.setScale(r2, r2)
            shaderMatrix.postTranslate(c2x, c2y)
            tealShader.setLocalMatrix(shaderMatrix)
            silkPaint.shader = tealShader
            silkPaint.alpha = (255f * (0.28f * lift).coerceIn(0f, 1f)).toInt()
            canvas.drawRect(0f, 0f, width, height, silkPaint)

            // 第三束：跟随触控或飞鼠激活点的冷银反射晕
            val c3x = width * focusX
            val c3y = height * focusY
            val r3 = minDim * (0.48f + intensity * 0.16f)
            shaderMatrix.setScale(r3, r3)
            shaderMatrix.postTranslate(c3x, c3y)
            silverGlowShader.setLocalMatrix(shaderMatrix)
            silkPaint.shader = silverGlowShader
            silkPaint.alpha = (255f * (0.08f + intensity * 0.12f).coerceIn(0f, 1f)).toInt()
            canvas.drawRect(0f, 0f, width, height, silkPaint)

            if (pulse > 0.01f) {
                val pr = max(40f, minDim * (0.20f + (1f - pulse) * 0.65f))
                shaderMatrix.setScale(pr, pr)
                shaderMatrix.postTranslate(width * pulseX, height * pulseY)
                pulseRingShader.setLocalMatrix(shaderMatrix)
                pulsePaint.shader = pulseRingShader
                pulsePaint.alpha = (255f * (pulse * 0.18f).coerceIn(0f, 1f)).toInt()
                canvas.drawRect(0f, 0f, width, height, pulsePaint)
            }
        }
    }

    private val renderer: SilkRenderer = createRenderer()
    private val dimmedPaint = Paint().apply {
        color = 0xFF030407.toInt()
    }

    private var running = false
    private var dimmed = false
    private var animScaleZero = false
    private var choreographerPosted = false
    private var startUptimeMs = SystemClock.uptimeMillis()
    private var lastFrameNs = 0L

    private var targetFocusX = 0.50f
    private var targetFocusY = 0.56f
    private var currentFocusX = 0.50f
    private var currentFocusY = 0.56f

    private var targetIntensity = 0f
    private var currentIntensity = 0f

    private var pulseStrength = 0f
    private var pulseOriginX = 0.50f
    private var pulseOriginY = 0.56f

    private val frameCallback = object : Choreographer.FrameCallback {
        override fun doFrame(frameTimeNanos: Long) {
            choreographerPosted = false
            if (!running || dimmed || !isAttachedToWindow) return

            // 限制到 ~36fps，兼顾极高顺滑度与低电量消耗
            if (lastFrameNs == 0L || frameTimeNanos - lastFrameNs >= FRAME_INTERVAL_NS) {
                lastFrameNs = frameTimeNanos
                stepPhysics()
                invalidate()
            }

            if (!animScaleZero || pulseStrength > 0.01f || kotlin.math.abs(targetIntensity - currentIntensity) > 0.01f) {
                scheduleNextFrame()
            }
        }
    }

    private fun scheduleNextFrame() {
        if (!choreographerPosted && running && !dimmed && isAttachedToWindow) {
            choreographerPosted = true
            Choreographer.getInstance().postFrameCallback(frameCallback)
        }
    }

    private fun cancelScheduledFrame() {
        if (choreographerPosted) {
            Choreographer.getInstance().removeFrameCallback(frameCallback)
            choreographerPosted = false
        }
    }

    private fun createRenderer(): SilkRenderer {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            try {
                return AgslSilkRenderer()
            } catch (_: Throwable) {
            }
        }
        return CanvasSilkRenderer()
    }

    private fun stepPhysics() {
        currentFocusX += (targetFocusX - currentFocusX) * 0.14f
        currentFocusY += (targetFocusY - currentFocusY) * 0.14f
        currentIntensity += (targetIntensity - currentIntensity) * 0.16f
        if (pulseStrength > 0f) {
            pulseStrength = max(0f, pulseStrength - 0.038f)
        }
    }

    fun startAnimation() {
        animScaleZero = !TactileFeedbackHelper.isAnimatorEnabled(context)
        if (running) {
            scheduleNextFrame()
            return
        }
        running = true
        lastFrameNs = 0L
        scheduleNextFrame()
        invalidate()
    }

    fun stopAnimation() {
        if (!running) return
        running = false
        cancelScheduledFrame()
    }

    fun setDimmed(dim: Boolean) {
        if (dimmed == dim) return
        dimmed = dim
        if (dimmed) {
            cancelScheduledFrame()
        } else if (running) {
            lastFrameNs = 0L
            scheduleNextFrame()
        }
        invalidate()
    }

    fun setInteractiveState(nx: Float, ny: Float, active: Boolean) {
        targetFocusX = if (nx.isFinite()) nx.coerceIn(0.05f, 0.95f) else 0.50f
        targetFocusY = if (ny.isFinite()) ny.coerceIn(0.05f, 0.95f) else 0.56f
        targetIntensity = if (active) 1f else 0f
        if (animScaleZero) {
            scheduleNextFrame()
        }
    }

    fun triggerPulse(nx: Float = 0.5f, ny: Float = 0.56f) {
        pulseOriginX = if (nx.isFinite()) nx.coerceIn(0.05f, 0.95f) else 0.50f
        pulseOriginY = if (ny.isFinite()) ny.coerceIn(0.05f, 0.95f) else 0.56f
        pulseStrength = 1f
        if (animScaleZero) {
            scheduleNextFrame()
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        scheduleNextFrame()
    }

    override fun onDetachedFromWindow() {
        cancelScheduledFrame()
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        if (dimmed) {
            canvas.drawRect(0f, 0f, w, h, dimmedPaint)
            return
        }

        val elapsedSec = if (animScaleZero) {
            1.8f
        } else {
            (SystemClock.uptimeMillis() - startUptimeMs) * 0.001f
        }
        renderer.render(
            canvas = canvas,
            width = w,
            height = h,
            timeSec = elapsedSec,
            focusX = currentFocusX,
            focusY = currentFocusY,
            intensity = currentIntensity,
            pulse = pulseStrength,
            pulseX = pulseOriginX,
            pulseY = pulseOriginY,
        )
    }

    companion object {
        private const val FRAME_INTERVAL_NS = 27_000_000L

        // 桌面端 Graphite 丝绸流光着色器的 OLED 低饱和移动端调优版
        private const val AGSL_SILK_SRC = """
uniform float2 u_resolution;
uniform float u_time;
uniform float2 u_focus;
uniform float u_intensity;
uniform float u_pulse;
uniform float2 u_pulse_origin;

float hash(float2 p) {
    float h = dot(p, float2(127.1, 311.7));
    return fract(sin(h) * 43758.5453123);
}

float noise(float2 p) {
    float2 i = floor(p);
    float2 f = fract(p);
    float2 u = f * f * (3.0 - 2.0 * f);
    float a = hash(i);
    float b = hash(i + float2(1.0, 0.0));
    float c = hash(i + float2(0.0, 1.0));
    float d = hash(i + float2(1.0, 1.0));
    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
}

float2x2 rotMat(float a) {
    float c = cos(a);
    float s = sin(a);
    return float2x2(c, -s, s, c);
}

float fbm(float2 p) {
    float v = 0.0;
    float amp = 0.5;
    float2x2 r = rotMat(0.48);
    for (int i = 0; i < 3; i++) {
        v += amp * noise(p);
        p = r * p * 2.04 + float2(13.4, 7.2);
        amp *= 0.5;
    }
    return v;
}

float interleavedGradientNoise(float2 xy) {
    return fract(52.9829189 * fract(dot(xy, float2(0.06711056, 0.00583715))));
}

half4 main(float2 fragCoord) {
    float2 res = max(u_resolution, float2(1.0, 1.0));
    float2 uv = fragCoord / res;
    float aspect = res.x / res.y;

    float t = u_time * 0.085;
    float2 pt = float2((uv.x - 0.5) * aspect, uv.y - 0.5);
    float2 focusDelta = (uv - u_focus) * float2(aspect, 1.0);
    pt -= focusDelta * (0.045 + 0.065 * u_intensity);

    float2 q = float2(
        fbm(pt * 1.35 + float2(0.0, t * 0.48)),
        fbm(pt * 1.35 + float2(4.2, -t * 0.36))
    );
    float2 r = float2(
        fbm(pt * 1.55 + 1.85 * q + float2(1.9, t * 0.30)),
        fbm(pt * 1.55 + 1.85 * q + float2(7.6, -t * 0.25))
    );

    float warpField = clamp(fbm(pt * 1.2 + 2.0 * r + float2(0.0, t * 0.18)), 0.0, 1.0);
    float ribbonWave = sin(pt.y * 2.75 + pt.x * 1.10 + warpField * 4.8 + t * 1.25);
    float silk = smoothstep(-0.45, 0.92, ribbonWave) * smoothstep(0.18, 0.94, warpField);

    float causticArg = (pt.y * 2.35 - pt.x * 0.90) + warpField * 5.2 - t * 1.05;
    float ridgeBase = max(0.0001, 1.0 - abs(sin(causticArg)));
    float ridge = pow(ridgeBase, 5.0) * smoothstep(0.24, 0.88, q.x);

    float focusDist = length((uv - u_focus) * float2(aspect, 1.0));
    float focusGlow = exp(-focusDist * focusDist * 5.8) * (0.28 + 0.72 * u_intensity);

    float pulseDist = length((uv - u_pulse_origin) * float2(aspect, 1.0));
    float pulseRingR = 0.08 + (1.0 - u_pulse) * 0.68;
    float pulseWave = exp(-pow((pulseDist - pulseRingR) * 7.5, 2.0)) * u_pulse;

    float vignette = clamp(1.0 - 0.38 * dot(uv - 0.5, uv - 0.5), 0.45, 1.0);
    float activeLift = 1.0 + 0.35 * u_intensity;

    // 低调克制的曜石/冷靛/冰青/月光银色阶
    float3 baseAbyss = float3(0.020, 0.027, 0.043);
    float3 deepIndigo = float3(0.045, 0.095, 0.210);
    float3 cobaltSilk = float3(0.110, 0.255, 0.510);
    float3 arcticTeal = float3(0.085, 0.380, 0.425);
    float3 silverCrest = float3(0.560, 0.720, 0.880);

    float3 col = baseAbyss;
    col = mix(col, deepIndigo, smoothstep(0.14, 0.88, warpField) * 0.75 * activeLift);
    col += cobaltSilk * silk * 0.34 * activeLift;
    col += arcticTeal * smoothstep(0.28, 0.92, r.y) * silk * 0.26 * activeLift;
    col += silverCrest * ridge * 0.16 * activeLift;
    col += silverCrest * focusGlow * 0.14;
    col += silverCrest * pulseWave * 0.22;

    col *= vignette;
    float dither = (interleavedGradientNoise(fragCoord) - 0.5) * (1.5 / 255.0);
    col = clamp(col + dither, 0.0, 1.0);

    return half4(half3(col), half(1.0));
}
"""
    }
}
