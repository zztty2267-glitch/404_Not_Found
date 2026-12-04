package com.convenientbox.airmouse

import android.content.Context
import android.graphics.Canvas
import android.graphics.LinearGradient
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Shader
import android.os.Build
import android.util.AttributeSet
import android.view.Choreographer
import android.view.View
import androidx.core.view.ViewCompat
import kotlin.math.abs

/**
 * 精密金属棘轮滚轮条视图。
 *
 * 通过硬件绘制的物理刻度线循环滚动、松手阻尼飞轮余韵（纯视觉惯性，不误发 PC 指令）
 * 与随指触点冷银微光，替代传统文字标签条，呈现实体阻尼棘轮手感。
 */
class TactileWheelStripView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
    defStyleAttr: Int = 0,
) : View(context, attrs, defStyleAttr) {

    private val density = resources.displayMetrics.density
    private val cornerRadius = 16f * density
    private val notchSpacing = 12f * density

    private val rect = RectF()
    private val strokeRect = RectF()
    private val clipPath = Path()
    private val arrowPath = Path()
    private val gestureExclusionRect = Rect()
    private val gestureExclusionList = listOf(gestureExclusionRect)

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 1.15f * density
    }
    private val notchPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
    }
    private val arrowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
        strokeWidth = 1.4f * density
    }
    private val touchGlowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        isDither = true
    }

    // 预构建单位基准光晕，onDraw 帧内仅更新 Matrix，零对象分配
    private val touchGlowShader = RadialGradient(
        0f,
        0f,
        1f,
        intArrayOf(0xFF8CB8F2.toInt(), 0x6046B8B0, 0x00000000),
        floatArrayOf(0f, 0.55f, 1f),
        Shader.TileMode.CLAMP,
    )
    private val touchGlowMatrix = Matrix()

    private var engaged = false
    private var engageAlpha = 0f
    private var touchY = 0f
    private var scrollPhasePx = 0f
    private var lastStepDy = 0f
    private var coastVelocityPx = 0f

    private var idleBorderShader: LinearGradient? = null
    private var activeBorderShader: LinearGradient? = null
    private var choreographerPosted = false

    @Volatile
    private var animatorEnabled = true

    private val frameCallback = object : Choreographer.FrameCallback {
        override fun doFrame(frameTimeNanos: Long) {
            choreographerPosted = false
            if (!isAttachedToWindow) return

            val animDisabled = !animatorEnabled
            val targetAlpha = if (engaged) 1f else 0f
            if (animDisabled) {
                engageAlpha = targetAlpha
                coastVelocityPx = 0f
            } else {
                engageAlpha += (targetAlpha - engageAlpha) * 0.24f
                if (abs(targetAlpha - engageAlpha) < 0.01f) {
                    engageAlpha = targetAlpha
                }
                if (!engaged && abs(coastVelocityPx) > 0.25f) {
                    stepScrollPhase(coastVelocityPx)
                    coastVelocityPx *= 0.86f
                    if (abs(coastVelocityPx) <= 0.25f) {
                        coastVelocityPx = 0f
                    }
                }
            }

            invalidate()

            val needsNext =
                !animDisabled && (abs(targetAlpha - engageAlpha) > 0.01f || (!engaged && abs(coastVelocityPx) > 0.25f))
            if (needsNext) {
                scheduleNextFrame()
            }
        }
    }

    init {
        importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_YES
    }

    fun resumeVisuals() {
        animatorEnabled = TactileFeedbackHelper.isAnimatorEnabled(context)
        if (!animatorEnabled) {
            engageAlpha = if (engaged) 1f else 0f
            coastVelocityPx = 0f
        } else if (abs((if (engaged) 1f else 0f) - engageAlpha) > 0.01f || (!engaged && abs(coastVelocityPx) > 0.25f)) {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun setEngaged(isEngaged: Boolean, pointerY: Float = height * 0.5f) {
        val wasEngaged = engaged
        engaged = isEngaged
        touchY = if (pointerY.isFinite()) pointerY else height * 0.5f
        val animEnabled = animatorEnabled
        if (isEngaged) {
            coastVelocityPx = 0f
            if (!wasEngaged) lastStepDy = 0f
        } else if (wasEngaged && animEnabled) {
            // 松手时仅承接视觉飞轮惯性，绝不额外发送 PC 滚轮信号
            coastVelocityPx = lastStepDy.coerceIn(-18f, 18f)
            lastStepDy = 0f
        }
        if (!animEnabled) {
            engageAlpha = if (isEngaged) 1f else 0f
            coastVelocityPx = 0f
        } else {
            scheduleNextFrame()
        }
        invalidate()
    }

    fun addScrollOffset(dy: Float) {
        if (!dy.isFinite()) return
        lastStepDy = dy
        stepScrollPhase(dy)
        invalidate()
    }

    fun pauseVisuals() {
        engaged = false
        engageAlpha = 0f
        coastVelocityPx = 0f
        lastStepDy = 0f
        if (choreographerPosted) {
            Choreographer.getInstance().removeFrameCallback(frameCallback)
            choreographerPosted = false
        }
        invalidate()
    }

    private fun stepScrollPhase(dy: Float) {
        scrollPhasePx = (scrollPhasePx + dy) % notchSpacing
        if (scrollPhasePx < 0f) scrollPhasePx += notchSpacing
    }

    private fun scheduleNextFrame() {
        if (!choreographerPosted && isAttachedToWindow) {
            choreographerPosted = true
            Choreographer.getInstance().postFrameCallback(frameCallback)
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        animatorEnabled = TactileFeedbackHelper.isAnimatorEnabled(context)
    }

    override fun onDetachedFromWindow() {
        if (choreographerPosted) {
            Choreographer.getInstance().removeFrameCallback(frameCallback)
            choreographerPosted = false
        }
        super.onDetachedFromWindow()
    }

    override fun onLayout(changed: Boolean, left: Int, top: Int, right: Int, bottom: Int) {
        super.onLayout(changed, left, top, right, bottom)
        // Android 10+ 右边缘搓动滚轮易误触系统侧滑返回，按 200dp 上限居中设置安全排除区
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && width > 0 && height > 0) {
            val maxExclPx = (196f * density).toInt()
            val exclH = height.coerceAtMost(maxExclPx)
            val topY = ((height - exclH) / 2).coerceAtLeast(0)
            gestureExclusionRect.set(0, topY, width, topY + exclH)
            ViewCompat.setSystemGestureExclusionRects(this, gestureExclusionList)
        }
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        if (w <= 0 || h <= 0) return

        rect.set(0f, 0f, w.toFloat(), h.toFloat())
        val halfStroke = borderPaint.strokeWidth * 0.5f
        strokeRect.set(halfStroke, halfStroke, w - halfStroke, h - halfStroke)
        clipPath.reset()
        clipPath.addRoundRect(rect, cornerRadius, cornerRadius, Path.Direction.CW)

        idleBorderShader = LinearGradient(
            0f,
            0f,
            0f,
            h.toFloat(),
            intArrayOf(0x2EFFFFFF, 0x14FFFFFF, 0x08FFFFFF),
            floatArrayOf(0f, 0.35f, 1f),
            Shader.TileMode.CLAMP,
        )
        activeBorderShader = LinearGradient(
            0f,
            0f,
            0f,
            h.toFloat(),
            intArrayOf(0x99C8DCFA.toInt(), 0x6669A6FF, 0x4446B8B0),
            floatArrayOf(0f, 0.5f, 1f),
            Shader.TileMode.CLAMP,
        )
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return

        // 1. 曜石凹槽基底（随按压透明度平滑过渡）
        bgPaint.color = TactileFeedbackHelper.lerpColor(0xB8090D15.toInt(), 0xD90E1626.toInt(), engageAlpha)
        canvas.drawRoundRect(rect, cornerRadius, cornerRadius, bgPaint)

        // 2. 手指纵向光学微光晕（零帧内分配）
        if (engageAlpha > 0.02f) {
            val clampedY = touchY.coerceIn(0f, h)
            val glowR = 54f * density
            touchGlowMatrix.setScale(glowR, glowR)
            touchGlowMatrix.postTranslate(w * 0.5f, clampedY)
            touchGlowShader.setLocalMatrix(touchGlowMatrix)
            touchGlowPaint.shader = touchGlowShader
            touchGlowPaint.alpha = (engageAlpha * 0.25f * 255f).toInt().coerceIn(0, 255)
            canvas.save()
            canvas.clipPath(clipPath)
            canvas.drawCircle(w * 0.5f, clampedY, glowR, touchGlowPaint)
            canvas.restore()
        }

        val cx = w * 0.5f
        val cy = h * 0.5f

        // 3. 上下精致微箭头
        drawChevron(canvas, cx, 18f * density, up = true)
        drawChevron(canvas, cx, h - 18f * density, up = false)

        // 4. 精密金属棘轮刻线（随手指位移物理循环滚动）
        val topBound = 36f * density
        val bottomBound = h - 36f * density
        if (bottomBound > topBound) {
            val halfSpan = (bottomBound - topBound) * 0.5f
            var y = topBound + scrollPhasePx
            while (y <= bottomBound) {
                val distNorm = abs(y - cy) / halfSpan.coerceAtLeast(1f)
                val centerWeight = (1f - distNorm).coerceIn(0f, 1f)
                val lineHalfW = (5.5f + centerWeight * 8.5f) * density
                val alphaBase = (24 + engageAlpha * 18f).toInt()
                val alphaBoost = (centerWeight * centerWeight * (92f + engageAlpha * 63f)).toInt()

                notchPaint.color = if (centerWeight > 0.72f) 0xFFC8DCFA.toInt() else 0xFF9BA8BD.toInt()
                notchPaint.alpha = (alphaBase + alphaBoost).coerceIn(0, 235)
                notchPaint.strokeWidth = if (centerWeight > 0.80f) 1.65f * density else 1.15f * density
                canvas.drawLine(cx - lineHalfW, y, cx + lineHalfW, y, notchPaint)
                y += notchSpacing
            }
        }

        // 5. 外缘高光描边（静息边与流光边平滑叠加）
        borderPaint.shader = idleBorderShader
        borderPaint.alpha = ((1f - engageAlpha * 0.6f) * 255f).toInt().coerceIn(0, 255)
        canvas.drawRoundRect(strokeRect, cornerRadius, cornerRadius, borderPaint)

        if (engageAlpha > 0.02f && activeBorderShader != null) {
            borderPaint.shader = activeBorderShader
            borderPaint.alpha = (engageAlpha * 255f).toInt().coerceIn(0, 255)
            canvas.drawRoundRect(strokeRect, cornerRadius, cornerRadius, borderPaint)
        }
    }

    private fun drawChevron(canvas: Canvas, cx: Float, cy: Float, up: Boolean) {
        val arm = 4.2f * density
        val dy = if (up) 2.5f * density else -2.5f * density
        arrowPath.reset()
        arrowPath.moveTo(cx - arm, cy + dy)
        arrowPath.lineTo(cx, cy - dy)
        arrowPath.lineTo(cx + arm, cy + dy)
        arrowPaint.color = TactileFeedbackHelper.lerpColor(0xFF748196.toInt(), 0xFFDCEAFE.toInt(), engageAlpha)
        canvas.drawPath(arrowPath, arrowPaint)
    }
}
