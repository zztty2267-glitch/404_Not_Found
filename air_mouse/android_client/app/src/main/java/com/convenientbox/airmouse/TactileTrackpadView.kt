package com.convenientbox.airmouse

import android.content.Context
import android.graphics.Canvas
import android.graphics.LinearGradient
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.SweepGradient
import android.os.SystemClock
import android.util.AttributeSet
import android.view.Choreographer
import android.widget.FrameLayout
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min

/**
 * 精密光学触控离合舞台。
 *
 * 视觉层序：
 * 1. 半透磨砂曜石底板（透出背后丝绸流光）
 * 2. 仪表级微点阵暗纹（手指附近微幅点亮）
 * 3. 中心微距光学十字准星（避开中心文字安全区）
 * 4. 跟随指尖的柔和冷银/冰青光学聚光晕 + 双击归中扩散双环
 * 5. 顶层外廓：静息为顶部受光斜角发丝边；激活态无缝切换为缓慢旋转的月光冷银流光描边
 */
class TactileTrackpadView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : FrameLayout(context, attrs, defStyleAttr) {

    private val density = resources.displayMetrics.density
    private val cornerRadius = 20f * density
    private val strokeWidth = 1.35f * density

    private val boundsRect = RectF()
    private val strokeRect = RectF()

    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val gridPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFFFFFFFF.toInt()
    }
    private val crosshairPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeWidth = 1.1f * density
    }
    private val glowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        isDither = true
    }
    private val ripplePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
    }
    private val bevelBorderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1.0f * density
    }
    private val sweepBorderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = strokeWidth
    }

    private var bevelShader: LinearGradient? = null
    private var sweepShader: SweepGradient? = null
    private val sweepMatrix = Matrix()

    // 预构建单位基准触点光晕，onDraw 帧内仅通过 Matrix 更新坐标，零分配
    private val touchGlowShader = RadialGradient(
        0f,
        0f,
        1f,
        intArrayOf(0xFF8CB8F2.toInt(), 0x5C46B8B0, 0x00000000),
        floatArrayOf(0f, 0.52f, 1f),
        Shader.TileMode.CLAMP,
    )
    private val touchGlowMatrix = Matrix()

    private var gridPoints = FloatArray(0)
    private var gridPointCount = 0

    private var activeTarget = false
    private var activeProgress = 0f
    private var sweepAngleDeg = 0f

    private var touching = false
    private var touchX = 0f
    private var touchY = 0f
    private var touchGlowAlpha = 0f

    private var rippleStartMs = 0L
    private var rippleX = 0f
    private var rippleY = 0f
    private var rippleRunning = false

    private var dimmed = false
    private var animScaleZero = false
    private var visualsResumed = false
    private var choreographerPosted = false

    private val frameCallback = object : Choreographer.FrameCallback {
        override fun doFrame(frameTimeNanos: Long) {
            choreographerPosted = false
            if (!visualsResumed || !isAttachedToWindow) return

            val targetAct = if (activeTarget) 1f else 0f
            activeProgress += (targetAct - activeProgress) * 0.20f
            if (kotlin.math.abs(targetAct - activeProgress) < 0.008f) {
                activeProgress = targetAct
            }

            val targetGlow = if (touching) 1f else 0f
            touchGlowAlpha += (targetGlow - touchGlowAlpha) * 0.22f
            if (kotlin.math.abs(targetGlow - touchGlowAlpha) < 0.008f) {
                touchGlowAlpha = targetGlow
            }

            if (activeProgress > 0.01f) {
                sweepAngleDeg = (sweepAngleDeg + 1.35f) % 360f
            }

            if (rippleRunning) {
                val elapsed = SystemClock.uptimeMillis() - rippleStartMs
                if (elapsed >= RIPPLE_DURATION_MS) {
                    rippleRunning = false
                }
            }

            invalidate()

            val needsMoreFrames =
                !dimmed && (
                    activeProgress > 0.01f ||
                        touchGlowAlpha > 0.01f ||
                        rippleRunning ||
                        kotlin.math.abs(targetAct - activeProgress) > 0.008f
                    )
            if (needsMoreFrames) {
                scheduleNextFrame()
            }
        }
    }

    init {
        setWillNotDraw(false)
    }

    fun setActive(active: Boolean) {
        if (activeTarget == active) return
        activeTarget = active
        if (animScaleZero) {
            activeProgress = if (active) 1f else 0f
        } else if (!dimmed && visualsResumed) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun setTouchPoint(x: Float, y: Float, isTouching: Boolean) {
        if (x.isFinite() && y.isFinite()) {
            touchX = x
            touchY = y
        }
        touching = isTouching
        if (animScaleZero) {
            touchGlowAlpha = if (isTouching) 1f else 0f
        } else if (!dimmed && visualsResumed) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun triggerRecenterRipple(x: Float = width * 0.5f, y: Float = height * 0.5f) {
        if (animScaleZero) return
        val maxW = width.toFloat().coerceAtLeast(1f)
        val maxH = height.toFloat().coerceAtLeast(1f)
        rippleX = if (x.isFinite() && x >= 0f) x.coerceIn(0f, maxW) else maxW * 0.5f
        rippleY = if (y.isFinite() && y >= 0f) y.coerceIn(0f, maxH) else maxH * 0.5f
        rippleStartMs = SystemClock.uptimeMillis()
        rippleRunning = true
        if (!dimmed && visualsResumed) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun setDimmed(dim: Boolean) {
        if (dimmed == dim) return
        dimmed = dim
        if (!dimmed && !animScaleZero && visualsResumed && (activeTarget || activeProgress > 0.01f || touching)) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun resumeVisuals() {
        visualsResumed = true
        animScaleZero = !TactileFeedbackHelper.isAnimatorEnabled(context)
        if (animScaleZero) {
            activeProgress = if (activeTarget) 1f else 0f
            touchGlowAlpha = if (touching) 1f else 0f
            rippleRunning = false
        } else if (!dimmed && (activeTarget || activeProgress > 0.01f || touching || rippleRunning)) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun pauseVisuals() {
        visualsResumed = false
        touching = false
        touchGlowAlpha = 0f
        if (choreographerPosted) {
            Choreographer.getInstance().removeFrameCallback(frameCallback)
            choreographerPosted = false
        }
    }

    private fun scheduleNextFrame() {
        if (!choreographerPosted && visualsResumed && isAttachedToWindow && !dimmed) {
            choreographerPosted = true
            Choreographer.getInstance().postFrameCallback(frameCallback)
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        if (!dimmed && !animScaleZero && visualsResumed && (activeTarget || activeProgress > 0.01f || touching || rippleRunning)) {
            scheduleNextFrame()
        }
    }

    override fun onDetachedFromWindow() {
        if (choreographerPosted) {
            Choreographer.getInstance().removeFrameCallback(frameCallback)
            choreographerPosted = false
        }
        super.onDetachedFromWindow()
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        if (w <= 0 || h <= 0) return

        boundsRect.set(0f, 0f, w.toFloat(), h.toFloat())
        val halfStroke = strokeWidth * 0.5f
        strokeRect.set(halfStroke, halfStroke, w - halfStroke, h - halfStroke)

        bevelShader = LinearGradient(
            0f,
            0f,
            0f,
            h.toFloat(),
            intArrayOf(0x3CD8E8FF, 0x16FFFFFF, 0x08FFFFFF),
            floatArrayOf(0f, 0.35f, 1f),
            Shader.TileMode.CLAMP,
        )

        sweepShader = SweepGradient(
            w * 0.5f,
            h * 0.5f,
            intArrayOf(
                0x18FFFFFF,
                0x5C6CA4F2,
                0xCCE2EEFF.toInt(),
                0x6646B8B0,
                0x18FFFFFF,
                0x486CA4F2,
                0x18FFFFFF,
            ),
            floatArrayOf(0f, 0.14f, 0.25f, 0.38f, 0.62f, 0.82f, 1f),
        )

        rebuildDotGrid(w.toFloat(), h.toFloat())
    }

    private fun rebuildDotGrid(w: Float, h: Float) {
        val step = 22f * density
        val margin = 20f * density
        val cols = max(0, ((w - margin * 2f) / step).toInt() + 1)
        val rows = max(0, ((h - margin * 2f) / step).toInt() + 1)
        val total = cols * rows
        if (total <= 0) {
            gridPoints = FloatArray(0)
            gridPointCount = 0
            return
        }
        val pts = FloatArray(total * 2)
        val startX = (w - (cols - 1) * step) * 0.5f
        val startY = (h - (rows - 1) * step) * 0.5f
        var idx = 0
        for (r in 0 until rows) {
            val y = startY + r * step
            for (c in 0 until cols) {
                pts[idx++] = startX + c * step
                pts[idx++] = y
            }
        }
        gridPoints = pts
        gridPointCount = total
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        if (dimmed) {
            fillPaint.shader = null
            fillPaint.color = 0xE6040508.toInt()
            canvas.drawRoundRect(boundsRect, cornerRadius, cornerRadius, fillPaint)
            return
        }

        // 1. 半透磨砂曜石底板
        fillPaint.shader = null
        fillPaint.color = TactileFeedbackHelper.lerpColor(0xB8080C14.toInt(), 0xCC0C1423.toInt(), activeProgress)
        canvas.drawRoundRect(boundsRect, cornerRadius, cornerRadius, fillPaint)

        // 2. 精密微点阵仪表暗纹
        if (gridPointCount > 0) {
            gridPaint.strokeCap = Paint.Cap.ROUND
            gridPaint.strokeWidth = 1.4f * density
            gridPaint.alpha = (16 + activeProgress * 18f).toInt()
            canvas.drawPoints(gridPoints, gridPaint)

            // 触点附近局部点亮
            if (touchGlowAlpha > 0.02f) {
                val radius = 84f * density
                gridPaint.strokeWidth = 1.9f * density
                for (i in 0 until gridPointCount) {
                    val px = gridPoints[i * 2]
                    val py = gridPoints[i * 2 + 1]
                    val d = hypot(px - touchX, py - touchY)
                    if (d < radius) {
                        val factor = 1f - d / radius
                        gridPaint.alpha = (touchGlowAlpha * factor * factor * 95f).toInt()
                        canvas.drawPoint(px, py, gridPaint)
                    }
                }
            }
        }

        // 3. 中心微距光学十字准星（避开中心文字留白）
        val cx = w * 0.5f
        val cy = h * 0.5f
        val innerGap = min(w, h) * 0.22f + activeProgress * 6f * density
        val tickLen = 10f * density
        crosshairPaint.color = 0xFFC8DCFA.toInt()
        crosshairPaint.alpha = (18 + activeProgress * 46f).toInt()
        if (innerGap + tickLen < min(w, h) * 0.45f) {
            canvas.drawLine(cx - innerGap - tickLen, cy, cx - innerGap, cy, crosshairPaint)
            canvas.drawLine(cx + innerGap, cy, cx + innerGap + tickLen, cy, crosshairPaint)
            canvas.drawLine(cx, cy - innerGap - tickLen, cx, cy - innerGap, crosshairPaint)
            canvas.drawLine(cx, cy + innerGap, cx, cy + innerGap + tickLen, crosshairPaint)
        }

        // 4. 手指光学聚光晕 + 微距光学校准十字标（零帧内分配）
        if (touchGlowAlpha > 0.01f) {
            val glowR = 96f * density
            touchGlowMatrix.setScale(glowR, glowR)
            touchGlowMatrix.postTranslate(touchX, touchY)
            touchGlowShader.setLocalMatrix(touchGlowMatrix)
            glowPaint.shader = touchGlowShader
            glowPaint.alpha = (touchGlowAlpha * 0.24f * 255f).toInt().coerceIn(0, 255)
            canvas.drawCircle(touchX, touchY, glowR, glowPaint)

            val retHalf = 3.5f * density
            crosshairPaint.color = 0xFFDCEAFE.toInt()
            crosshairPaint.alpha = (touchGlowAlpha * 90f).toInt().coerceIn(0, 95)
            canvas.drawLine(touchX - retHalf, touchY, touchX + retHalf, touchY, crosshairPaint)
            canvas.drawLine(touchX, touchY - retHalf, touchX, touchY + retHalf, crosshairPaint)
        }

        // 5. 双击归中扩散双环
        if (rippleRunning) {
            val p = ((SystemClock.uptimeMillis() - rippleStartMs).toFloat() / RIPPLE_DURATION_MS).coerceIn(0f, 1f)
            val ease = 1f - (1f - p) * (1f - p) * (1f - p)
            val maxR = min(w, h) * 0.48f

            val r1 = (16f * density) + ease * maxR
            ripplePaint.color = 0xFFDCEAFE.toInt()
            ripplePaint.alpha = ((1f - p) * 145f).toInt()
            ripplePaint.strokeWidth = 1.6f * density
            canvas.drawCircle(rippleX, rippleY, r1, ripplePaint)

            if (p > 0.12f) {
                val p2 = ((p - 0.12f) / 0.88f).coerceIn(0f, 1f)
                val r2 = (10f * density) + p2 * maxR * 0.78f
                ripplePaint.color = 0xFF46B8B0.toInt()
                ripplePaint.alpha = ((1f - p2) * 110f).toInt()
                ripplePaint.strokeWidth = 1.1f * density
                canvas.drawCircle(rippleX, rippleY, r2, ripplePaint)
            }
        }
    }

    override fun dispatchDraw(canvas: Canvas) {
        super.dispatchDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        if (dimmed) {
            bevelBorderPaint.shader = null
            bevelBorderPaint.color = 0x18FFFFFF
            canvas.drawRoundRect(strokeRect, cornerRadius, cornerRadius, bevelBorderPaint)
            return
        }

        // 静息斜角发丝边
        bevelBorderPaint.color = 0xFFFFFFFF.toInt()
        bevelBorderPaint.shader = bevelShader
        bevelBorderPaint.alpha = ((1f - activeProgress * 0.65f) * 255f).toInt().coerceIn(0, 255)
        canvas.drawRoundRect(strokeRect, cornerRadius, cornerRadius, bevelBorderPaint)

        // 激活态缓慢旋转冷银/冰青流光轮廓
        val sweep = sweepShader
        if (activeProgress > 0.01f && sweep != null) {
            sweepMatrix.setRotate(sweepAngleDeg, w * 0.5f, h * 0.5f)
            sweep.setLocalMatrix(sweepMatrix)
            sweepBorderPaint.shader = sweep
            sweepBorderPaint.alpha = (activeProgress * 235f).toInt().coerceIn(0, 255)
            canvas.drawRoundRect(strokeRect, cornerRadius, cornerRadius, sweepBorderPaint)
        }
    }

    companion object {
        private const val RIPPLE_DURATION_MS = 440L
    }
}
