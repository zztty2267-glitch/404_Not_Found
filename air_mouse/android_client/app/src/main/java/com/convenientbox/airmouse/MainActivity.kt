package com.convenientbox.airmouse

import android.Manifest
import android.animation.ObjectAnimator
import android.animation.ValueAnimator
import android.annotation.SuppressLint
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.res.ColorStateList
import android.graphics.Color
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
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
import androidx.activity.result.contract.ActivityResultContracts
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
    private val mainHandler = Handler(Looper.getMainLooper())
    private var touchClutchActive = false
    private var touchLeftHeld = false
    private var touchRightHeld = false
    private var padDragHeld = false
    private var pauseResetHeld = false
    private var imeFocused = false
    private var padInteractionPaused = false
    private var wheelStripPaused = false
    private var settingsDrawerOpen = false
    private var padLongPressCancel: (() -> Unit)? = null
    private var padTouchReset: (() -> Unit)? = null
    private var wasImeVisible = false
    private var pendingBluetoothConfig: PairingConfig? = null
    private var activeDialog: AlertDialog? = null
    private val locPadTmp = IntArray(2)
    private val locBgTmp = IntArray(2)
    private var leftVisualPressed = false
    private var rightVisualPressed = false
    private var connDotPulseAnimator: ObjectAnimator? = null

    private val settingsBackCallback = object : OnBackPressedCallback(false) {
        override fun handleOnBackPressed() {
            toggleSettingsDrawer(false)
        }
    }

    private val btPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        val pendingCfg = pendingBluetoothConfig
        pendingBluetoothConfig = null
        if (granted) {
            if (pendingCfg != null) {
                val merged = mergeWithSavedConfig(pendingCfg)
                prefs.lastConfig = merged
                client.connect(merged)
            } else {
                showBluetoothDevicePickerDialog()
            }
        } else {
            showSnackbar("未授予蓝牙权限，仍可扫码或手动使用 WSS 加密 Wi-Fi", "Wi-Fi 连") {
                showManualConnectDialog()
            }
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
        if (parsed.isBluetooth) {
            connectBluetoothWithPermission(parsed)
            return@registerForActivityResult
        }
        if (parsed.normalizedCertPin.isEmpty()) {
            showSnackbar("该二维码缺少 TLS 证书指纹，请升级或重启电脑端后重扫", "重试") {
                launchQrScanner()
            }
            return@registerForActivityResult
        }
        if (parsed.btAddress.isNotEmpty() && hasBluetoothAdapterReady()) {
            val btNameLabel = parsed.btName.ifEmpty { parsed.btAddress }
            val dlg = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
                .setTitle("选择安全连接方式")
                .setMessage("检测到电脑同时开启了蓝牙直连与加密 Wi-Fi：\n• 蓝牙直连：完全不经过校园网，不占设备额度\n• 加密 Wi-Fi：WSS + SHA-256 证书指纹钉扎")
                .setPositiveButton("蓝牙直连 ($btNameLabel)") { _, _ ->
                    val btCfg = parsed.copy(transport = PairingConfig.TRANSPORT_BLUETOOTH)
                    connectBluetoothWithPermission(btCfg)
                }
                .setNegativeButton("加密 Wi-Fi") { _, _ ->
                    val merged = mergeWithSavedConfig(parsed)
                    prefs.lastConfig = merged
                    client.connect(merged)
                }
                .create()
            showManagedDialog(dlg)
            return@registerForActivityResult
        }
        val merged = mergeWithSavedConfig(parsed)
        prefs.lastConfig = merged
        client.connect(merged)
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
        ViewCompat.setOnApplyWindowInsetsListener(binding.rootStage) { _, windowInsets ->
            val insets = windowInsets.getInsets(
                WindowInsetsCompat.Type.systemBars()
                    or WindowInsetsCompat.Type.displayCutout()
                    or WindowInsetsCompat.Type.ime()
            )
            // 部分国产 ROM 在 Edge-to-Edge 初始化首帧可能返回 top == 0，叠加系统状态栏高度资源兜底防遮挡
            val safeTopInset = if (insets.top > 0) insets.top else resolveStatusBarFallbackPx()
            binding.rootContainer.setPadding(
                basePadLeft + insets.left,
                basePadTop + safeTopInset,
                basePadRight + insets.right,
                basePadBottom + insets.bottom,
            )
            // 软键盘被返回键或输入法收起按钮隐藏时自动退出 EditText 焦点，避免 imeFocused 持续锁死陀螺仪
            val imeVisible = windowInsets.isVisible(WindowInsetsCompat.Type.ime())
            if (wasImeVisible && !imeVisible && binding.etIme.hasFocus()) {
                binding.etIme.clearFocus()
            }
            wasImeVisible = imeVisible
            windowInsets
        }
        ViewCompat.requestApplyInsets(binding.rootStage)

        // 保持前台亮屏（配合极暗省电模式实现低功耗盲操）
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        prefs = PrefsStore(this)
        client = AirMouseClient(this, this)
        sensorController = ImuSensorController(this, client).apply {
            onAutoRestStateChanged = {
                mainHandler.post {
                    if (!isFinishing && !isDestroyed) {
                        refreshPadState()
                    }
                }
            }
        }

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
        binding.wheelStrip.resumeVisuals()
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
        sensorController.onAutoRestStateChanged = null
        activeDialog?.dismiss()
        activeDialog = null
        cancelPendingViewAnimators()
        releaseHeldButtons()
        mainHandler.removeCallbacksAndMessages(null)
        sensorController.stop()
        client.release()
        super.onDestroy()
    }

    private fun resolveStatusBarFallbackPx(): Int {
        val resId = resources.getIdentifier("status_bar_height", "dimen", "android")
        val dimenPx = if (resId > 0) resources.getDimensionPixelSize(resId) else 0
        return if (dimenPx > 0) dimenPx else (28f * resources.displayMetrics.density).roundToInt()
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
                            sensorController.freezeForClick(130L)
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
        val padPaused = padInteractionPaused &&
            !padDragHeld &&
            activeVolumeButtons.isEmpty() &&
            !touchLeftHeld
        val active = client.isConnected &&
            ((touchClutchActive && !padPaused) || touchLeftHeld || padDragHeld || activeVolumeButtons.isNotEmpty())
        sensorController.setClutchActive(active)
        sensorController.setManualPaused(
            pauseResetHeld || imeFocused || settingsDrawerOpen || wheelStripPaused || padPaused
        )
        refreshPadState()
    }

    private fun releaseHeldButtons() {
        padLongPressCancel?.invoke()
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
        if (padDragHeld) {
            padDragHeld = false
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
        if (pauseResetHeld) {
            pauseResetHeld = false
            binding.btnRecenter.setBackgroundResource(R.drawable.bg_mouse_recenter)
            TactileFeedbackHelper.animatePressState(
                binding.btnRecenter,
                pressed = false,
                scaleDown = 0.945f,
                translateDp = 1.6f,
            )
        }
        padInteractionPaused = false
        wheelStripPaused = false
        touchClutchActive = false
        padTouchReset?.invoke()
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
        showSnackbar("尚未连接电脑，请点击右上角「蓝牙」或「扫码」", "连蓝牙") {
            openBluetoothPickerOrPermission()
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
                    showSnackbar("尚未保存配对信息，请选择蓝牙直连或扫码配对", "连蓝牙") {
                        openBluetoothPickerOrPermission()
                    }
                }
            } else {
                val cfg = prefs.lastConfig
                val detailMsg = when {
                    cfg?.isBluetooth == true ->
                        "连接模式：蓝牙 RFCOMM 链路加密（无需校园网）\n电脑名称：${cfg.btName.ifEmpty { "已配对主机" }}\n蓝牙 MAC：${cfg.btAddress}"
                    cfg != null ->
                        "连接模式：WSS 加密 + SHA-256 证书指纹钉扎\n目标地址：${cfg.ip}\nWSS 端口：${cfg.httpsPort} · UDP 端口：${cfg.udpPort}"
                    else -> "已加密连接"
                }
                val dlg = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
                    .setTitle("当前安全连接状态")
                    .setMessage(detailMsg)
                    .setPositiveButton("保持连接", null)
                    .setNegativeButton("断开连接") { _, _ -> client.disconnect() }
                    .create()
                showManagedDialog(dlg)
            }
        }
        binding.btnScan.setOnClickListener { launchQrScanner() }
        binding.btnManual.setOnClickListener { openBluetoothPickerOrPermission() }
        binding.btnSettings.setOnClickListener {
            toggleSettingsDrawer(!settingsDrawerOpen)
        }
    }

    private fun toggleSettingsDrawer(show: Boolean) {
        val drawer = binding.layoutSettings
        drawer.animate().cancel()
        settingsBackCallback.isEnabled = show

        val animateMotion = TactileFeedbackHelper.isAnimatorEnabled(this)
        if (show) {
            settingsDrawerOpen = true
            syncClutchToSensor()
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
            if (settingsDrawerOpen) {
                sensorController.freezeForClick(100L)
                settingsDrawerOpen = false
                syncClutchToSensor()
            }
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
        val sendTextWithFeedback = { str: String ->
            if (ensureConnectedOrPrompt()) {
                client.sendText(str)
                true
            } else {
                false
            }
        }
        val flushEditText = {
            val txt = binding.etIme.text?.toString().orEmpty()
            if (txt.isEmpty()) {
                if (!client.isConnected) ensureConnectedOrPrompt()
            } else if (sendTextWithFeedback(txt)) {
                binding.etIme.setText("")
            }
        }

        binding.etIme.onCommitToPc = { text ->
            sendTextWithFeedback(text)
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
            if (actionId == EditorInfo.IME_ACTION_SEND || actionId == EditorInfo.IME_ACTION_DONE) {
                binding.etIme.onEnterAction?.invoke()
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
            imeFocused = hasFocus
            if (hasFocus) TactileFeedbackHelper.releaseSoft(this)
            syncClutchToSensor()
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
            padInteractionPaused = false
            client.sendConfigUpdate(freeMode = isChecked)
            syncClutchToSensor()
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
        binding.touchPad.getLocationInWindow(locPadTmp)
        binding.auroraBg.getLocationInWindow(locBgTmp)
        val rootW = binding.auroraBg.width.coerceAtLeast(1).toFloat()
        val rootH = binding.auroraBg.height.coerceAtLeast(1).toFloat()
        val nx = (locPadTmp[0] - locBgTmp[0] + localX.coerceIn(0f, padW)) / rootW
        val ny = (locPadTmp[1] - locBgTmp[1] + localY.coerceIn(0f, padH)) / rootH
        return nx to ny
    }

    private fun updateAuroraFocusFromPad(localX: Float, localY: Float, active: Boolean) {
        val (nx, ny) = mapTouchPadPointToRootNorm(localX, localY)
        binding.auroraBg.setInteractiveState(nx, ny, active)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindTouchPadAndWheel() {
        val density = resources.displayMetrics.density
        val tapSlopPx = 14f * density
        val doubleTapDragSlopPx = 42f * density
        val wheelStepPx = 9f * density
        val wheelSpeedRefPx = 18f * density
        val longPressTimeoutMs = 280L
        val doubleTapDragWindowMs = 280L

        var activePointerId = MotionEvent.INVALID_POINTER_ID
        var lastX = 0f
        var lastY = 0f
        var movedDist = 0f
        var downTimeMs = 0L
        var lastTapUpTimeMs = 0L
        var lastTapUpX = 0f
        var lastTapUpY = 0f
        var padScrolling = false
        var padScrollAccum = 0f
        var longPressTriggered = false
        var pendingLongPressRunnable: Runnable? = null

        fun cancelPendingLongPress() {
            pendingLongPressRunnable?.let { mainHandler.removeCallbacks(it) }
            pendingLongPressRunnable = null
        }
        padLongPressCancel = { cancelPendingLongPress() }
        padTouchReset = {
            cancelPendingLongPress()
            activePointerId = MotionEvent.INVALID_POINTER_ID
            padScrolling = false
            padScrollAccum = 0f
            longPressTriggered = false
            movedDist = 0f
        }

        binding.touchPad.setOnTouchListener { _, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    if (binding.etIme.hasFocus()) {
                        binding.etIme.clearFocus()
                        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
                        imm?.hideSoftInputFromWindow(binding.etIme.windowToken, 0)
                    }
                    cancelPendingLongPress()
                    activePointerId = ev.getPointerId(0)
                    lastX = ev.x
                    lastY = ev.y
                    movedDist = 0f
                    downTimeMs = SystemClock.uptimeMillis()
                    padScrolling = false
                    padScrollAccum = 0f
                    longPressTriggered = false

                    if (!client.isConnected) {
                        return@setOnTouchListener true
                    }

                    touchClutchActive = true
                    binding.touchPad.setTouchPoint(ev.x, ev.y, true)
                    updateAuroraFocusFromPad(ev.x, ev.y, true)

                    val tapPointerAllowed = prefs.freeMode || !sensorController.hasGyroscope
                    val withinDoubleTapSpace = hypot(ev.x - lastTapUpX, ev.y - lastTapUpY) <= doubleTapDragSlopPx
                    if (tapPointerAllowed &&
                        downTimeMs - lastTapUpTimeMs <= doubleTapDragWindowMs &&
                        withinDoubleTapSpace
                    ) {
                        // 同区双击第二下按住不放进入左键拖拽，先保留 90ms 落指防抖以免常规双击拖偏图标
                        lastTapUpTimeMs = 0L
                        padInteractionPaused = false
                        padDragHeld = true
                        sensorController.freezeForClick(90L)
                        TactileFeedbackHelper.clickCrisp(this)
                        client.sendMouseButton("left", "down")
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                    } else {
                        if (prefs.freeMode && sensorController.hasGyroscope) {
                            // 常开飞鼠下，手指在主触控区轻点/等右键/划动滚轮期间全程暂停陀螺仪，防止手指滑动引起的机身微晃带偏指针
                            padInteractionPaused = true
                        } else {
                            // 离合按住模式或无陀螺仪手机：按下瞬时 130ms 防抖冻结避免落指震动带跑指针
                            padInteractionPaused = false
                            sensorController.freezeForClick(130L)
                            if (!prefs.freeMode && sensorController.hasGyroscope) {
                                TactileFeedbackHelper.clutchEngage(this)
                            }
                        }
                        if (tapPointerAllowed) {
                            val runnable = Runnable {
                                if (client.isConnected &&
                                    activePointerId != MotionEvent.INVALID_POINTER_ID &&
                                    !padScrolling &&
                                    !padDragHeld &&
                                    movedDist < tapSlopPx
                                ) {
                                    longPressTriggered = true
                                    sensorController.freezeForClick(130L)
                                    TactileFeedbackHelper.rightClickCrisp(this)
                                    client.sendMouseButton("right", "click")
                                }
                            }
                            pendingLongPressRunnable = runnable
                            mainHandler.postDelayed(runnable, longPressTimeoutMs)
                        }
                        syncClutchToSensor()
                    }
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

                        if (movedDist >= tapSlopPx) {
                            cancelPendingLongPress()
                        }

                        if (!sensorController.hasGyroscope) {
                            // 无陀螺仪手机自动降级为触控板相对滑移，按屏幕密度归一化速度
                            val normDx = dx / density * 1.4f
                            val normDy = dy / density * 1.4f
                            if (abs(normDx) > 0.3f || abs(normDy) > 0.3f) {
                                client.sendTouchMove(normDx, normDy)
                            }
                        } else if (prefs.freeMode && !padDragHeld && !longPressTriggered) {
                            // 常开飞鼠下，大拇指在主触控区滑动直接变为精密滚轮（全程保持陀螺仪暂停防漂移）
                            if (movedDist >= tapSlopPx) {
                                padScrolling = true
                            }
                            if (padScrolling) {
                                padScrollAccum += dy
                                if (abs(padScrollAccum) >= wheelStepPx) {
                                    val rawDelta = (-padScrollAccum * 1.4f).roundToInt()
                                    val delta = if (rawDelta == 0) (if (padScrollAccum > 0f) -1 else 1) else rawDelta
                                    val speedNorm = (abs(dy) / wheelSpeedRefPx).coerceIn(0f, 1f)
                                    padScrollAccum = 0f
                                    TactileFeedbackHelper.wheelDetent(this, speedNorm)
                                    client.sendWheel(delta)
                                }
                            }
                        } else if (padDragHeld && movedDist >= tapSlopPx) {
                            // 确认开始拖拽移动手腕后立即解除双击保护微冻
                            sensorController.clearClickFreeze()
                        } else if (!prefs.freeMode && !padDragHeld && movedDist >= tapSlopPx) {
                            // 离合按住模式开始移动手腕前立即解除点击微冻
                            sensorController.clearClickFreeze()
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
                    cancelPendingLongPress()
                    activePointerId = MotionEvent.INVALID_POINTER_ID
                    val now = SystemClock.uptimeMillis()
                    if (!client.isConnected) {
                        padDragHeld = false
                        padScrolling = false
                        longPressTriggered = false
                        padInteractionPaused = false
                        touchClutchActive = false
                        binding.touchPad.setTouchPoint(lastX, lastY, false)
                        refreshBottomButtonsVisual()
                        syncClutchToSensor()
                        if (ev.actionMasked == MotionEvent.ACTION_UP &&
                            now - downTimeMs < 260L &&
                            movedDist < tapSlopPx
                        ) {
                            ensureConnectedOrPrompt()
                        }
                        return@setOnTouchListener true
                    }

                    val wasDragHeld = padDragHeld
                    val wasScrolling = padScrolling
                    val wasLongPress = longPressTriggered
                    val wasPadPaused = padInteractionPaused
                    padDragHeld = false
                    padScrolling = false
                    longPressTriggered = false
                    touchClutchActive = false
                    binding.touchPad.setTouchPoint(lastX, lastY, false)

                    if (wasDragHeld) {
                        padInteractionPaused = false
                        sensorController.freezeForClick(110L)
                        TactileFeedbackHelper.releaseSoft(this)
                        client.sendMouseButton("left", "up")
                        refreshBottomButtonsVisual()
                        syncClutchToSensor()
                        return@setOnTouchListener true
                    }

                    val tapPointerAllowed = prefs.freeMode || !sensorController.hasGyroscope
                    val isTapLeftClick = tapPointerAllowed &&
                        ev.actionMasked == MotionEvent.ACTION_UP &&
                        !wasScrolling &&
                        !wasLongPress &&
                        now - downTimeMs < longPressTimeoutMs &&
                        movedDist < tapSlopPx

                    // 先挂载抬指防抖时间窗，再解除主区暂停，避免解除瞬间与防抖之间漏帧漂移
                    if (isTapLeftClick) {
                        sensorController.freezeForClick(130L)
                    } else if (wasPadPaused || wasScrolling || wasLongPress) {
                        sensorController.freezeForClick(120L)
                    }
                    padInteractionPaused = false

                    if (!prefs.freeMode && sensorController.hasGyroscope) {
                        TactileFeedbackHelper.releaseSoft(this)
                    }
                    syncClutchToSensor()

                    if (isTapLeftClick) {
                        TactileFeedbackHelper.clickCrisp(this)
                        client.sendMouseButton("left", "click")
                        lastTapUpTimeMs = now
                        lastTapUpX = lastX
                        lastTapUpY = lastY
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
                    wheelStripPaused = true
                    syncClutchToSensor()
                    binding.wheelStrip.setEngaged(true, ev.y)
                    TactileFeedbackHelper.wheelDetent(this, 0.25f)
                }

                MotionEvent.ACTION_MOVE -> {
                    val dy = ev.y - wheelLastY
                    wheelLastY = ev.y
                    wheelAccum += dy
                    binding.wheelStrip.setEngaged(true, ev.y)
                    binding.wheelStrip.addScrollOffset(dy)
                    if (abs(wheelAccum) >= wheelStepPx) {
                        val rawDelta = (-wheelAccum * 1.4f).roundToInt()
                        val delta = if (rawDelta == 0) (if (wheelAccum > 0f) -1 else 1) else rawDelta
                        val speedNorm = (abs(dy) / wheelSpeedRefPx).coerceIn(0f, 1f)
                        wheelAccum = 0f
                        if (client.isConnected) {
                            TactileFeedbackHelper.wheelDetent(this, speedNorm)
                            client.sendWheel(delta)
                        }
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    binding.wheelStrip.setEngaged(false)
                    if (wheelStripPaused) {
                        sensorController.freezeForClick(120L)
                        wheelStripPaused = false
                        syncClutchToSensor()
                    }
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
                            sensorController.freezeForClick(130L)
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
                            sensorController.freezeForClick(130L)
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

        var recenterDownMs = 0L
        binding.btnRecenter.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    recenterDownMs = SystemClock.uptimeMillis()
                    pauseResetHeld = true
                    TactileFeedbackHelper.pauseClutchTap(this)
                    v.setBackgroundResource(R.drawable.bg_mouse_recenter_pressed)
                    TactileFeedbackHelper.animatePressState(
                        v,
                        pressed = true,
                        scaleDown = 0.945f,
                        translateDp = 1.6f,
                    )
                    syncClutchToSensor()
                }

                MotionEvent.ACTION_UP -> {
                    if (!pauseResetHeld) return@setOnTouchListener true
                    val heldDurationMs = SystemClock.uptimeMillis() - recenterDownMs
                    sensorController.freezeForClick(120L)
                    pauseResetHeld = false
                    v.setBackgroundResource(R.drawable.bg_mouse_recenter)
                    TactileFeedbackHelper.animatePressState(
                        v,
                        pressed = false,
                        scaleDown = 0.945f,
                        translateDp = 1.6f,
                    )
                    syncClutchToSensor()
                    if (heldDurationMs < 200L) {
                        if (ensureConnectedOrPrompt()) {
                            triggerRecenterFeedback()
                            client.sendRecenter()
                        }
                    } else {
                        TactileFeedbackHelper.releaseSoft(this)
                    }
                }

                MotionEvent.ACTION_CANCEL -> {
                    pauseResetHeld = false
                    v.setBackgroundResource(R.drawable.bg_mouse_recenter)
                    TactileFeedbackHelper.animatePressState(
                        v,
                        pressed = false,
                        scaleDown = 0.945f,
                        translateDp = 1.6f,
                    )
                    syncClutchToSensor()
                }
            }
            true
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

        val manualPaused = pauseResetHeld || imeFocused || settingsDrawerOpen
        val restingFrozen = sensorController.isAutoRestFrozen
        val active = (touchClutchActive || prefs.freeMode || activeVolumeButtons.isNotEmpty() || touchLeftHeld || padDragHeld) &&
            !manualPaused &&
            !restingFrozen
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
            padDragHeld -> {
                binding.tvPadTitle.setText(R.string.pad_title_dragging)
                binding.tvPadSub.setText(R.string.pad_sub_dragging)
                applyPadCopyAlpha(0.76f)
            }

            manualPaused -> {
                binding.tvPadTitle.setText(R.string.pad_title_paused)
                binding.tvPadSub.setText(R.string.pad_sub_paused)
                applyPadCopyAlpha(0.92f)
            }

            restingFrozen -> {
                binding.tvPadTitle.setText(R.string.pad_title_resting)
                binding.tvPadSub.setText(R.string.pad_sub_resting)
                applyPadCopyAlpha(0.78f)
            }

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
        binding.btnRecenter.text = TactileFeedbackHelper.buildPaddleLabel(
            this,
            getString(R.string.btn_recenter),
            getString(R.string.btn_recenter_sub),
        )
        binding.btnRecenter.contentDescription = getString(R.string.a11y_recenter_pause)
    }

    private fun refreshBottomButtonsVisual() {
        val leftActive = touchLeftHeld || padDragHeld || activeVolumeButtons.values.contains("left")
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
        binding.wheelStrip.alpha = if (dim) 0.12f else 1.0f
    }

    private fun mergeWithSavedConfig(next: PairingConfig): PairingConfig {
        val saved = prefs.lastConfig ?: return next
        return if (next.isBluetooth) {
            next.copy(
                ip = next.ip.ifEmpty { saved.ip },
                httpPort = if (next.httpPort != 8764) next.httpPort else saved.httpPort,
                httpsPort = if (next.httpsPort != 8765) next.httpsPort else saved.httpsPort,
                udpPort = if (next.udpPort != 8766) next.udpPort else saved.udpPort,
                token = next.token.ifEmpty { saved.token },
                certSha256 = next.certSha256.ifEmpty { saved.certSha256 },
            )
        } else {
            next.copy(
                btAddress = next.btAddress.ifEmpty { saved.btAddress },
                btName = next.btName.ifEmpty { saved.btName },
            )
        }
    }

    private fun showManagedDialog(dialog: AlertDialog) {
        activeDialog?.dismiss()
        activeDialog = dialog
        dialog.setOnDismissListener {
            if (activeDialog === dialog) activeDialog = null
        }
        dialog.show()
    }

    private fun launchBluetoothSettingsSafely() {
        try {
            startActivity(Intent(Settings.ACTION_BLUETOOTH_SETTINGS))
        } catch (_: ActivityNotFoundException) {
            showSnackbar("当前设备无法打开系统蓝牙设置界面")
        }
    }

    private fun connectBluetoothWithPermission(cfg: PairingConfig) {
        if (!hasBluetoothConnectPermission()) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                pendingBluetoothConfig = cfg
                btPermissionLauncher.launch(Manifest.permission.BLUETOOTH_CONNECT)
                return
            }
        }
        val merged = mergeWithSavedConfig(cfg)
        prefs.lastConfig = merged
        client.connect(merged)
    }

    private fun hasBluetoothConnectPermission(): Boolean =
        BluetoothAirMouseTransport.isPermissionGranted(this)

    private fun hasBluetoothAdapterReady(): Boolean {
        val adapter = (getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter
        return adapter != null && adapter.isEnabled
    }

    private fun openBluetoothPickerOrPermission() {
        if (!hasBluetoothConnectPermission()) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                pendingBluetoothConfig = null
                btPermissionLauncher.launch(Manifest.permission.BLUETOOTH_CONNECT)
            }
            return
        }
        showBluetoothDevicePickerDialog()
    }

    @SuppressLint("MissingPermission")
    private fun showBluetoothDevicePickerDialog() {
        val adapter = (getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter
        if (adapter == null) {
            showSnackbar("当前设备无蓝牙硬件，可改用加密 Wi-Fi 连接", "Wi-Fi 手动连") {
                showManualConnectDialog()
            }
            return
        }
        if (!adapter.isEnabled) {
            val dlg = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
                .setTitle("请先开启手机蓝牙")
                .setMessage("开启蓝牙并在系统蓝牙中与电脑配对一次后，即可脱离校园网直连使用。")
                .setPositiveButton("打开蓝牙设置") { _, _ -> launchBluetoothSettingsSafely() }
                .setNeutralButton("Wi-Fi 加密连") { _, _ -> showManualConnectDialog() }
                .setNegativeButton("取消", null)
                .create()
            showManagedDialog(dlg)
            return
        }

        val bonded = adapter.bondedDevices?.toList().orEmpty()
        val sortedDevices = bonded.sortedWith(
            compareBy<BluetoothDevice>(
                {
                    if (it.bluetoothClass?.majorDeviceClass == BluetoothClass.Device.Major.COMPUTER) 0
                    else 1
                },
                { (it.name ?: it.address ?: "").lowercase() },
            )
        )

        if (sortedDevices.isEmpty()) {
            val dlg = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
                .setTitle("暂无已配对蓝牙设备")
                .setMessage("请先打开系统蓝牙设置完成一次手机与电脑的系统配对（配对后点此直接一键连接）。")
                .setPositiveButton("系统蓝牙配对") { _, _ -> launchBluetoothSettingsSafely() }
                .setNeutralButton("Wi-Fi 加密连") { _, _ -> showManualConnectDialog() }
                .setNegativeButton("关闭", null)
                .create()
            showManagedDialog(dlg)
            return
        }

        val labels = sortedDevices.map { dev ->
            val name = dev.name?.takeIf { it.isNotBlank() } ?: "未命名设备"
            val tag = if (dev.bluetoothClass?.majorDeviceClass == BluetoothClass.Device.Major.COMPUTER) {
                "[电脑] "
            } else ""
            "$tag$name\n${dev.address}"
        }.toTypedArray()

        val dlg = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
            .setTitle("选择已配对电脑（蓝牙直连）")
            .setItems(labels) { _, which ->
                val dev = sortedDevices[which]
                val devName = dev.name?.takeIf { it.isNotBlank() } ?: dev.address
                val btCfg = mergeWithSavedConfig(
                    PairingConfig(
                        btAddress = dev.address,
                        btName = devName,
                        transport = PairingConfig.TRANSPORT_BLUETOOTH,
                    )
                )
                TactileFeedbackHelper.confirmRecenter(this)
                prefs.lastConfig = btCfg
                client.connect(btCfg)
            }
            .setNeutralButton("Wi-Fi 加密连") { _, _ -> showManualConnectDialog() }
            .setNegativeButton("蓝牙设置") { _, _ -> launchBluetoothSettingsSafely() }
            .setPositiveButton("关闭", null)
            .create()
        showManagedDialog(dlg)
    }

    private fun showManualConnectDialog() {
        val view = layoutInflater.inflate(R.layout.dialog_manual_connect, null)
        val etIp = view.findViewById<EditText>(R.id.et_ip)
        val etWssPort = view.findViewById<EditText>(R.id.et_http_port)
        val etUdpPort = view.findViewById<EditText>(R.id.et_udp_port)
        val etToken = view.findViewById<EditText>(R.id.et_token)
        val etCertPin = view.findViewById<EditText>(R.id.et_cert_pin)

        prefs.lastConfig?.let {
            etIp.setText(it.ip)
            etWssPort.setText(it.httpsPort.toString())
            etUdpPort.setText(it.udpPort.toString())
            etToken.setText(it.token)
            etCertPin.setText(it.certSha256)
        }

        val dialog = MaterialAlertDialogBuilder(this, R.style.ThemeOverlay_ConvenientBox_Dialog)
            .setTitle("加密 Wi-Fi 手动连接")
            .setView(view)
            .setPositiveButton("加密连接", null)
            .setNegativeButton("取消", null)
            .create()

        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                etIp.error = null
                etWssPort.error = null
                etUdpPort.error = null
                etToken.error = null
                etCertPin.error = null

                val ip = etIp.text.toString().trim()
                val sp = etWssPort.text.toString().trim().toIntOrNull()
                val up = etUdpPort.text.toString().trim().toIntOrNull()
                val tok = etToken.text.toString().trim()
                val pin = PairingConfig.normalizeSha256Hex(etCertPin.text.toString())

                when {
                    !PairingConfig.isValidHost(ip) -> {
                        etIp.error = "请输入纯 IPv4/主机名（勿带协议头或端口）"
                        etIp.requestFocus()
                    }

                    sp == null || sp !in 1..65535 -> {
                        etWssPort.error = "WSS 端口须在 1–65535 之间"
                        etWssPort.requestFocus()
                    }

                    up == null || up !in 1..65535 -> {
                        etUdpPort.error = "UDP 端口须在 1–65535 之间"
                        etUdpPort.requestFocus()
                    }

                    !PairingConfig.isValidToken(tok) -> {
                        etToken.error = "请输入有效的安全 Token（仅含可见英文符号）"
                        etToken.requestFocus()
                    }

                    pin.isEmpty() -> {
                        etCertPin.error = "请输入有效的 64 位 SHA-256 证书指纹 (fp)"
                        etCertPin.requestFocus()
                    }

                    else -> {
                        val cfg = mergeWithSavedConfig(
                            PairingConfig(
                                ip = ip,
                                httpPort = 8764,
                                udpPort = up,
                                token = tok,
                                httpsPort = sp,
                                certSha256 = pin,
                                transport = PairingConfig.TRANSPORT_WIFI,
                            )
                        )
                        prefs.lastConfig = cfg
                        client.connect(cfg)
                        dialog.dismiss()
                    }
                }
            }
        }
        showManagedDialog(dialog)
    }

    override fun onConnectionStateChanged(connected: Boolean, message: String) {
        if (isFinishing || isDestroyed) return
        val colorRes = if (connected) R.color.status_ok else R.color.status_warn
        binding.connDot.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, colorRes))
        binding.statusPill.setBackgroundResource(
            if (connected) R.drawable.bg_glass_pill_connected else R.drawable.bg_glass_pill
        )
        updateConnectingPulse(!connected && client.isConnecting)
        if (!connected && !client.isConnecting) {
            releaseHeldButtons()
        }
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
            if (prefs.lastConfig?.isBluetooth == true) {
                if (sensorController.hasGyroscope) "蓝牙直连 · 120Hz 飞鼠"
                else "蓝牙直连 · 触控模式"
            } else {
                getString(
                    if (sensorController.hasGyroscope) R.string.status_connected_gyro
                    else R.string.status_connected_touch
                )
            }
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
        if (isFinishing || isDestroyed) return
        updateConnectingPulse(false)
        releaseHeldButtons()
        binding.statusPill.setBackgroundResource(R.drawable.bg_glass_pill)
        binding.connDot.backgroundTintList =
            ColorStateList.valueOf(ContextCompat.getColor(this, R.color.status_err))
        binding.tvStatus.text = message
        refreshPadState()
        if (message.contains("权限") || message.contains("配对")) {
            showSnackbar(message, "去配对/授权") {
                if (!hasBluetoothConnectPermission()) {
                    openBluetoothPickerOrPermission()
                } else {
                    launchBluetoothSettingsSafely()
                }
            }
        } else {
            showSnackbar(message, "重新扫码") {
                launchQrScanner()
            }
        }
    }

    override fun onServerConfigReceived(sensitivity: Int?, freeMode: Boolean?) {
        // 连接后由手机本地偏好主导配置，无需反向覆写手机本地参数
    }
}
