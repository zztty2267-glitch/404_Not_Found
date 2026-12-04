package com.convenientbox.airmouse

import android.annotation.SuppressLint
import android.content.Context
import android.os.Build
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import android.text.SpannableString
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.text.style.TypefaceSpan
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.animation.DecelerateInterpolator
import androidx.core.content.ContextCompat

/**
 * 精密物理微动弹簧动效与分层触觉反馈引擎。
 *
 * 为主屏按键、拨片与滚轮提供统一的机械微动按压手感（沉稳阻尼下沉 + 干脆复位），
 * 并按操作语义提供分级触觉脉冲（兼容 API 26–35）。
 */
object TactileFeedbackHelper {

    private val pressInterpolator = DecelerateInterpolator(2.0f)
    private val releaseInterpolator = DecelerateInterpolator(2.2f)
    private var lastWheelTickMs = 0L
    private var lastWheelDetentMs = 0L

    private fun getVibrator(context: Context): Vibrator? {
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vm = context.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as? VibratorManager
                vm?.defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                context.getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator
            }
        } catch (_: Throwable) {
            null
        }
    }

    /** 清脆微动咔哒（左键及主要物理音量左键按下） */
    fun clickCrisp(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_CLICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_CLICK, 0.85f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_CLICK)
            } else {
                VibrationEffect.createOneShot(12L, 95)
            }
        }
    }

    /** 沉稳微动咔哒（右键按下，与左键形成细腻触感区分） */
    fun rightClickCrisp(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_CLICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_CLICK, 0.68f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_CLICK)
            } else {
                VibrationEffect.createOneShot(14L, 78)
            }
        }
    }

    /** 轻柔机械回弹（按键松手、触控离合释放） */
    fun releaseSoft(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_LOW_TICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_LOW_TICK, 0.45f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)
            } else {
                VibrationEffect.createOneShot(6L, 45)
            }
        }
    }

    /** 滚轮精密棘轮刻度感（含最小节流防粘连） */
    fun wheelTick(context: Context) {
        val now = SystemClock.uptimeMillis()
        if (now - lastWheelTickMs < 24L) return
        lastWheelTickMs = now
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_LOW_TICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_LOW_TICK, 0.55f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)
            } else {
                VibrationEffect.createOneShot(7L, 52)
            }
        }
    }

    /** 滚轮细腻动态棘轮震感（按瞬时滑动速度线性插值震动强度，18ms 节流防粘连） */
    fun wheelDetent(context: Context, speedNorm: Float = 0.35f) {
        val now = SystemClock.uptimeMillis()
        if (now - lastWheelDetentMs < 18L) return
        lastWheelDetentMs = now
        val s = speedNorm.coerceIn(0f, 1f)
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_LOW_TICK)
            ) {
                val scale = (0.34f + s * 0.42f).coerceIn(0.30f, 0.80f)
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_LOW_TICK, scale)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_TICK)
            ) {
                val scale = (0.28f + s * 0.36f).coerceIn(0.25f, 0.68f)
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_TICK, scale)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)
            } else {
                val amp = (34 + (s * 42f).toInt()).coerceIn(32, 76)
                VibrationEffect.createOneShot(if (s > 0.5f) 6L else 5L, amp)
            }
        }
    }

    /** 复位键按下进入手腕回正暂停态时的轻触确认 */
    fun pauseClutchTap(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_TICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_TICK, 0.48f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)
            } else {
                VibrationEffect.createOneShot(7L, 50)
            }
        }
    }

    /** 普通快捷键与功能键轻脆按压感 */
    fun keyTap(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_TICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_TICK, 0.65f)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)
            } else {
                VibrationEffect.createOneShot(9L, 62)
            }
        }
    }

    /** 激光笔离合唤醒微震 */
    fun clutchEngage(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(VibrationEffect.Composition.PRIMITIVE_TICK)
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_TICK, 0.50f)
                    .compose()
            } else {
                VibrationEffect.createOneShot(8L, 48)
            }
        }
    }

    /** 指针归中 / 连接配对沉稳确认震感 */
    fun confirmRecenter(context: Context) {
        vibrateSafely(context) { vib ->
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R &&
                vib.areAllPrimitivesSupported(
                    VibrationEffect.Composition.PRIMITIVE_CLICK,
                    VibrationEffect.Composition.PRIMITIVE_TICK,
                )
            ) {
                VibrationEffect.startComposition()
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_CLICK, 0.72f)
                    .addPrimitive(VibrationEffect.Composition.PRIMITIVE_TICK, 0.55f, 38)
                    .compose()
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_DOUBLE_CLICK)
            } else {
                VibrationEffect.createOneShot(16L, 85)
            }
        }
    }

    private inline fun vibrateSafely(context: Context, builder: (Vibrator) -> VibrationEffect) {
        try {
            val vib = getVibrator(context) ?: return
            if (!vib.hasVibrator()) return
            vib.vibrate(builder(vib))
        } catch (_: Throwable) {
        }
    }

    fun isAnimatorEnabled(context: Context): Boolean {
        return try {
            Settings.Global.getFloat(
                context.contentResolver,
                Settings.Global.ANIMATOR_DURATION_SCALE,
                1f,
            ) > 0f
        } catch (_: Throwable) {
            true
        }
    }

    /**
     * 线性插值 ARGB 颜色（对非有限插值因子做安全兜底）。
     */
    fun lerpColor(startColor: Int, endColor: Int, fraction: Float): Int {
        val f = if (fraction.isFinite()) fraction.coerceIn(0f, 1f) else 0f
        val sa = (startColor ushr 24) and 0xFF
        val sr = (startColor ushr 16) and 0xFF
        val sg = (startColor ushr 8) and 0xFF
        val sb = startColor and 0xFF

        val ea = (endColor ushr 24) and 0xFF
        val er = (endColor ushr 16) and 0xFF
        val eg = (endColor ushr 8) and 0xFF
        val eb = endColor and 0xFF

        val a = (sa + (ea - sa) * f).toInt()
        val r = (sr + (er - sr) * f).toInt()
        val g = (sg + (eg - sg) * f).toInt()
        val b = (sb + (eb - sb) * f).toInt()
        return (a shl 24) or (r shl 16) or (g shl 8) or b
    }

    /**
     * 执行机械阻尼感按压/回弹形变动画（自动尊重系统减动效设置）。
     */
    fun animatePressState(
        view: View,
        pressed: Boolean,
        scaleDown: Float = 0.96f,
        translateDp: Float = 1.2f,
    ) {
        view.animate().cancel()
        if (!isAnimatorEnabled(view.context)) {
            view.scaleX = 1f
            view.scaleY = 1f
            view.translationY = 0f
            return
        }
        val density = view.resources.displayMetrics.density
        if (pressed) {
            view.animate()
                .scaleX(scaleDown)
                .scaleY(scaleDown)
                .translationY(translateDp * density)
                .setDuration(65L)
                .setInterpolator(pressInterpolator)
                .start()
        } else {
            view.animate()
                .scaleX(1f)
                .scaleY(1f)
                .translationY(0f)
                .setDuration(140L)
                .setInterpolator(releaseInterpolator)
                .start()
        }
    }

    /**
     * 为可点击按钮装配不拦截点击的微动按压物理手感、材质切换与越界滑出自动取消。
     */
    @SuppressLint("ClickableViewAccessibility")
    fun attachKeyPhysics(
        view: View,
        normalBgRes: Int? = null,
        pressedBgRes: Int? = null,
        scaleDown: Float = 0.955f,
        hapticOnDown: Boolean = true,
        onResetBackground: ((View) -> Unit)? = null,
    ) {
        val touchSlop = ViewConfiguration.get(view.context).scaledTouchSlop.toFloat()
        var isInsidePressed = false

        val resetVisual = { v: View ->
            if (isInsidePressed) {
                isInsidePressed = false
                when {
                    onResetBackground != null -> onResetBackground(v)
                    normalBgRes != null -> v.setBackgroundResource(normalBgRes)
                }
                animatePressState(v, pressed = false)
            }
        }

        view.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    isInsidePressed = true
                    if (hapticOnDown) keyTap(v.context)
                    if (pressedBgRes != null) v.setBackgroundResource(pressedBgRes)
                    animatePressState(v, pressed = true, scaleDown = scaleDown, translateDp = 1.1f)
                }

                MotionEvent.ACTION_MOVE -> {
                    if (isInsidePressed && !isPointInsideView(v, ev.x, ev.y, touchSlop)) {
                        resetVisual(v)
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    resetVisual(v)
                }
            }
            // 不消费事件，保持 OnClickListener 与父容器滑动完全正常
            false
        }
    }

    /**
     * 为高频快捷键（退格、PC音量加减）装配「单点轻触 + 长按 360ms 后 75ms 连发」机械手感。
     * 返回取消连发与复位的清理函数，供 Activity 在切后台或失焦时统一停止连发。
     */
    @SuppressLint("ClickableViewAccessibility")
    fun attachRepeatableKeyPhysics(
        view: View,
        normalBgRes: Int,
        pressedBgRes: Int,
        scaleDown: Float = 0.94f,
        onSingleTap: () -> Unit,
        onRepeat: () -> Unit,
    ): () -> Unit {
        val touchSlop = ViewConfiguration.get(view.context).scaledTouchSlop.toFloat()
        var isInsidePressed = false
        var repeated = false

        val repeatRunnable = object : Runnable {
            override fun run() {
                if (!isInsidePressed || !view.isAttachedToWindow) return
                repeated = true
                wheelTick(view.context)
                onRepeat()
                view.postDelayed(this, REPEAT_INTERVAL_MS)
            }
        }

        val cancelAndReset = { v: View ->
            v.removeCallbacks(repeatRunnable)
            if (isInsidePressed) {
                isInsidePressed = false
                v.setBackgroundResource(normalBgRes)
                animatePressState(v, pressed = false)
            }
        }

        view.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
            override fun onViewAttachedToWindow(v: View) {}
            override fun onViewDetachedFromWindow(v: View) {
                cancelAndReset(v)
            }
        })

        view.setOnClickListener { onSingleTap() }

        view.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    isInsidePressed = true
                    repeated = false
                    keyTap(v.context)
                    v.setBackgroundResource(pressedBgRes)
                    animatePressState(v, pressed = true, scaleDown = scaleDown, translateDp = 1.1f)
                    v.removeCallbacks(repeatRunnable)
                    v.postDelayed(repeatRunnable, REPEAT_INITIAL_DELAY_MS)
                    true
                }

                MotionEvent.ACTION_MOVE -> {
                    if (isInsidePressed && !isPointInsideView(v, ev.x, ev.y, touchSlop)) {
                        cancelAndReset(v)
                    }
                    true
                }

                MotionEvent.ACTION_UP -> {
                    val shouldClick = isInsidePressed && !repeated
                    cancelAndReset(v)
                    if (shouldClick) {
                        v.performClick()
                    }
                    true
                }

                MotionEvent.ACTION_CANCEL -> {
                    cancelAndReset(v)
                    true
                }

                else -> false
            }
        }
        return { cancelAndReset(view) }
    }

    private fun isPointInsideView(view: View, x: Float, y: Float, slop: Float): Boolean {
        return x >= -slop && x <= view.width + slop && y >= -slop && y <= view.height + slop
    }

    private const val REPEAT_INITIAL_DELAY_MS = 360L
    private const val REPEAT_INTERVAL_MS = 75L

    /**
     * 构造底部鼠标拨片的双层精密排版标签（主中文标题 + 次行可选物理音量角标）。
     */
    fun buildPaddleLabel(
        context: Context,
        primary: String,
        badge: String?,
    ): CharSequence {
        if (badge.isNullOrEmpty()) {
            val s = SpannableString(primary)
            s.setSpan(TypefaceSpan("sans-serif-medium"), 0, primary.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            return s
        }
        val full = "$primary\n$badge"
        val s = SpannableString(full)
        val pEnd = primary.length
        val bStart = pEnd + 1
        s.setSpan(TypefaceSpan("sans-serif-medium"), 0, pEnd, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        s.setSpan(
            ForegroundColorSpan(ContextCompat.getColor(context, R.color.text_primary)),
            0,
            pEnd,
            Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
        )
        s.setSpan(TypefaceSpan("monospace"), bStart, full.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        s.setSpan(RelativeSizeSpan(0.78f), bStart, full.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        s.setSpan(
            ForegroundColorSpan(ContextCompat.getColor(context, R.color.text_secondary)),
            bStart,
            full.length,
            Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
        )
        return s
    }
}
