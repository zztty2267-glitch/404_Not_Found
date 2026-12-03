(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const state = {
    token: "",
    ws: null,
    connected: false,
    reconnectTimer: null,
    reconnectAttempts: 0,
    gyroEnabled: false,
    freeMode: false,
    clutchPressed: false,
    leftPressed: false,
    realtimeIme: true,
    isComposing: false,
    lastSentImeValue: "",
    httpsUrl: "",
    lastMotionTs: 0,
    lastImuEmitTs: 0,
    accumGx: 0,
    accumGy: 0,
    accumGz: 0,
    accumCount: 0,
    lastGrav: [0, 0, -9.8],
  };

  function resolveToken() {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("token");
    if (fromQuery) {
      sessionStorage.setItem("cbox_airmouse_token", fromQuery);
      return fromQuery;
    }
    return sessionStorage.getItem("cbox_airmouse_token") || "";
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

  async function fetchServerMeta() {
    try {
      const resp = await fetch("/health");
      if (!resp.ok) return;
      const data = await resp.json();
      if (data && data.https_port && data.tls_enabled) {
        const host = window.location.hostname;
        const tok = encodeURIComponent(state.token);
        state.httpsUrl = `https://${host}:${data.https_port}/?token=${tok}`;
        $("btn-go-https").href = state.httpsUrl;
      }
    } catch (_) {
      // 忽略探测异常
    }
  }

  function connectWs() {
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
      state.reconnectAttempts = 0;
      setStatus("ok", state.gyroEnabled ? "已连接 · 飞鼠" : "已连接 · 触控");
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "config" && msg.data) {
          if (typeof msg.data.sensitivity === "number") {
            $("range-sens").value = String(msg.data.sensitivity);
            $("val-sens").textContent = String(msg.data.sensitivity);
          }
          if (typeof msg.data.touch_sensitivity === "number") {
            $("range-touch").value = String(msg.data.touch_sensitivity);
            $("val-touch").textContent = String(msg.data.touch_sensitivity);
          }
        }
      } catch (_) {}
    };

    ws.onclose = (ev) => {
      state.connected = false;
      state.ws = null;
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
    const active = state.gyroEnabled && (state.clutchPressed || state.freeMode || state.leftPressed);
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

    const deg2rad = Math.PI / 180.0;
    const gx = (rr.beta || 0) * deg2rad;
    const gy = (rr.gamma || 0) * deg2rad;
    const gz = (rr.alpha || 0) * deg2rad;

    const grav = ev.accelerationIncludingGravity;
    if (grav && grav.x !== null && grav.y !== null && grav.z !== null) {
      state.lastGrav = [grav.x, grav.y, grav.z];
    }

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

    const active = state.clutchPressed || state.freeMode || state.leftPressed;
    const isIos = /iPad|iPhone|iPod/.test(navigator.userAgent);
    sendWs({
      type: "imu",
      gx: avgGx,
      gy: avgGy,
      gz: avgGz,
      grav_x: state.lastGrav[0],
      grav_y: state.lastGrav[1],
      grav_z: state.lastGrav[2],
      dt: Math.min(0.1, Math.max(0.004, dt)),
      clutch: active,
      ios: isIos,
    });
  }

  async function toggleGyro() {
    if (state.gyroEnabled) {
      state.gyroEnabled = false;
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
    let startX = 0;
    let startY = 0;
    let lastX = 0;
    let lastY = 0;
    let startTime = 0;
    let movedDist = 0;
    let lastTapTime = 0;

    pad.addEventListener("pointerdown", (ev) => {
      if (activePointerId !== null) return;
      activePointerId = ev.pointerId;
      pad.setPointerCapture(ev.pointerId);
      startX = lastX = ev.clientX;
      startY = lastY = ev.clientY;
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
      // 短促轻点且未明显滑动
      if (duration < 220 && movedDist < 10) {
        if (now - lastTapTime < 280) {
          sendWs({ type: "recenter" });
          lastTapTime = 0;
        } else {
          lastTapTime = now;
          if (!state.gyroEnabled) {
            sendWs({ type: "mouse_button", button: "left", action: "click" });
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
    };
    strip.addEventListener("pointerup", release);
    strip.addEventListener("pointercancel", release);
  }

  function bindMouseButton(el, buttonName) {
    let pointerId = null;

    el.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      if (pointerId !== null) return;
      pointerId = ev.pointerId;
      el.setPointerCapture(ev.pointerId);
      el.classList.add("is-pressed");
      if (buttonName === "left") {
        state.leftPressed = true;
        refreshPadVisual();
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
      }
      sendWs({ type: "mouse_button", button: buttonName, action: "up" });
    };

    el.addEventListener("pointerup", release);
    el.addEventListener("pointercancel", release);
  }

  function setupImeBar() {
    const input = $("ime-input");
    const sendModeBtn = $("btn-send-mode");

    const flushInputText = () => {
      const val = input.value;
      if (!val) return;
      sendWs({ type: "text", text: val });
      input.value = "";
      state.lastSentImeValue = "";
    };

    sendModeBtn.addEventListener("click", () => {
      state.realtimeIme = !state.realtimeIme;
      sendModeBtn.textContent = state.realtimeIme ? "实时" : "整句";
      sendModeBtn.classList.toggle("is-active", !state.realtimeIme);
    });

    $("btn-send-text").addEventListener("click", flushInputText);

    input.addEventListener("compositionstart", () => {
      state.isComposing = true;
    });

    input.addEventListener("compositionend", () => {
      state.isComposing = false;
      if (state.realtimeIme) {
        // 微延时等待输入框值最终落定后发送
        setTimeout(flushInputText, 0);
      }
    });

    input.addEventListener("input", () => {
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

  function setupUiControls() {
    $("btn-gyro").addEventListener("click", toggleGyro);
    $("btn-clutch-mode").addEventListener("click", () => {
      state.freeMode = !state.freeMode;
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

    $("range-sens").addEventListener("input", (ev) => {
      const val = Number(ev.target.value);
      $("val-sens").textContent = String(val);
      sendWs({ type: "config", data: { sensitivity: val } });
    });
    $("range-touch").addEventListener("input", (ev) => {
      const val = Number(ev.target.value);
      $("val-touch").textContent = String(val);
      sendWs({ type: "config", data: { touch_sensitivity: val } });
    });
    $("chk-invert-x").addEventListener("change", (ev) => {
      sendWs({ type: "config", data: { invert_x: Boolean(ev.target.checked) } });
    });
    $("chk-invert-y").addEventListener("change", (ev) => {
      sendWs({ type: "config", data: { invert_y: Boolean(ev.target.checked) } });
    });

    document.querySelectorAll(".qk-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const combo = btn.getAttribute("data-combo");
        if (combo) sendWs({ type: "key_combo", name: combo });
      });
    });

    bindMouseButton($("btn-left"), "left");
    bindMouseButton($("btn-right"), "right");
  }

  function bootstrap() {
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
    fetchServerMeta();
    connectWs();

    // 每 15 秒发送应用层心跳保活
    setInterval(() => {
      sendWs({ type: "ping" });
    }, 15000);
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
