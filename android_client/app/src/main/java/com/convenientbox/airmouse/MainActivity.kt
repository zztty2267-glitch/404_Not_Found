package com.convenientbox.airmouse

import android.annotation.SuppressLint
import android.content.Context
import android.content.res.ColorStateList
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.SeekBar
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import com.convenientbox.airmouse.databinding.ActivityMainBinding
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlin.math.hypot
import kotlin.math.roundToInt

/**
 * ConvenientBox 手机空中飞鼠 Android 原生主界面。
 *
 * 核心特性：
 * 1. 前台 dispatchKeyEvent 100% 拦截物理音量加减键并屏蔽系统音量条，支持左键按住拖拽与右键菜单
 * 2. 120Hz UDP 陀螺仪 + 重力矢量推流，配合黑屏 AMOLED 触控离合面防误触
 * 3. 自定义 PcInputEditText 实时转发中文输入法与语音听写结果
 */
class MainActivity : AppCompatActivity(), AirMouseClient.Listener {

    private lateinit var binding: ActivityMainBinding
    private lateinit var prefs: PrefsStore
    private lateinit var client: AirMouseClient
    private lateinit var sensorController: ImuSensorController

    // 记录当前按下的物理音量键及其映射的 PC 鼠标按键（避免设置变更或失焦时漏释放）
    private val activeVolumeButtons = mutableMapOf<Int, String>()
    private var touchClutchActive = false
    private var touchLeftHeld = false
    private var touchRightHeld = false

    private val scanLauncher = registerForActivityResult(ScanContract()) { result ->
        val contents = result.contents ?: return@registerForActivityResult
        val parsed = PairingConfig.parseFromQr(contents)
        if (parsed == null) {
            Toast.makeText(this, "二维码格式无效，请扫描 ConvenientBox 配对码", Toast.LENGTH_LONG).show()
            return@registerForActivityResult
        }
        prefs.lastConfig = parsed
        client.connect(parsed)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        // 适配 Android 15 默认 Edge-to-Edge：为状态栏/挖孔区/底部导航栏/软键盘预留安全内边距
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
        sensorController.start()
        if (!client.isConnected) {
            prefs.lastConfig?.let { client.connect(it) }
        }
        refreshPadState()
    }

    override fun onPause() {
        super.onPause()
        releaseHeldButtons()
        sensorController.stop()
    }

