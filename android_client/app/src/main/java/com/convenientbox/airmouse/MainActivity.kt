package com.convenientbox.airmouse

import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.annotation.SuppressLint
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.os.Bundle
import android.os.SystemClock
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.animation.DecelerateInterpolator
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.SeekBar
import androidx.activity.OnBackPressedCallback
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.widget.doAfterTextChanged
import com.convenientbox.airmouse.databinding.ActivityMainBinding
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.snackbar.Snackbar
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.roundToInt

/**
 * ConvenientBox 手机空中飞鼠 Android 原生主界面。
 *
 * 核心特性：
 * 1. 前台 dispatchKeyEvent 100% 拦截物理音量加减键并屏蔽系统音量条，支持左键按住拖拽与右键菜单
 * 2. 120Hz UDP 陀螺仪 + 重力矢量推流，配合全出血曜石丝绸流光背景与光学触控离合舞台
 * 3. 自定义 PcInputEditText 实时转发中文输入法与语音听写结果
 * 4. 机械微动弹簧按压动画、分级触觉脉冲、可操作 Snackbar 引导与预测性系统返回支持
 */
class MainActivity : AppCompatActivity(), AirMouseClient.Listener {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: PrefsStore
    private lateinit var client: AirMouseClient
    private lateinit var sensorController: ImuSensorController

    // 记录当前按下的物理音量键及其映射的 PC 鼠标按键（避免设置变更或失焦时漏释放）
    private val activeVolumeButtons = mutableMapOf<Int, String>()
    private val activeRepeatCancels = mutableListOf<() -> Unit>()
    private var touchClutchActive = false
    private var touchLeftHeld = false
    private var touchRightHeld = false
    private var leftVisualPressed = false
    private var rightVisualPressed = false
    private var connDotPulseAnimator: ObjectAnimator? = null

