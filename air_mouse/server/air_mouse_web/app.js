(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const STORAGE_KEY_TOKEN = "cbox_airmouse_token";
  const STORAGE_KEY_PREFS = "cbox_airmouse_prefs";
  const repeatCancelFns = [];
  const pointerResetFns = [];

  const state = {
    token: "",
    ws: null,
    connected: false,
    wssRequired: false,
    lastPongTs: 0,
    reconnectTimer: null,
    reconnectAttempts: 0,
    gyroEnabled: false,
    freeMode: false,
    clutchPressed: false,
    leftPressed: false,
    rightPressed: false,
    wasEmitting: false,
    realtimeIme: true,
    isComposing: false,
    httpsUrl: "",
    lastMotionTs: 0,
    lastImuEmitTs: 0,
    accumGx: 0,
    accumGy: 0,
    accumGz: 0,
    accumCount: 0,
    lastGrav: [0, 0, -9.8],
    prefs: {
      sensitivity: 950,
      touch_sensitivity: 1.4,
      invert_x: false,
      invert_y: false,
      free_mode: false,
      realtimeIme: true,
    },
  };

  function loadLocalPrefs() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY_PREFS);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          Object.assign(state.prefs, parsed);
        }
      }
    } catch (_) {}
    state.freeMode = Boolean(state.prefs.free_mode);
    state.realtimeIme = state.prefs.realtimeIme !== false;
  }

  function saveLocalPrefs() {
    try {
      localStorage.setItem(STORAGE_KEY_PREFS, JSON.stringify(state.prefs));
    } catch (_) {}
  }

  function resolveToken() {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("token");
    if (fromQuery) {
      try {
        localStorage.setItem(STORAGE_KEY_TOKEN, fromQuery);
        sessionStorage.setItem(STORAGE_KEY_TOKEN, fromQuery);
      } catch (_) {}
      try {
        window.history.replaceState(null, "", window.location.pathname + window.location.hash);
      } catch (_) {}
      return fromQuery;
    }
    try {
      return localStorage.getItem(STORAGE_KEY_TOKEN) || sessionStorage.getItem(STORAGE_KEY_TOKEN) || "";
    } catch (_) {
      return "";
    }
  }

  function setStatus(kind, text) {
    const dot = $("conn-dot");
    dot.classList.remove("ok", "warn");
    if (kind === "ok") dot.classList.add("ok");
    if (kind === "warn") dot.classList.add("warn");
    $("conn-label").textContent = text;
  }

  function sendWs(payload) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return false;
    state.ws.send(JSON.stringify(payload));
    return true;
  }

  function syncPrefsToServer() {
    sendWs({
      type: "config",
      data: {
        sensitivity: Number(state.prefs.sensitivity) || 950,
        touch_sensitivity: Number(state.prefs.touch_sensitivity) || 1.4,
        invert_x: Boolean(state.prefs.invert_x),
        invert_y: Boolean(state.prefs.invert_y),
        free_mode: Boolean(state.freeMode),
      },
    });
  }

  function releaseHeldControls() {
    repeatCancelFns.forEach((fn) => fn());
    pointerResetFns.forEach((fn) => fn());
    let changed = false;
    if (state.leftPressed) {
      state.leftPressed = false;
      $("btn-left").classList.remove("is-pressed");
      sendWs({ type: "mouse_button", button: "left", action: "up" });
      changed = true;
    }
    if (state.rightPressed) {
      state.rightPressed = false;
      $("btn-right").classList.remove("is-pressed");
      sendWs({ type: "mouse_button", button: "right", action: "up" });
      changed = true;
    }
    if (state.clutchPressed) {
      state.clutchPressed = false;
      changed = true;
    }
    if (state.wasEmitting) {
      state.wasEmitting = false;
      sendWs({
        type: "imu",
        gx: 0,
        gy: 0,
        gz: 0,
        grav_x: state.lastGrav[0],
        grav_y: state.lastGrav[1],
        grav_z: state.lastGrav[2],
        dt: 0.016,
        clutch: false,
        ios: /iPad|iPhone|iPod/.test(navigator.userAgent),
      });
    }
    if (changed) refreshPadVisual();
  }

  async function fetchServerMeta() {
    try {
      const resp = await fetch("/health");
      if (!resp.ok) return;
      const data = await resp.json();
      if (data && data.wss_required && window.location.protocol !== "https:") {
        state.wssRequired = true;
      }
      if (data && data.https_port && data.tls_enabled) {
        const host = window.location.hostname;
        const tok = encodeURIComponent(state.token);
        const hp = data.http_port || window.location.port || 8764;
        const up = data.udp_port || 8766;
        state.httpsUrl = `https://${host}:${data.https_port}/?token=${tok}&hp=${hp}&up=${up}`;
        $("btn-go-https").href = state.httpsUrl;
      }
    } catch (_) {
      // 忽略探测异常
    }
  }

  function connectWs() {
    if (!state.token) {
      setStatus("err", "请重新扫码配对");
      return;
    }
    if (!window.isSecureContext && state.wssRequired) {
      setStatus("warn", "请切至 HTTPS 加密控制页");
      return;
    }
    if (state.ws && (state.ws.readyState === WebSocket.OPEN || state.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws?token=${encodeURIComponent(state.token)}`;
    setStatus("warn", "正在连接...");
    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      state.connected = true;
      state.lastPongTs = performance.now();
      state.reconnectAttempts = 0;
      syncPrefsToServer();
      setStatus("ok", state.gyroEnabled ? "已连接 · 飞鼠" : "已连接 · 触控");
    };

    ws.onmessage = (ev) => {
      state.lastPongTs = performance.now();
      try {
        const parsed = JSON.parse(ev.data);
        if (parsed && parsed.type === "pong") {
          state.lastPongTs = performance.now();
        }
      } catch (_) {}
    };

    ws.onclose = (ev) => {
      state.connected = false;
      if (state.ws === ws) state.ws = null;
      if (ev.code === 4003 || ev.code === 1008) {
        setStatus("err", "Token 失效，请重扫码");
        return;
      }
      setStatus("warn", "已断开，重连中...");
      const delay = Math.min(5000, 600 * Math.pow(1.5, state.reconnectAttempts));
      state.reconnectAttempts += 1;
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(connectWs, delay);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  function refreshPadVisual() {
    const pad = $("touch-pad");
    const active = state.gyroEnabled && (state.clutchPressed || state.freeMode || state.leftPressed || state.rightPressed);
    pad.classList.toggle("is-live", active);
    if (!state.gyroEnabled) {
      $("pad-hint-main").textContent = "触控板滑动区（点击顶部开启陀螺仪）";
      $("pad-hint-sub").textContent = "单指滑动移动光标 · 轻点左键 · 双击屏幕归中";
    } else if (state.freeMode) {
      $("pad-hint-main").textContent = "常开激光笔模式运行中";
      $("pad-hint-sub").textContent = "晃动手机即可指哪打哪 · 双击此处归中";
    } else if (active) {
      $("pad-hint-main").textContent = "飞鼠激活中...";
      $("pad-hint-sub").textContent = "松开手指即冻结指针";
    } else {
      $("pad-hint-main").textContent = "按住此处激活激光笔飞鼠";
      $("pad-hint-sub").textContent = "松手即暂停（防放桌乱飘） · 双击指针归中";
    }
    if (state.connected) {
      setStatus("ok", state.gyroEnabled ? "已连接 · 飞鼠" : "已连接 · 触控");
    }
  }

  function handleDeviceMotion(ev) {
    if (!state.gyroEnabled) return;
    const rr = ev.rotationRate;
    if (!rr) return;

    const grav = ev.accelerationIncludingGravity;
    if (grav && grav.x !== null && grav.y !== null && grav.z !== null) {
      state.lastGrav = [grav.x, grav.y, grav.z];
    }

    const active = state.clutchPressed || state.freeMode || state.leftPressed || state.rightPressed;
    const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent);
    if (!active) {
      if (state.wasEmitting) {
        state.wasEmitting = false;
        state.accumGx = 0;
        state.accumGy = 0;
        state.accumGz = 0;
        state.accumCount = 0;
        sendWs({
          type: "imu",
          gx: 0,
          gy: 0,
          gz: 0,
          grav_x: state.lastGrav[0],
          grav_y: state.lastGrav[1],
          grav_z: state.lastGrav[2],
          dt: 0.016,
          clutch: false,
          ios: isIos,
        });
      }
      state.lastMotionTs = 0;
      return;
    }

    const deg2rad = Math.PI / 180.0;
    const gx = (rr.beta || 0) * deg2rad;
    const gy = (rr.gamma || 0) * deg2rad;
    const gz = (rr.alpha || 0) * deg2rad;

    state.accumGx += gx;
    state.accumGy += gy;
    state.accumGz += gz;
    state.accumCount += 1;

    const now = performance.now();
    // 约 60Hz 节流发送平均角速度，平滑网络抖动
    if (now - state.lastImuEmitTs < 15) return;
    const dt = state.lastMotionTs > 0 ? (now - state.lastMotionTs) / 1000.0 : 0.016;
    state.lastMotionTs = now;
    state.lastImuEmitTs = now;

    const cnt = Math.max(1, state.accumCount);
    const avgGx = state.accumGx / cnt;
    const avgGy = state.accumGy / cnt;
    const avgGz = state.accumGz / cnt;
    state.accumGx = 0;
    state.accumGy = 0;
    state.accumGz = 0;
    state.accumCount = 0;

    state.wasEmitting = true;
    sendWs({
      type: "imu",
      gx: avgGx,
      gy: avgGy,
      gz: avgGz,
      grav_x: state.lastGrav[0],
      grav_y: state.lastGrav[1],
      grav_z: state.lastGrav[2],
      dt: Math.min(0.1, Math.max(0.004, dt)),
      clutch: true,
      ios: isIos,
    });
  }

  async function toggleGyro() {
    if (state.gyroEnabled) {
      state.gyroEnabled = false;
      state.accumGx = 0;
      state.accumGy = 0;
      state.accumGz = 0;
      state.accumCount = 0;
      if (state.wasEmitting) {
        state.wasEmitting = false;
        sendWs({
          type: "imu",
          gx: 0,
          gy: 0,
          gz: 0,
          grav_x: state.lastGrav[0],
          grav_y: state.lastGrav[1],
          grav_z: state.lastGrav[2],
          dt: 0.016,
          clutch: false,
          ios: /iPad|iPhone|iPod/.test(navigator.userAgent),
        });
      }
      window.removeEventListener("devicemotion", handleDeviceMotion);
      $("btn-gyro").textContent = "开启陀螺仪";
      $("btn-gyro").classList.add("primary");
      refreshPadVisual();
      return;
    }

    if (!window.isSecureContext) {
      $("setup-banner").hidden = false;
      alert("当前为非 HTTPS 环境，手机浏览器禁止读取陀螺仪。请按上方引导安装信任本地证书后切至 HTTPS！");
      return;
    }

    try {
      if (
        typeof DeviceMotionEvent !== "undefined" &&
        typeof DeviceMotionEvent.requestPermission === "function"
      ) {
        const perm = await DeviceMotionEvent.requestPermission();
        if (perm !== "granted") {
          alert("未授予运动与方向传感器权限，请在 Safari 设置中允许后重试。");
          return;
        }
      }
    } catch (err) {
      alert(`请求陀螺仪权限失败: ${err}`);
      return;
    }

    state.gyroEnabled = true;
    state.lastMotionTs = performance.now();
    state.lastImuEmitTs = performance.now();
    window.addEventListener("devicemotion", handleDeviceMotion);
    $("btn-gyro").textContent = "关闭陀螺仪";
    $("btn-gyro").classList.remove("primary");
    refreshPadVisual();
  }

  function setupTouchPad() {
    const pad = $("touch-pad");
    let activePointerId = null;
    let lastX = 0;
    let lastY = 0;
    let startTime = 0;
    let movedDist = 0;
    let lastTapTime = 0;
    let pendingClickTimer = null;

    pointerResetFns.push(() => {
      activePointerId = null;
      if (pendingClickTimer !== null) {
        clearTimeout(pendingClickTimer);
        pendingClickTimer = null;
      }
    });

    pad.addEventListener("pointerdown", (ev) => {
      if (activePointerId !== null) return;
      activePointerId = ev.pointerId;
      pad.setPointerCapture(ev.pointerId);
      lastX = ev.clientX;
      lastY = ev.clientY;
      startTime = performance.now();
      movedDist = 0;
      state.clutchPressed = true;
      refreshPadVisual();
    });

    pad.addEventListener("pointermove", (ev) => {
      if (ev.pointerId !== activePointerId) return;
      const dx = ev.clientX - lastX;
      const dy = ev.clientY - lastY;
      lastX = ev.clientX;
      lastY = ev.clientY;
      movedDist += Math.hypot(dx, dy);

      // 未开陀螺仪时，直接充当高精度相对触控板
      if (!state.gyroEnabled && (Math.abs(dx) > 0.2 || Math.abs(dy) > 0.2)) {
        sendWs({ type: "touch_move", dx, dy });
      }
    });

    const endTouch = (ev) => {
      if (ev.pointerId !== activePointerId) return;
      activePointerId = null;
      state.clutchPressed = false;
      const duration = performance.now() - startTime;
      const now = performance.now();
      if (duration < 220 && movedDist < 10) {
        if (now - lastTapTime < 280) {
          if (pendingClickTimer !== null) {
            clearTimeout(pendingClickTimer);
            pendingClickTimer = null;
          }
          sendWs({ type: "recenter" });
          lastTapTime = 0;
        } else {
          lastTapTime = now;
          if (!state.gyroEnabled) {
            pendingClickTimer = setTimeout(() => {
              pendingClickTimer = null;
              sendWs({ type: "mouse_button", button: "left", action: "click" });
            }, 260);
          }
        }
      }
      refreshPadVisual();
    };

    pad.addEventListener("pointerup", endTouch);
    pad.addEventListener("pointercancel", endTouch);
  }

  function setupWheelStrip() {
    const strip = $("wheel-strip");
    let pointerId = null;
    let lastY = 0;
    let accum = 0;
    let visualShift = 0;

    pointerResetFns.push(() => {
      pointerId = null;
      strip.classList.remove("is-live");
      strip.style.setProperty("--wheel-shift", "0px");
    });

    strip.addEventListener("pointerdown", (ev) => {
      pointerId = ev.pointerId;
      strip.setPointerCapture(ev.pointerId);
      lastY = ev.clientY;
      accum = 0;
      strip.classList.add("is-live");
    });

    strip.addEventListener("pointermove", (ev) => {
      if (ev.pointerId !== pointerId) return;
      const dy = ev.clientY - lastY;
      lastY = ev.clientY;
      accum += dy;
      visualShift = ((visualShift + dy * 0.5) % 10 + 10) % 10 - 5;
      strip.style.setProperty("--wheel-shift", `${visualShift.toFixed(1)}px`);
      if (Math.abs(accum) >= 12) {
        const wheelDelta = Math.round(-accum * 5);
        accum = 0;
        sendWs({ type: "wheel", dy: wheelDelta, dx: 0 });
      }
    });

    const release = (ev) => {
      if (ev.pointerId !== pointerId) return;
      pointerId = null;
      strip.classList.remove("is-live");
      strip.style.setProperty("--wheel-shift", "0px");
    };
    strip.addEventListener("pointerup", release);
    strip.addEventListener("pointercancel", release);
  }

  function bindMouseButton(el, buttonName) {
    let pointerId = null;

    pointerResetFns.push(() => {
      pointerId = null;
      el.classList.remove("is-pressed");
    });

    el.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      if (pointerId !== null) return;
      pointerId = ev.pointerId;
      el.setPointerCapture(ev.pointerId);
      el.classList.add("is-pressed");
      if (buttonName === "left") {
        state.leftPressed = true;
        refreshPadVisual();
      } else if (buttonName === "right") {
        state.rightPressed = true;
      }
      sendWs({ type: "mouse_button", button: buttonName, action: "down" });
    });

    const release = (ev) => {
      if (ev.pointerId !== pointerId) return;
      pointerId = null;
      el.classList.remove("is-pressed");
      if (buttonName === "left") {
        state.leftPressed = false;
        refreshPadVisual();
      } else if (buttonName === "right") {
        state.rightPressed = false;
      }
      sendWs({ type: "mouse_button", button: buttonName, action: "up" });
    };

    el.addEventListener("pointerup", release);
    el.addEventListener("pointercancel", release);
  }

  function setupImeBar() {
    const input = $("ime-input");
    const sendModeBtn = $("btn-send-mode");
    const sendTextBtn = $("btn-send-text");

    const syncSendDraftVisual = () => {
      sendTextBtn.classList.toggle("has-draft", input.value.length > 0);
    };

    const flushInputText = () => {
      const val = input.value;
      if (!val) return;
      if (sendWs({ type: "text", text: val })) {
        input.value = "";
        syncSendDraftVisual();
      }
    };

    sendModeBtn.textContent = state.realtimeIme ? "实时" : "整句";
    sendModeBtn.classList.toggle("is-active", !state.realtimeIme);
    syncSendDraftVisual();

    sendModeBtn.addEventListener("click", () => {
      state.realtimeIme = !state.realtimeIme;
      state.prefs.realtimeIme = state.realtimeIme;
      saveLocalPrefs();
      sendModeBtn.textContent = state.realtimeIme ? "实时" : "整句";
      sendModeBtn.classList.toggle("is-active", !state.realtimeIme);
    });

    sendTextBtn.addEventListener("click", flushInputText);

    input.addEventListener("compositionstart", () => {
      state.isComposing = true;
    });

    input.addEventListener("compositionend", () => {
      state.isComposing = false;
      if (state.realtimeIme) {
        setTimeout(() => {
          if (state.isComposing) return;
          flushInputText();
        }, 0);
      }
    });

    input.addEventListener("input", () => {
      syncSendDraftVisual();
      if (!state.realtimeIme || state.isComposing) return;
      flushInputText();
    });

    input.addEventListener("keydown", (ev) => {
      if (state.isComposing || ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === "Backspace" && input.value === "") {
        ev.preventDefault();
        sendWs({ type: "key_combo", name: "backspace" });
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        if (input.value) {
          flushInputText();
        } else {
          sendWs({ type: "key_combo", name: "enter" });
        }
      }
    });
  }

  function applyPrefsToControls() {
    $("range-sens").value = String(state.prefs.sensitivity);
    $("val-sens").textContent = String(state.prefs.sensitivity);
    $("range-touch").value = String(state.prefs.touch_sensitivity);
    $("val-touch").textContent = String(state.prefs.touch_sensitivity);
    $("chk-invert-x").checked = Boolean(state.prefs.invert_x);
    $("chk-invert-y").checked = Boolean(state.prefs.invert_y);
    $("btn-clutch-mode").classList.toggle("is-active", state.freeMode);
    $("btn-clutch-mode").textContent = state.freeMode ? "常开中" : "离合模式";
  }

  function setupUiControls() {
    applyPrefsToControls();
    $("btn-gyro").addEventListener("click", toggleGyro);
    $("btn-clutch-mode").addEventListener("click", () => {
      state.freeMode = !state.freeMode;
      state.prefs.free_mode = state.freeMode;
      saveLocalPrefs();
      $("btn-clutch-mode").classList.toggle("is-active", state.freeMode);
      $("btn-clutch-mode").textContent = state.freeMode ? "常开中" : "离合模式";
      sendWs({ type: "config", data: { free_mode: state.freeMode } });
      refreshPadVisual();
    });

    $("btn-recenter").addEventListener("click", () => sendWs({ type: "recenter" }));
    $("btn-center").addEventListener("click", () => sendWs({ type: "recenter" }));

    $("btn-settings").addEventListener("click", () => {
      $("settings-drawer").hidden = !$("settings-drawer").hidden;
    });
    $("btn-close-drawer").addEventListener("click", () => {
      $("settings-drawer").hidden = true;
    });
    $("btn-show-setup").addEventListener("click", () => {
      $("setup-banner").hidden = false;
      $("settings-drawer").hidden = true;
    });
    $("btn-dismiss-setup").addEventListener("click", () => {
      $("setup-banner").hidden = true;
    });
    $("btn-go-https").addEventListener("click", async (ev) => {
      if (state.httpsUrl) return;
      ev.preventDefault();
      await fetchServerMeta();
      if (state.httpsUrl) {
        window.location.href = state.httpsUrl;
      } else {
        alert("未获取到电脑 HTTPS 端口配置，请确认电脑端已开启 TLS");
      }
    });

    $("range-sens").addEventListener("input", (ev) => {
      const val = Number(ev.target.value);
      state.prefs.sensitivity = val;
      saveLocalPrefs();
      $("val-sens").textContent = String(val);
      sendWs({ type: "config", data: { sensitivity: val } });
    });
    $("range-touch").addEventListener("input", (ev) => {
      const val = Number(ev.target.value);
      state.prefs.touch_sensitivity = val;
      saveLocalPrefs();
      $("val-touch").textContent = String(val);
      sendWs({ type: "config", data: { touch_sensitivity: val } });
    });
    $("chk-invert-x").addEventListener("change", (ev) => {
      const checked = Boolean(ev.target.checked);
      state.prefs.invert_x = checked;
      saveLocalPrefs();
      sendWs({ type: "config", data: { invert_x: checked } });
    });
    $("chk-invert-y").addEventListener("change", (ev) => {
      const checked = Boolean(ev.target.checked);
      state.prefs.invert_y = checked;
      saveLocalPrefs();
      sendWs({ type: "config", data: { invert_y: checked } });
    });

    const repeatableCombos = new Set(["backspace", "vol_down", "vol_up"]);
    document.querySelectorAll(".qk-btn").forEach((btn) => {
      const combo = btn.getAttribute("data-combo");
      if (!combo) return;
      if (!repeatableCombos.has(combo)) {
        btn.addEventListener("click", () => sendWs({ type: "key_combo", name: combo }));
        return;
      }
      let delayTimer = null;
      let repeatTimer = null;
      let repeated = false;

      const clearRepeat = (ev) => {
        if (delayTimer !== null) {
          clearTimeout(delayTimer);
          delayTimer = null;
        }
        if (repeatTimer !== null) {
          clearInterval(repeatTimer);
          repeatTimer = null;
        }
        if (!ev || ev.type === "pointercancel" || ev.type === "pointerleave") {
          repeated = false;
        }
      };

      btn.addEventListener("pointerdown", () => {
        clearRepeat();
        repeated = false;
        delayTimer = setTimeout(() => {
          repeated = true;
          sendWs({ type: "key_combo", name: combo });
          repeatTimer = setInterval(() => {
            sendWs({ type: "key_combo", name: combo });
          }, 75);
        }, 360);
      });
      btn.addEventListener("pointerup", clearRepeat);
      btn.addEventListener("pointercancel", clearRepeat);
      btn.addEventListener("pointerleave", clearRepeat);
      repeatCancelFns.push(clearRepeat);

      btn.addEventListener("click", () => {
        if (repeated) {
          repeated = false;
          return;
        }
        sendWs({ type: "key_combo", name: combo });
      });
    });

    bindMouseButton($("btn-left"), "left");
    bindMouseButton($("btn-right"), "right");

    // 切后台/锁屏/失焦时立即释放按键防卡死，切回前台断开时秒重连
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        releaseHeldControls();
      } else if (!state.connected && state.token) {
        state.reconnectAttempts = 0;
        clearTimeout(state.reconnectTimer);
        connectWs();
      }
    });
    window.addEventListener("blur", releaseHeldControls);
  }

  async function bootstrap() {
    loadLocalPrefs();
    state.token = resolveToken();
    const isSetupPath = window.location.pathname === "/setup";
    if (isSetupPath || !window.isSecureContext) {
      $("setup-banner").hidden = false;
    }

    setupUiControls();
    setupTouchPad();
    setupWheelStrip();
    setupImeBar();
    refreshPadVisual();
    if (!window.isSecureContext || isSetupPath) {
      await fetchServerMeta();
    }
    connectWs();

    setInterval(() => {
      if (!state.connected) return;
      if (state.lastPongTs > 0 && performance.now() - state.lastPongTs > 40000) {
        try {
          state.ws && state.ws.close();
        } catch (_) {}
        return;
      }
      sendWs({ type: "ping" });
    }, 15000);
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