    override fun onDestroy() {
        releaseHeldButtons()
        sensorController.stop()
        client.release()
        super.onDestroy()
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
                        vibrateLight()
                        client.sendMouseButton(mappedButton, "down")
                        syncClutchToSensor()
                        refreshBottomButtonsVisual()
                    }
                }

                KeyEvent.ACTION_UP -> {
                    val mappedButton = activeVolumeButtons.remove(code)
                    if (mappedButton != null) {
                        client.sendMouseButton(mappedButton, "up")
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
        val active = touchClutchActive || touchLeftHeld || activeVolumeButtons.isNotEmpty()
        sensorController.setClutchActive(active)
        refreshPadState()
    }

    private fun releaseHeldButtons() {
        if (activeVolumeButtons.isNotEmpty()) {
            val pending = activeVolumeButtons.values.toList()
            activeVolumeButtons.clear()
            for (btn in pending) {
                client.sendMouseButton(btn, "up")
            }
        }
        if (touchLeftHeld) {
            touchLeftHeld = false
            client.sendMouseButton("left", "up")
        }
        if (touchRightHeld) {
            touchRightHeld = false
            client.sendMouseButton("right", "up")
        }
        touchClutchActive = false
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
        binding.btnImeMode.text =
            getString(if (prefs.realtimeIme) R.string.ime_mode_realtime else R.string.ime_mode_batch)
        applyScreenBrightness(prefs.dimScreen)
        refreshVolumeHint()
    }

    private fun bindTopBar() {
        binding.btnScan.setOnClickListener {
            val opts = ScanOptions().apply {
                setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                setPrompt("请对准 ConvenientBox 配对二维码")
                setBeepEnabled(false)
                setOrientationLocked(true)
            }
            scanLauncher.launch(opts)
        }
        binding.btnManual.setOnClickListener { showManualConnectDialog() }
        binding.btnSettings.setOnClickListener {
            val visible = binding.layoutSettings.visibility == View.VISIBLE
            binding.layoutSettings.visibility = if (visible) View.GONE else View.VISIBLE
        }
    }

    private fun bindImeAndQuickKeys() {
        val flushEditText = {
            val txt = binding.etIme.text?.toString().orEmpty()
            if (txt.isNotEmpty()) {
                client.sendText(txt)
                binding.etIme.setText("")
            }
        }

        binding.etIme.onCommitToPc = { text -> client.sendText(text) }
        binding.etIme.onBackspaceWhenEmpty = { client.sendKeyCombo("backspace") }
        binding.etIme.onEnterAction = {
            val cur = binding.etIme.text?.toString().orEmpty()
            if (cur.isNotEmpty()) {
                flushEditText()
            } else {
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

        binding.btnImeMode.setOnClickListener {
            val next = !prefs.realtimeIme
            prefs.realtimeIme = next
            binding.etIme.realtimeMode = next
            binding.btnImeMode.text =
                getString(if (next) R.string.ime_mode_realtime else R.string.ime_mode_batch)
        }
        binding.btnSendText.setOnClickListener { flushEditText() }

        for (i in 0 until binding.quickKeysBar.childCount) {
            val child = binding.quickKeysBar.getChildAt(i)
            if (child is Button) {
                val combo = child.tag as? String ?: continue
                child.setOnClickListener { client.sendKeyCombo(combo) }
            }
        }
    }

    private fun bindSettingsPanel() {
        binding.seekSens.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                val valSens = 400 + progress
                binding.tvSensVal.text = valSens.toString()
                if (fromUser) {
                    prefs.sensitivity = valSens
                    client.sendConfigUpdate(sensitivity = valSens)
                }
            }

            override fun onStartTrackingTouch(seekBar: SeekBar?) {}
            override fun onStopTrackingTouch(seekBar: SeekBar?) {}
        })

        binding.swVolKeys.setOnCheckedChangeListener { _, isChecked ->
            prefs.volumeKeysEnabled = isChecked
            if (!isChecked) releaseHeldButtons()
            refreshVolumeHint()
        }
        binding.swSwapVol.setOnCheckedChangeListener { _, isChecked ->
            prefs.swapVolumeKeys = isChecked
            refreshVolumeHint()
        }
        binding.swFreeMode.setOnCheckedChangeListener { _, isChecked ->
            prefs.freeMode = isChecked
            sensorController.setFreeMode(isChecked)
            client.sendConfigUpdate(freeMode = isChecked)
            refreshPadState()
        }
        binding.swDimScreen.setOnCheckedChangeListener { _, isChecked ->
            prefs.dimScreen = isChecked
            applyScreenBrightness(isChecked)
        }
        binding.swInvertX.setOnCheckedChangeListener { _, isChecked ->
            prefs.invertX = isChecked
            client.sendConfigUpdate(invertX = isChecked)
        }
        binding.swInvertY.setOnCheckedChangeListener { _, isChecked ->
            prefs.invertY = isChecked
            client.sendConfigUpdate(invertY = isChecked)
        }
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
                    activePointerId = ev.getPointerId(0)
                    lastX = ev.x
                    lastY = ev.y
                    movedDist = 0f
                    downTimeMs = SystemClock.uptimeMillis()
                    touchClutchActive = true
                    syncClutchToSensor()
                }

                MotionEvent.ACTION_MOVE -> {
                    val idx = ev.findPointerIndex(activePointerId)
                    if (idx >= 0) {
                        val curX = ev.getX(idx)
                        val curY = ev.getY(idx)
                        val dx = curX - lastX
                        val dy = curY - lastY
                        lastX = curX
                        lastY = curY
                        movedDist += hypot(dx, dy)
                        // 无陀螺仪的手机自动降级为触控板相对滑移
                        if (!sensorController.hasGyroscope && (kotlin.math.abs(dx) > 0.3f || kotlin.math.abs(dy) > 0.3f)) {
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
                        }
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    activePointerId = MotionEvent.INVALID_POINTER_ID
                    touchClutchActive = false
                    syncClutchToSensor()
                    val now = SystemClock.uptimeMillis()
                    if (now - downTimeMs < 220L && movedDist < 22f) {
                        if (now - lastTapTimeMs < 300L) {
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
                    binding.wheelStrip.setBackgroundResource(R.drawable.bg_touchpad_live)
                }

                MotionEvent.ACTION_MOVE -> {
                    val dy = ev.y - wheelLastY
                    wheelLastY = ev.y
                    wheelAccum += dy
                    if (kotlin.math.abs(wheelAccum) >= 24f) {
                        val delta = (-wheelAccum * 2.5f).roundToInt()
                        wheelAccum = 0f
                        client.sendWheel(delta)
                    }
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    binding.wheelStrip.setBackgroundResource(R.drawable.bg_card)
                }
            }
            true
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun bindBottomMouseButtons() {
        binding.btnLeft.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    touchLeftHeld = true
                    v.setBackgroundResource(R.drawable.bg_mouse_btn_pressed)
                    client.sendMouseButton("left", "down")
                    syncClutchToSensor()
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    touchLeftHeld = false
                    v.setBackgroundResource(R.drawable.bg_mouse_btn)
                    client.sendMouseButton("left", "up")
                    syncClutchToSensor()
                }
            }
            true
        }

        binding.btnRight.setOnTouchListener { v, ev ->
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    touchRightHeld = true
                    v.setBackgroundResource(R.drawable.bg_mouse_btn_pressed)
                    client.sendMouseButton("right", "down")
                }

                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    touchRightHeld = false
                    v.setBackgroundResource(R.drawable.bg_mouse_btn)
                    client.sendMouseButton("right", "up")
                }
            }
            true
        }

        binding.btnRecenter.setOnClickListener {
            vibrateLight()
            client.sendRecenter()
        }
    }

    private fun refreshPadState() {
        val active = touchClutchActive || prefs.freeMode || activeVolumeButtons.isNotEmpty() || touchLeftHeld
        if (!sensorController.hasGyroscope) {
            binding.tvPadTitle.setText(R.string.pad_title_touch)
            binding.tvPadSub.setText(R.string.pad_sub_touch)
            binding.touchPad.setBackgroundResource(R.drawable.bg_touchpad)
            return
        }
        binding.touchPad.setBackgroundResource(
            if (active) R.drawable.bg_touchpad_live else R.drawable.bg_touchpad
        )
        when {
            prefs.freeMode -> {
                binding.tvPadTitle.setText(R.string.pad_title_free)
                binding.tvPadSub.setText(R.string.pad_sub_free)
            }

            active -> {
                binding.tvPadTitle.setText(R.string.pad_title_live)
                binding.tvPadSub.setText(R.string.pad_sub_live)
            }

            else -> {
                binding.tvPadTitle.setText(R.string.pad_title_clutch)
                binding.tvPadSub.setText(R.string.pad_sub_clutch)
            }
        }
    }

    private fun refreshVolumeHint() {
        when {
            !prefs.volumeKeysEnabled -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_disabled)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.text_secondary))
                binding.btnLeft.text = "左键"
                binding.btnRight.text = "右键"
            }

            prefs.swapVolumeKeys -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_swapped)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.status_ok))
                binding.btnLeft.text = "左键\n(音量-)"
                binding.btnRight.text = "右键\n(音量+)"
            }

            else -> {
                binding.tvVolumeHint.setText(R.string.volume_hint_normal)
                binding.tvVolumeHint.setTextColor(ContextCompat.getColor(this, R.color.status_ok))
                binding.btnLeft.setText(R.string.btn_left)
                binding.btnRight.setText(R.string.btn_right)
            }
        }
    }

    private fun refreshBottomButtonsVisual() {
        val leftActive = touchLeftHeld || activeVolumeButtons.values.contains("left")
        val rightActive = touchRightHeld || activeVolumeButtons.values.contains("right")
        binding.btnLeft.setBackgroundResource(
            if (leftActive) R.drawable.bg_mouse_btn_pressed else R.drawable.bg_mouse_btn
        )
        binding.btnRight.setBackgroundResource(
            if (rightActive) R.drawable.bg_mouse_btn_pressed else R.drawable.bg_mouse_btn
        )
    }

    private fun applyScreenBrightness(dim: Boolean) {
        val attrs = window.attributes
        attrs.screenBrightness =
            if (dim) 0.02f else WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        window.attributes = attrs
    }

    private fun vibrateLight() {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vm = getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager
                vm.defaultVibrator.vibrate(VibrationEffect.createOneShot(14, 70))
            } else {
                @Suppress("DEPRECATION")
                val vib = getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
                vib.vibrate(VibrationEffect.createOneShot(14, 70))
            }
        } catch (_: Exception) {
        }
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

        AlertDialog.Builder(this)
            .setTitle("手动连接 PC 服务端")
            .setView(view)
            .setPositiveButton("连接") { _, _ ->
                val ip = etIp.text.toString().trim()
                val hp = etHttpPort.text.toString().trim().toIntOrNull() ?: 8764
                val up = etUdpPort.text.toString().trim().toIntOrNull() ?: 8766
                val tok = etToken.text.toString().trim()
                if (ip.isEmpty() || tok.isEmpty()) {
                    Toast.makeText(this, "IP 与 Token 不能为空", Toast.LENGTH_SHORT).show()
                    return@setPositiveButton
                }
                val cfg = PairingConfig(ip = ip, httpPort = hp, udpPort = up, token = tok)
                prefs.lastConfig = cfg
                client.connect(cfg)
            }
            .setNegativeButton("取消", null)
            .show()
    }

    override fun onConnectionStateChanged(connected: Boolean, message: String) {
        val colorRes = if (connected) R.color.status_ok else R.color.status_warn
        binding.connDot.backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this, colorRes))
        binding.tvStatus.text = if (connected) {
            // 连接建立后立即把手机端保存的灵敏度与方向偏好同步到 PC，避免被服务端默认值覆盖
            client.sendConfigUpdate(
                sensitivity = prefs.sensitivity,
                freeMode = prefs.freeMode,
                invertX = prefs.invertX,
                invertY = prefs.invertY,
            )
            getString(
                if (sensorController.hasGyroscope) R.string.status_connected_gyro
                else R.string.status_connected_touch
            )
        } else {
            message
        }
    }

    override fun onAuthError(message: String) {
        binding.connDot.backgroundTintList =
            ColorStateList.valueOf(ContextCompat.getColor(this, R.color.status_err))
        binding.tvStatus.text = message
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
    }

    override fun onServerConfigReceived(sensitivity: Int?, freeMode: Boolean?) {
        // 连接后由手机本地偏好主导配置，无需反向覆写手机本地参数
    }
}