    private val settingsBackCallback = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() {
            toggleSettingsDrawer(false)
        }
    }

    private val scanLauncher = registerForActivityResult(ScanContract()) { result ->
        val contents = result.contents ?: return@registerForActivityResult
        val parsed = PairingConfig.parseFromQr(contents)
        if (parsed == null) {
            showSnackbar("二维码格式无效，请扫描 ConvenientBox 配对码", "重试") {
                launchQrScanner()
            }
            return@registerForActivityResult
        }
        TactileFeedbackHelper.confirmRecenter(this)
        prefs.lastConfig = parsed
        client.connect(parsed)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // 全出血透明系统栏，让底层丝绸流光铺满屏幕边缘
        WindowCompat.setDecorFitsSystemWindows(window, false)
        @Suppress("DEPRECATION")
        window.statusBarColor = Color.TRANSPARENT
        @Suppress("DEPRECATION")
        window.navigationBarColor = Color.TRANSPARENT

        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        onBackPressedDispatcher.addCallback(this, settingsBackCallback)

        // 适配 Android 15 默认 Edge-to-Edge：前景交互容器叠加状态栏/挖孔区/底部导航栏/软键盘安全内边距
        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }
        val basePadLeft = binding.rootContainer.paddingLeft
        val basePadTop = binding.rootContainer.paddingTop
        val basePadRight = binding.rootContainer.paddingRight
        val basePadBottom = binding.rootContainer.paddingBottom
        ViewCompat.setOnApplyWindowInsetsListener(binding.rootContainer) { view, windowInsets ->
            val insets = windowInsets.getInsets(
                WindowInsetsCompat.Type.systemBars()
                    or WindowInsetsCompat.Type.displayCutout()
                    or WindowInsetsCompat.Type.ime()
            )
            view.setPadding(
                basePadLeft + insets.left,
                basePadTop + insets.top,
                basePadRight + insets.right,
                basePadBottom + insets.bottom,
            )
            windowInsets
        }
        ViewCompat.requestApplyInsets(binding.rootContainer)

        // 保持前台亮屏（配合极暗省电模式实现低功耗盲操）
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        prefs = PrefsStore(this)
        client = AirMouseClient(this)
        sensorController = ImuSensorController(this, client)

        initUiFromPrefs()
        bindTopBar()
        bindImeAndQuickKeys()
        bindSettingsPanel()
        bindTouchPadAndWheel()
        bindBottomMouseButtons()

        // 自动重连上次保存的 PC 配置
        prefs.lastConfig?.let { client.connect(it) }
    }

    override fun onResume() {
        super.onResume()
        binding.auroraBg.startAnimation()
        binding.touchPad.resumeVisuals()
        sensorController.start()
        prefs.lastConfig?.let { client.reconnectIfNeeded(it) }
        updateConnectingPulse(!client.isConnected && client.isConnecting)
        refreshPadState()
    }

    override fun onPause() {
        super.onPause()
        updateConnectingPulse(false)
        releaseHeldButtons()
        sensorController.stop()
        binding.wheelStrip.pauseVisuals()
        binding.touchPad.pauseVisuals()
        binding.auroraBg.stopAnimation()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus) {
            binding.wheelStrip.pauseVisuals()
            releaseHeldButtons()
        }
    }

    override fun onDestroy() {
        updateConnectingPulse(false)
        cancelPendingViewAnimators()
        releaseHeldButtons()
        sensorController.stop()
        client.release()
        super.onDestroy()
    }

    private fun cancelPendingViewAnimators() {
        listOf(
            binding.connDot,
            binding.layoutSettings,
            binding.tvPadTitle,
            binding.tvPadSub,
            binding.tvSensVal,
            binding.tvStatus,
        ).forEach { it.animate().cancel() }
    }

    /**
     * 核心：拦截物理音量加/减键并彻底屏蔽系统音量条 HUD。
     */
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val code = event.keyCode
        if (prefs.volumeKeysEnabled &&
            (code == KeyEvent.KEYCODE_VOLUME_UP || code == KeyEvent.KEYCODE_VOLUME_DOWN)
        ) {
            when (event.action) {
                KeyEvent.ACTION_DOWN -> {
                    // 忽略长按重复事件，仅在首次按下时发送 mouse_down
                    if (event.repeatCount == 0 && !activeVolumeButtons.containsKey(code)) {
                        val mappedButton = resolveVolumeButton(code)
                        activeVolumeButtons[code] = mappedButton
                        if (mappedButton == "right") {
                            TactileFeedbackHelper.rightClickCrisp(this)
                        } else {
                            TactileFeedbackHelper.clickCrisp(this)
                        }
                        if (client.isConnected) {
                            client.sendMouseButton(mappedButton, "down")
                        }
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                    }
                }

                KeyEvent.ACTION_UP -> {
                    val mappedButton = activeVolumeButtons.remove(code)
                    if (mappedButton != null) {
                        TactileFeedbackHelper.releaseSoft(this)
                        if (client.isConnected) {
                            client.sendMouseButton(mappedButton, "up")
                        }
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                    }
                }
            }
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    private fun resolveVolumeButton(keyCode: Int): String {
        val isVolUp = keyCode == KeyEvent.KEYCODE_VOLUME_UP
        return if (prefs.swapVolumeKeys) {
            if (isVolUp) "right" else "left"
        } else {
            if (isVolUp) "left" else "right"
        }
    }

    private fun syncClutchToSensor() {
        val active = client.isConnected && (touchClutchActive || touchLeftHeld || activeVolumeButtons.isNotEmpty())
        sensorController.setClutchActive(active)
        refreshPadState()
    }

    private fun releaseHeldButtons() {
        activeRepeatCancels.forEach { it() }
        if (activeVolumeButtons.isNotEmpty()) {
            val pending = activeVolumeButtons.values.toList()
            activeVolumeButtons.clear()
            if (client.isConnected) {
                for (btn in pending) {
                    client.sendMouseButton(btn, "up")
                }
            }
        }
        if (touchLeftHeld) {
            touchLeftHeld = false
            if (client.isConnected) {
                client.sendMouseButton("left", "up")
            }
        }
        if (touchRightHeld) {
            touchRightHeld = false
            if (client.isConnected) {
                client.sendMouseButton("right", "up")
            }
        }
        touchClutchActive = false
        binding.touchPad.setTouchPoint(binding.touchPad.width * 0.5f, binding.touchPad.height * 0.5f, false)
        syncClutchToSensor()
        refreshBottomButtonsVisual()
    }

    private fun initUiFromPrefs() {
        binding.seekSens.progress = (prefs.sensitivity - 400).coerceIn(0, 1600)
        binding.tvSensVal.text = prefs.sensitivity.toString()
        binding.swVolKeys.isChecked = prefs.volumeKeysEnabled
        binding.swSwapVol.isChecked = prefs.swapVolumeKeys
        binding.swFreeMode.isChecked = prefs.freeMode
        binding.swDimScreen.isChecked = prefs.dimScreen
        binding.swInvertX.isChecked = prefs.invertX
        binding.swInvertY.isChecked = prefs.invertY

        sensorController.setFreeMode(prefs.freeMode)
        binding.etIme.realtimeMode = prefs.realtimeIme
        refreshImeModeButtonVisual()
        applyScreenBrightness(prefs.dimScreen)
        refreshVolumeHint()
        styleSwitchPalette()
        refreshPadState()
    }

    private fun styleSwitchPalette() {
        val states = arrayOf(
            intArrayOf(android.R.attr.state_checked),
            intArrayOf(-android.R.attr.state_checked),
        )
        val thumbColors = ColorStateList(
            states,
            intArrayOf(
                ContextCompat.getColor(this, R.color.switch_thumb_on),
                ContextCompat.getColor(this, R.color.switch_thumb_off),
            ),
        )
        val trackColors = ColorStateList(
            states,
            intArrayOf(
                ContextCompat.getColor(this, R.color.switch_track_on),
                ContextCompat.getColor(this, R.color.switch_track_off),
            ),
        )
        listOf(
            binding.swVolKeys,
            binding.swSwapVol,
            binding.swFreeMode,
            binding.swDimScreen,
            binding.swInvertX,
            binding.swInvertY,
        ).forEach { sw ->
            sw.thumbTintList = thumbColors
            sw.trackTintList = trackColors
        }
    }

    private fun launchQrScanner() {
        val opts = ScanOptions().apply {
            setDesiredBarcodeFormats(ScanOptions.QR_CODE)
            setPrompt("请对准 ConvenientBox 配对二维码")
            setBeepEnabled(false)
            setOrientationLocked(true)
        }
        scanLauncher.launch(opts)
    }

    private fun ensureConnectedOrPrompt(): Boolean {
        if (client.isConnected) return true
        showSnackbar("尚未连接电脑，请先扫码配对", "去扫码") {
            launchQrScanner()
        }
        return false
    }

    private fun showSnackbar(
        message: String,
        actionText: String? = null,
        onAction: (() -> Unit)? = null,
    ) {
        val bar = Snackbar.make(binding.rootStage, message, Snackbar.LENGTH_LONG)
        bar.anchorView = binding.tvVolumeHint
        bar.setBackgroundTint(0xFF161E2E.toInt())
        bar.setTextColor(ContextCompat.getColor(this, R.color.text_primary))
        bar.setActionTextColor(ContextCompat.getColor(this, R.color.accent_silver))
        if (!actionText.isNullOrEmpty() && onAction != null) {
            bar.setAction(actionText) { onAction() }
        }
        bar.show()
    }

    private fun updateConnectingPulse(connecting: Boolean) {
        connDotPulseAnimator?.cancel()
        connDotPulseAnimator = null
        if (!connecting || !TactileFeedbackHelper.isAnimatorEnabled(this)) {
            binding.connDot.alpha = 1f
            return
        }
        connDotPulseAnimator = ObjectAnimator.ofFloat(binding.connDot, View.ALPHA, 1f, 0.35f).apply {
            duration = 650L
            repeatMode = ValueAnimator.REVERSE
            repeatCount = ValueAnimator.INFINITE
            start()
        }
    }

    private fun bindTopBar() {
        TactileFeedbackHelper.attachKeyPhysics(
            binding.statusPill,
            scaleDown = 0.975f,
            hapticOnDown = true,
        )
        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnScan,
            normalBgRes = R.drawable.bg_key_scan,
            pressedBgRes = R.drawable.bg_key_scan_pressed,
            scaleDown = 0.95f,
        )
        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnManual,
            normalBgRes = R.drawable.bg_key_surface,
            pressedBgRes = R.drawable.bg_key_surface_pressed,
            scaleDown = 0.95f,
        )
        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnSettings,
            scaleDown = 0.95f,
        )

        binding.statusPill.setOnClickListener {
            if (!client.isConnected) {
                val saved = prefs.lastConfig
                if (saved != null) {
                    client.connect(saved)
                } else {
                    showSnackbar("尚未保存配对信息，请扫码或手动连接", "去扫码") {
                        launchQrScanner()
                    }
                }
            } else {
                val cfg = prefs.lastConfig
                MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
                    .setTitle("当前连接状态")
                    .setMessage(
                        if (cfg != null) "已连接至 ${cfg.ip}\nWS 端口: ${cfg.httpPort} · UDP 端口: ${cfg.udpPort}"
                        else "已连接"
                    )
                    .setPositiveButton("保持连接", null)
                    .setNegativeButton("断开连接") { _, _ -> client.disconnect() }
                    .show()
            }
        }
        binding.btnScan.setOnClickListener { launchQrScanner() }
        binding.btnManual.setOnClickListener { showManualConnectDialog() }
        binding.btnSettings.setOnClickListener {
            val currentlyVisible = binding.layoutSettings.visibility == View.VISIBLE
            toggleSettingsDrawer(!currentlyVisible)
        }
    }

    private fun toggleSettingsDrawer(show: Boolean) {
        val drawer = binding.layoutSettings
        drawer.animate().cancel()
        settingsBackCallback.isEnabled = show

        val animateMotion = TactileFeedbackHelper.isAnimatorEnabled(this)
        if (show) {
            binding.btnSettings.setBackgroundResource(R.drawable.bg_key_active)
            binding.btnSettings.setTextColor(ContextCompat.getColor(this, R.color.accent_silver))
            drawer.visibility = View.VISIBLE
            if (animateMotion) {
                val density = resources.displayMetrics.density
                drawer.alpha = 0f
                drawer.translationY = -8f * density
                drawer.animate()
                    .alpha(1f)
                    .translationY(0f)
                    .setDuration(180L)
                    .setInterpolator(DecelerateInterpolator(2.0f))
                    .start()
            } else {
                drawer.alpha = 1f
                drawer.translationY = 0f
            }
        } else {
            binding.btnSettings.setBackgroundResource(R.drawable.bg_key_surface)
            binding.btnSettings.setTextColor(ContextCompat.getColor(this, R.color.text_primary))
            if (animateMotion) {
                drawer.animate()
                    .alpha(0f)
                    .translationY(-6f * resources.displayMetrics.density)
                    .setDuration(130L)
                    .withEndAction {
                        drawer.visibility = View.GONE
                        drawer.alpha = 1f
                        drawer.translationY = 0f
                    }
                    .start()
            } else {
                drawer.visibility = View.GONE
                drawer.alpha = 1f
                drawer.translationY = 0f
            }
        }
    }

    private fun bindImeAndQuickKeys() {
        val flushEditText = {
            val txt = binding.etIme.text?.toString().orEmpty()
            if (txt.isEmpty()) {
                if (!client.isConnected) ensureConnectedOrPrompt()
            } else if (ensureConnectedOrPrompt()) {
                client.sendText(txt)
                binding.etIme.setText("")
            }
        }

        binding.etIme.onCommitToPc = { text ->
            if (ensureConnectedOrPrompt()) {
                client.sendText(text)
            }
        }
        binding.etIme.onBackspaceWhenEmpty = {
            if (client.isConnected) {
                client.sendKeyCombo("backspace")
            }
        }
        binding.etIme.onEnterAction = {
            val cur = binding.etIme.text?.toString().orEmpty()
            if (cur.isNotEmpty()) {
                flushEditText()
            } else if (ensureConnectedOrPrompt()) {
                client.sendKeyCombo("enter")
            }
        }
        binding.etIme.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_SEND) {
                flushEditText()
                true
            } else {
                false
            }
        }

        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnImeMode,
            scaleDown = 0.95f,
            onResetBackground = { refreshImeModeButtonVisual() },
        )
        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnSendText,
            pressedBgRes = R.drawable.bg_key_surface_pressed,
            scaleDown = 0.95f,
            onResetBackground = { refreshSendButtonState(!binding.etIme.text.isNullOrEmpty()) },
        )

        refreshSendButtonState(!binding.etIme.text.isNullOrEmpty())
        binding.etIme.doAfterTextChanged { editable ->
            refreshSendButtonState(!editable.isNullOrEmpty())
        }
        binding.etIme.setOnFocusChangeListener { _, hasFocus ->
            if (hasFocus) TactileFeedbackHelper.releaseSoft(this)
        }

        binding.btnImeMode.setOnClickListener {
            val next = !prefs.realtimeIme
            prefs.realtimeIme = next
            binding.etIme.realtimeMode = next
            refreshImeModeButtonVisual()
        }
        binding.btnSendText.setOnClickListener { flushEditText() }

        val repeatableCombos = setOf("backspace", "vol_down", "vol_up")
        for (i in 0 until binding.quickKeysBar.childCount) {
            val child = binding.quickKeysBar.getChildAt(i)
            if (child is Button) {
                val combo = child.tag as? String ?: continue
                if (combo in repeatableCombos) {
                    val cancelFn = TactileFeedbackHelper.attachRepeatableKeyPhysics(
                        child,
                        normalBgRes = R.drawable.bg_key_surface,
                        pressedBgRes = R.drawable.bg_key_surface_pressed,
                        scaleDown = 0.94f,
                        onSingleTap = {
                            if (ensureConnectedOrPrompt()) {
                                client.sendKeyCombo(combo)
                            }
                        },
                        onRepeat = {
                            if (client.isConnected) {
                                client.sendKeyCombo(combo)
                            }
                        },
                    )
                    activeRepeatCancels.add(cancelFn)
                } else {
                    TactileFeedbackHelper.attachKeyPhysics(
                        child,
                        normalBgRes = R.drawable.bg_key_surface,
                        pressedBgRes = R.drawable.bg_key_surface_pressed,
                        scaleDown = 0.94f,
                    )
                    child.setOnClickListener {
                        if (ensureConnectedOrPrompt()) {
                            client.sendKeyCombo(combo)
                        }
                    }
                }
            }
        }
    }

    private fun refreshSendButtonState(hasDraft: Boolean) {
        if (hasDraft) {
            binding.btnSendText.setBackgroundResource(R.drawable.bg_key_active)
            binding.btnSendText.setTextColor(ContextCompat.getColor(this, R.color.accent_silver))
            binding.btnSendText.alpha = 1.0f
        } else {
            binding.btnSendText.setBackgroundResource(R.drawable.bg_key_surface)
            binding.btnSendText.setTextColor(ContextCompat.getColor(this, R.color.text_muted))
            binding.btnSendText.alpha = 0.72f
        }
    }

    private fun refreshImeModeButtonVisual() {
        if (prefs.realtimeIme) {
            binding.btnImeMode.setText(R.string.ime_mode_realtime)
            binding.btnImeMode.setBackgroundResource(R.drawable.bg_key_active)
            binding.btnImeMode.setTextColor(ContextCompat.getColor(this, R.color.accent_silver))
            binding.btnImeMode.contentDescription = "输入模式：实时直输，点击切换为整句发送"
            binding.etIme.setHint(R.string.ime_hint_realtime)
        } else {
            binding.btnImeMode.setText(R.string.ime_mode_batch)
            binding.btnImeMode.setBackgroundResource(R.drawable.bg_key_surface)
            binding.btnImeMode.setTextColor(ContextCompat.getColor(this, R.color.text_primary))
            binding.btnImeMode.contentDescription = "输入模式：整句发送，点击切换为实时直输"
            binding.etIme.setHint(R.string.ime_hint_batch)
        }
    }

    private fun bindSettingsPanel() {
        var lastQuantizedSens = prefs.sensitivity
        binding.seekSens.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                if (!fromUser) {
                    binding.tvSensVal.text = (400 + progress).toString()
                    return
                }
                val quantized = ((400 + progress + 25) / 50 * 50).coerceIn(400, 2000)
                if (quantized != lastQuantizedSens) {
                    lastQuantizedSens = quantized
                    binding.tvSensVal.text = quantized.toString()
                    TactileFeedbackHelper.wheelTick(this@MainActivity)
                    prefs.sensitivity = quantized
                    client.sendConfigUpdate(sensitivity = quantized)
                }
            }

            override fun onStartTrackingTouch(seekBar: SeekBar?) {
                if (TactileFeedbackHelper.isAnimatorEnabled(this@MainActivity)) {
                    binding.tvSensVal.animate().scaleX(1.10f).scaleY(1.10f).setDuration(100L).start()
                }
            }

            override fun onStopTrackingTouch(seekBar: SeekBar?) {
                seekBar?.progress = (lastQuantizedSens - 400).coerceIn(0, 1600)
                if (TactileFeedbackHelper.isAnimatorEnabled(this@MainActivity)) {
                    binding.tvSensVal.animate().scaleX(1f).scaleY(1f).setDuration(120L).start()
                }
            }
        })

        binding.swVolKeys.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.volumeKeysEnabled = isChecked
            if (!isChecked) releaseHeldButtons()
            refreshVolumeHint()
        }
        binding.swSwapVol.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.swapVolumeKeys = isChecked
            refreshVolumeHint()
        }
        binding.swFreeMode.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.freeMode = isChecked
            sensorController.setFreeMode(isChecked)
            client.sendConfigUpdate(freeMode = isChecked)
            refreshPadState()
        }
        binding.swDimScreen.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.dimScreen = isChecked
            applyScreenBrightness(isChecked)
        }
        binding.swInvertX.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.invertX = isChecked
            client.sendConfigUpdate(invertX = isChecked)
        }
        binding.swInvertY.setOnCheckedChangeListener { _, isChecked ->
            TactileFeedbackHelper.keyTap(this)
            prefs.invertY = isChecked
            client.sendConfigUpdate(invertY = isChecked)
        }
    }

    private fun mapTouchPadPointToRootNorm(localX: Float, localY: Float): Pair<Float, Float> {
        val padW = binding.touchPad.width.coerceAtLeast(1).toFloat()
        val padH = binding.touchPad.height.coerceAtLeast(1).toFloat()
        val locPad = IntArray(2)
        val locBg = IntArray(2)
        binding.touchPad.getLocationInWindow(locPad)
        binding.auroraBg.getLocationInWindow(locBg)
        val rootW = binding.auroraBg.width.coerceAtLeast(1).toFloat()
        val rootH = binding.auroraBg.height.coerceAtLeast(1).toFloat()
        val nx = (locPad[0] - locBg[0] + localX.coerceIn(0f, padW)) / rootW
        val ny = (locPad[1] - locBg[1] + localY.coerceIn(0f, padH)) / rootH
        return nx to ny
    }

    private fun updateAuroraFocusFromPad(localX: Float, localY: Float, active: Boolean) {
        val (nx, ny) = mapTouchPadPointToRootNorm(localX, localY)
        binding.auroraBg.setInteractiveState(nx, ny, active)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindTouchPadAndWheel() {
        var activePointerId = MotionEvent.INVALID_POINTER_ID
        var lastX = 0f
        var lastY = 0f
        var movedDist = 0f
        var downTimeMs = 0L
        var lastTapTimeMs = 0L

        binding.touchPad.setOnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    if (binding.etIme.hasFocus()) {
                        binding.etIme.clearFocus()
                        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
                        imm?.hideSoftInputFromWindow(binding.etIme.windowToken, 0)
                    }
                    activePointerId = ev.getPointerId(0)
                    lastX = ev.x
                    lastY = ev.y
                    movedDist = 0f
                    downTimeMs = SystemClock.uptimeMillis()

                    if (!client.isConnected) {
                        return@setOnTouchListener true
                    }

                    touchClutchActive = true
                    TactileFeedbackHelper.clutchEngage(this)
                    binding.touchPad.setTouchPoint(ev.x, ev.y, true)
                    updateAuroraFocusFromPad(ev.x, ev.y, true)
                    syncClutchToSensor()
                }

                MotionEvent.ACTION_MOVE -> {
                    if (!client.isConnected) return@setOnTouchListener true
                    val idx = ev.findPointerIndex(activePointerId)
                    if (idx >= 0) {
                        val curX = ev.getX(idx)
                        val curY = ev.getY(idx)
                        val dx = curX - lastX
                        val dy = curY - lastY
                        lastX = curX
                        lastY = curY
                        movedDist += hypot(dx, dy)
                        binding.touchPad.setTouchPoint(curX, curY, true)
                        updateAuroraFocusFromPad(curX, curY, true)
                        // 无陀螺仪的手机自动降级为触控板相对滑移
                        if (!sensorController.hasGyroscope && (abs(dx) > 0.3f || abs(dy) > 0.3f)) {
                            client.sendTouchMove(dx, dy)
                        }
                    }
                }

                MotionEvent.ACTION_POINTER_UP -> {
                    val upIdx = ev.actionIndex
                    if (ev.getPointerId(upIdx) == activePointerId) {
                        val newIdx = if (upIdx == 0) 1 else 0
                        if (newIdx < ev.pointerCount) {
                            activePointerId = ev.getPointerId(newIdx)
                            lastX = ev.getX(newIdx)
                            lastY = ev.getY(newIdx)
                            if (client.isConnected) {
                                binding.touchPad.setTouchPoint(lastX, lastY, true)
                            }
                        }
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    activePointerId = MotionEvent.INVALID_POINTER_ID
                    val now = SystemClock.uptimeMillis()
                    if (!client.isConnected) {
                        if (ev.actionMasked == MotionEvent.ACTION_UP && now - downTimeMs < 260L && movedDist < 24f) {
                            ensureConnectedOrPrompt()
                        }
                        return@setOnTouchListener true
                    }
                    touchClutchActive = false
                    TactileFeedbackHelper.releaseSoft(this)
                    binding.touchPad.setTouchPoint(lastX, lastY, false)
                    syncClutchToSensor()
                    if (now - downTimeMs < 220L && movedDist < 22f) {
                        if (now - lastTapTimeMs < 300L) {
                            triggerRecenterFeedback(lastX, lastY)
                            client.sendRecenter()
                            lastTapTimeMs = 0L
                        } else {
                            lastTapTimeMs = now
                            if (!sensorController.hasGyroscope) {
                                client.sendMouseButton("left", "click")
                            }
                        }
                    }
                }
            }
            true
        }

        var wheelLastY = 0f
        var wheelAccum = 0f
        binding.wheelStrip.setOnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    wheelLastY = ev.y
                    wheelAccum = 0f
                    binding.wheelStrip.setEngaged(true, ev.y)
                    TactileFeedbackHelper.keyTap(this)
                }

                MotionEvent.ACTION_MOVE -> {
                    val dy = ev.y - wheelLastY
                    wheelLastY = ev.y
                    wheelAccum += dy
                    binding.wheelStrip.setEngaged(true, ev.y)
                    binding.wheelStrip.addScrollOffset(dy)
                    if (abs(wheelAccum) >= 24f) {
                        val delta = (-wheelAccum * 2.5f).roundToInt()
                        wheelAccum = 0f
                        if (client.isConnected) {
                            TactileFeedbackHelper.wheelTick(this)
                            client.sendWheel(delta)
                        }
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    binding.wheelStrip.setEngaged(false)
                    if (ev.actionMasked == MotionEvent.ACTION_UP && !client.isConnected) {
                        ensureConnectedOrPrompt()
                    }
                }
            }
            true
        }
    }

    private fun triggerRecenterFeedback(localX: Float? = null, localY: Float? = null) {
        TactileFeedbackHelper.confirmRecenter(this)
        val px = localX ?: (binding.touchPad.width * 0.5f)
        val py = localY ?: (binding.touchPad.height * 0.5f)
        binding.touchPad.triggerRecenterRipple(px, py)
        val (nx, ny) = mapTouchPadPointToRootNorm(px, py)
        binding.auroraBg.triggerPulse(nx, ny)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindBottomMouseButtons() {
        binding.btnLeft.setOnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    if (!touchLeftHeld) {
                        touchLeftHeld = true
                        TactileFeedbackHelper.clickCrisp(this)
                        if (client.isConnected) {
                            client.sendMouseButton("left", "down")
                        }
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (touchLeftHeld) {
                        touchLeftHeld = false
                        TactileFeedbackHelper.releaseSoft(this)
                        if (client.isConnected) {
                            client.sendMouseButton("left", "up")
                        }
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                        if (ev.actionMasked == MotionEvent.ACTION_UP && !client.isConnected) {
                            ensureConnectedOrPrompt()
                        }
                    }
                }
            }
            true
        }

        binding.btnRight.setOnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    if (!touchRightHeld) {
                        touchRightHeld = true
                        TactileFeedbackHelper.rightClickCrisp(this)
                        if (client.isConnected) {
                            client.sendMouseButton("right", "down")
                        }
                        refreshBottomButtonsVisual()
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    if (touchRightHeld) {
                        touchRightHeld = false
                        TactileFeedbackHelper.releaseSoft(this)
                        if (client.isConnected) {
                            client.sendMouseButton("right", "up")
                        }
                        refreshBottomButtonsVisual()
                        if (ev.actionMasked == MotionEvent.ACTION_UP && !client.isConnected) {
                            ensureConnectedOrPrompt()
                        }
                    }
                }
            }
            true
        }

        TactileFeedbackHelper.attachKeyPhysics(
            binding.btnRecenter,
            normalBgRes = R.drawable.bg_mouse_recenter,
            pressedBgRes = R.drawable.bg_mouse_recenter_pressed,
            scaleDown = 0.945f,
            hapticOnDown = false,
        )
        binding.btnRecenter.setOnClickListener {
            if (ensureConnectedOrPrompt()) {
                triggerRecenterFeedback()
                client.sendRecenter()
            }
        }
    }

    private fun refreshPadState() {
        val paddleAlpha = if (client.isConnected) 1.0f else 0.72f
        binding.btnLeft.alpha = paddleAlpha
        binding.btnRecenter.alpha = paddleAlpha
        binding.btnRight.alpha = paddleAlpha

        if (!client.isConnected) {
            binding.touchPad.setActive(false)
            binding.auroraBg.setInteractiveState(0.50f, 0.56f, false)
            binding.tvPadTitle.setText(R.string.pad_title_disconnected)
            binding.tvPadSub.setText(R.string.pad_sub_disconnected)
            applyPadCopyAlpha(1.0f)
            return
        }

        val active = touchClutchActive || prefs.freeMode || activeVolumeButtons.isNotEmpty() || touchLeftHeld
        binding.touchPad.setActive(sensorController.hasGyroscope && active)
        if (!touchClutchActive) {
            binding.auroraBg.setInteractiveState(0.50f, 0.56f, sensorController.hasGyroscope && active)
        }

        if (!sensorController.hasGyroscope) {
            binding.tvPadTitle.setText(R.string.pad_title_touch)
            binding.tvPadSub.setText(R.string.pad_sub_touch)
            applyPadCopyAlpha(1.0f)
            return
        }

        when {
            prefs.freeMode -> {
                binding.tvPadTitle.setText(R.string.pad_title_free)
                binding.tvPadSub.setText(R.string.pad_sub_free)
                applyPadCopyAlpha(if (touchClutchActive) 0.58f else 0.85f)
            }

            active -> {
                binding.tvPadTitle.setText(R.string.pad_title_live)
                binding.tvPadSub.setText(R.string.pad_sub_live)
                applyPadCopyAlpha(0.58f)
            }

            else -> {
                binding.tvPadTitle.setText(R.string.pad_title_clutch)
                binding.tvPadSub.setText(R.string.pad_sub_clutch)
                applyPadCopyAlpha(1.0f)
            }
        }
    }

    private fun applyPadCopyAlpha(targetAlpha: Float) {
        if (TactileFeedbackHelper.isAnimatorEnabled(this)) {
            binding.tvPadTitle.animate().alpha(targetAlpha).setDuration(140L).start()
            binding.tvPadSub.animate().alpha(targetAlpha).setDuration(140L).start()
        } else {
            binding.tvPadTitle.alpha = targetAlpha
            binding.tvPadSub.alpha = targetAlpha
        }
    }

    private fun refreshVolumeHint() {
        val leftLabel = getString(R.string.btn_left_label)
        val rightLabel = getString(R.string.btn_right_label)
        val tagPlus = getString(R.string.vol_tag_plus)
        val tagMinus = getString(R.string.vol_tag_minus)

        when {
            !prefs.volumeKeysEnabled -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_disabled)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.text_secondary))
                binding.btnLeft.text = TactileFeedbackHelper.buildPaddleLabel(this, leftLabel, null)
                binding.btnRight.text = TactileFeedbackHelper.buildPaddleLabel(this, rightLabel, null)
                binding.btnLeft.contentDescription = "鼠标左键，按住可拖拽"
                binding.btnRight.contentDescription = "鼠标右键"
            }

            prefs.swapVolumeKeys -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_swapped)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.status_ok))
                binding.btnLeft.text = TactileFeedbackHelper.buildPaddleLabel(this, leftLabel, tagMinus)
                binding.btnRight.text = TactileFeedbackHelper.buildPaddleLabel(this, rightLabel, tagPlus)
                binding.btnLeft.contentDescription = "鼠标左键，已映射为音量减键，按住可拖拽"
                binding.btnRight.contentDescription = "鼠标右键，已映射为音量加键"
            }

            else -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_normal)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.status_ok))
                binding.btnLeft.text = TactileFeedbackHelper.buildPaddleLabel(this, leftLabel, tagPlus)
                binding.btnRight.text = TactileFeedbackHelper.buildPaddleLabel(this, rightLabel, tagMinus)
                binding.btnLeft.contentDescription = "鼠标左键，已映射为音量加键，按住可拖拽"
                binding.btnRight.contentDescription = "鼠标右键，已映射为音量减键"
            }
        }
        binding.btnRecenter.contentDescription = "将电脑光标归中到屏幕中央"
    }

    private fun refreshBottomButtonsVisual() {
        val leftActive = touchLeftHeld || activeVolumeButtons.values.contains("left")
        val rightActive = touchRightHeld || activeVolumeButtons.values.contains("right")

        if (leftActive != leftVisualPressed) {
            leftVisualPressed = leftActive
            binding.btnLeft.setBackgroundResource(
                if (leftActive) R.drawable.bg_mouse_paddle_pressed else R.drawable.bg_mouse_paddle
            )
            TactileFeedbackHelper.animatePressState(
                binding.btnLeft,
                pressed = leftActive,
                scaleDown = 0.965f,
                translateDp = 1.6f,
            )
        }
        if (rightActive != rightVisualPressed) {
            rightVisualPressed = rightActive
            binding.btnRight.setBackgroundResource(
                if (rightActive) R.drawable.bg_mouse_paddle_pressed else R.drawable.bg_mouse_paddle
            )
            TactileFeedbackHelper.animatePressState(
                binding.btnRight,
                pressed = rightActive,
                scaleDown = 0.965f,
                translateDp = 1.6f,
            )
        }
    }

    private fun applyScreenBrightness(dim: Boolean) {
        val attrs = window.attributes
        attrs.screenBrightness =
            if (dim) 0.02f else WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        window.attributes = attrs
        binding.auroraBg.setDimmed(dim)
        binding.touchPad.setDimmed(dim)
    }

    private fun showManualConnectDialog() {
        val view = layoutInflater.inflate(R.layout.dialog_manual_connect, null)
        val etIp = view.findViewById<EditText>(R.id.et_ip)
        val etHttpPort = view.findViewById<EditText>(R.id.et_http_port)
        val etUdpPort = view.findViewById<EditText>(R.id.et_udp_port)
        val etToken = view.findViewById<EditText>(R.id.et_token)

        prefs.lastConfig?.let {
            etIp.setText(it.ip)
            etHttpPort.setText(it.httpPort.toString())
            etUdpPort.setText(it.udpPort.toString())
            etToken.setText(it.token)
        }

        val dialog = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
            .setTitle("手动连接 PC 服务端")
            .setView(view)
            .setPositiveButton("连接", null)
            .setNegativeButton("取消", null)
            .create()

        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                etIp.error = null
                etHttpPort.error = null
                etUdpPort.error = null
                etToken.error = null

                val ip = etIp.text.toString().trim()
                val hp = etHttpPort.text.toString().trim().toIntOrNull()
                val up = etUdpPort.text.toString().trim().toIntOrNull()
                val tok = etToken.text.toString().trim()

                when {
                    ip.isEmpty() || ip.any { it.isWhitespace() } -> {
                        etIp.error = "请输入有效的 PC 局域网 IP"
                        etIp.requestFocus()
                    }

                    hp == null || hp !in 1..65535 -> {
                        etHttpPort.error = "端口须在 1–65535 之间"
                        etHttpPort.requestFocus()
                    }

                    up == null || up !in 1..65535 -> {
                        etUdpPort.error = "端口须在 1–65535 之间"
                        etUdpPort.requestFocus()
                    }

                    tok.isEmpty() -> {
                        etToken.error = "请输入安全 Token"
                        etToken.requestFocus()
                    }

                    else -> {
                        val cfg = PairingConfig(ip = ip, httpPort = hp, udpPort = up, token = tok)
                        prefs.lastConfig = cfg
                        client.connect(cfg)
                        dialog.dismiss()
                    }
                }
            }
        }
        dialog.show()
    }

    override fun onConnectionStateChanged(connected: Boolean, message: String) {
        val colorRes = if (connected) R.color.status_ok else R.color.status_warn
        binding.connDot.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, colorRes))
        binding.statusPill.setBackgroundResource(
            if (connected) R.drawable.bg_glass_pill_connected else R.drawable.bg_glass_pill
        )
        updateConnectingPulse(!connected && (client.isConnecting || message.contains("正在连接")))
        if (connected && TactileFeedbackHelper.isAnimatorEnabled(this)) {
            binding.connDot.animate().cancel()
            binding.connDot.scaleX = 1f
            binding.connDot.scaleY = 1f
            binding.connDot.animate()
                .scaleX(1.35f)
                .scaleY(1.35f)
                .setDuration(110L)
                .withEndAction {
                    binding.connDot.animate().scaleX(1f).scaleY(1f).setDuration(130L).start()
                }
                .start()
        }
        val nextStatus = if (connected) {
            // 连接建立后立即把手机端保存的灵敏度与方向偏好同步到 PC，避免被服务端默认值覆盖
            client.sendConfigUpdate(
                sensitivity = prefs.sensitivity,
                freeMode = prefs.freeMode,
                invertX = prefs.invertX,
                invertY = prefs.invertY,
            )
            binding.auroraBg.triggerPulse(0.5f, 0.14f)
            getString(
                if (sensorController.hasGyroscope) R.string.status_connected_gyro
                else R.string.status_connected_touch
            )
        } else {
            message
        }
        if (binding.tvStatus.text?.toString() != nextStatus) {
            binding.tvStatus.text = nextStatus
            if (TactileFeedbackHelper.isAnimatorEnabled(this)) {
                binding.tvStatus.alpha = 0.45f
                binding.tvStatus.animate().alpha(1f).setDuration(120L).start()
            }
        }
        refreshPadState()
    }

    override fun onAuthError(message: String) {
        updateConnectingPulse(false)
        binding.statusPill.setBackgroundResource(R.drawable.bg_glass_pill)
        binding.connDot.backgroundTintList =
            ColorStateList.valueOf(ContextCompat.getColor(this, R.color.status_err))
        binding.tvStatus.text = message
        refreshPadState()
        showSnackbar(message, "重新扫码") {
            launchQrScanner()
        }
    }

    override fun onServerConfigReceived(sensitivity: Int?, freeMode: Boolean?) {
        // 连接后由手机本地偏好主导配置，无需反向覆写手机本地参数
    }
}
