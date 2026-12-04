/* ConvenientBox 前端交互控制器（Unslop + QWebChannel） */
(() => {
  "use strict";

  const TAB_ORDER = ["daily", "devtools", "visual", "workspace", "system", "hotkeys"];

  let backend = null;
  let currentTab = "daily";
  let devTab = "json";
  let clipPinnedOnly = false;
  let studioSelectedPaths = [];
  let studioLastOutDir = "";
  let defaultScanDir = "";
  let cachedClipItems = [];
  let cachedProfiles = [];
  let cachedDownloadsConfig = null;
  let cachedSteamDirect = null;
  let cachedAirMouseInfo = null;
  let activeQrTab = "pair";
  let currentColorObj = {
    hex: "#3B82F6",
    rgb: "rgb(59, 130, 246)",
    hsl: "hsl(217, 91%, 60%)",
    rgba: "rgba(59, 130, 246, 1)",
  };
  let drawerOpen = false;
  let activeConfirmId = null;
  let noteFeedbackTimer = null;
  let focusCountdownTimer = null;
  let pillStretchTimer = null;
  let pillGlideTimer = null;
  let viewEnterTimer = null;

  const focusState = {
    active: false,
    isResident: false,
    endEpoch: 0,
    pid: null,
  };

  const logEntries = [];

  const $ = (id) => document.getElementById(id);

  function parsePayload(raw) {
    if (!raw) return null;
    if (typeof raw !== "string") return raw;
    try {
      return JSON.parse(raw);
    } catch (_err) {
      return null;
    }
  }

  function setDotState(el, state) {
    if (!el) return;
    el.className = "status-dot" + (state ? ` ${state}` : "");
  }

  function setToggle(el, checked) {
    if (!el) return;
    el.setAttribute("aria-checked", checked ? "true" : "false");
  }

  function formatCountdown(endEpoch) {
    const remain = Math.max(0, Math.round(endEpoch - Date.now() / 1000));
    const mm = String(Math.floor(remain / 60)).padStart(2, "0");
    const ss = String(remain % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function updateFocusTick() {
    const desc = $("focus-desc");
    const sideMeta = $("side-focus-meta");
    if (!focusState.active) {
      if (desc) desc.textContent = "未开启";
      if (sideMeta) sideMeta.textContent = "关闭";
      return;
    }
    if (focusState.isResident || !focusState.endEpoch) {
      const pidLabel = focusState.pid ? `PID ${focusState.pid}` : "常驻";
      if (desc) desc.textContent = `常驻运行 · ${pidLabel}`;
      if (sideMeta) sideMeta.textContent = "常驻";
      return;
    }
    const clock = formatCountdown(focusState.endEpoch);
    if (desc) desc.textContent = `剩余 ${clock}`;
    if (sideMeta) sideMeta.textContent = clock;
    if (focusState.endEpoch <= Date.now() / 1000 && backend) {
      backend.refreshStatus();
    }
  }

  function renderKeycaps(container, keys) {
    container.innerHTML = "";
    keys.forEach((k) => {
      const kbd = document.createElement("kbd");
      kbd.className = "keycap";
      kbd.textContent = k;
      container.appendChild(kbd);
    });
  }

  function renderHotkeyGuide(guide) {
    if (!guide) return;
    const panelList = $("panel-hotkeys-list");
    const globalList = $("global-hotkeys-list");
    const hsList = $("hotstrings-list");
    const hsMeta = $("hotstrings-meta");

    const buildRows = (host, items) => {
      if (!host) return;
      host.innerHTML = "";
      (items || []).forEach((item) => {
        const row = document.createElement("div");
        row.className = "hotkey-row";
        const keyWrap = document.createElement("div");
        keyWrap.className = "hotkey-keys";
        renderKeycaps(keyWrap, item.keys || []);
        const desc = document.createElement("span");
        desc.className = "hotkey-desc";
        desc.textContent = item.desc || "";
        row.appendChild(keyWrap);
        row.appendChild(desc);
        host.appendChild(row);
      });
    };

    buildRows(panelList, guide.panel);
    buildRows(globalList, guide.global);

    if (hsMeta) {
      hsMeta.textContent = `自定义 ${(guide.hotstrings || []).length} 条 · 实时写入本地配置并同步 AHK`;
    }
    if (hsList) {
      hsList.innerHTML = "";
      (guide.hotstrings || []).forEach((hs) => {
        const card = document.createElement("div");
        card.className = "hotstring-item";
        card.title = "点击回填至上方编辑器修改";
        const trig = document.createElement("span");
        trig.className = "hotstring-trigger mono";
        trig.textContent = hs.trigger || "";
        const prev = document.createElement("span");
        prev.className = "hotstring-preview";
        prev.textContent = hs.preview || "";

        const delBtn = document.createElement("button");
        delBtn.className = "mini-icon-btn is-danger";
        delBtn.title = "删除该快捷短语";
        delBtn.setAttribute("aria-label", `删除 ${hs.trigger || ""}`);
        delBtn.innerHTML = "×";
        delBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          backend && backend.deleteHotstring(hs.trigger || "");
        });

        card.addEventListener("click", () => {
          $("hs-old-trigger").value = hs.trigger || "";
          $("hs-trigger-input").value = hs.trigger || "";
          $("hs-content-input").value = hs.value !== undefined ? hs.value : (hs.preview || "");
          $("hs-content-input").focus();
        });

        card.appendChild(trig);
        card.appendChild(prev);
        card.appendChild(delBtn);
        hsList.appendChild(card);
      });
    }
  }

  function applyState(payload) {
    if (!payload) return;
    if (typeof payload === "string") {
      payload = JSON.parse(payload);
    }

    const st = payload.status || {};
    const w = payload.watchers || {};

    if (payload.noteTargetName) {
      $("btn-note-target").textContent = payload.noteTargetName;
      $("btn-note-target").title = `点击打开 ${payload.noteTargetFull || payload.noteTargetName}`;
    }
    if (payload.watchSubtitle) {
      $("watch-subtitle").textContent = payload.watchSubtitle;
    }
    if (payload.downloadsDesc) {
      $("downloads-desc").textContent = payload.downloadsDesc;
    }
    if (payload.downloadsConfig) {
      cachedDownloadsConfig = payload.downloadsConfig;
      renderDownloadsSummary(cachedDownloadsConfig);
      if ($("dl-dirs-modal-backdrop")?.classList.contains("is-open")) {
        renderDownloadDirsModal();
      }
    }
    if (payload.steamDirect) {
      applySteamDirectState(payload.steamDirect);
    }

    // 剪贴板守护
    const clipRunning = Boolean(w.clipboardRunning);
    setDotState($("clip-dot"), clipRunning ? "ok" : "");
    setDotState($("side-clip-dot"), clipRunning ? "ok" : "");
    setToggle($("toggle-clip"), clipRunning);
    $("clip-state").textContent = clipRunning
      ? (w.clipboardPid ? `运行中 #${w.clipboardPid}` : "运行中")
      : "未启动";
    $("side-clip-meta").textContent = clipRunning ? "运行中" : "未启动";

    // 截图守护
    const ssRunning = Boolean(w.screenshotRunning);
    setDotState($("ss-dot"), ssRunning ? "ok" : "");
    setDotState($("side-ss-dot"), ssRunning ? "ok" : "");
    setToggle($("toggle-ss"), ssRunning);
    $("ss-state").textContent = ssRunning
      ? (w.screenshotPid ? `运行中 #${w.screenshotPid}` : "运行中")
      : "未启动";
    $("side-ss-meta").textContent = ssRunning ? "运行中" : "未启动";

    if (payload.ssDirShort) {
      $("btn-ss-dir").textContent = `监控目录: ${payload.ssDirShort}`;
      $("btn-ss-dir").title = st.screenshots_dir || payload.ssDirShort;
    }

    // 外置手机空中飞鼠插件状态
    const am = payload.airMouse || {};
    const amAvailable = Boolean(am.available);
    const amRunning = Boolean(am.running);
    setDotState($("am-dot"), amRunning ? "ok" : "");
    setToggle($("toggle-am"), amRunning);
    $("toggle-am").disabled = !amAvailable;
    $("btn-am-connect").disabled = !amAvailable;
    if (!amAvailable) {
      $("am-state").textContent = "未安装";
      $("am-desc").textContent = `未找到外置飞鼠目录（${am.dir || "../air_mouse"}）`;
    } else if (amRunning) {
      $("am-state").textContent = am.pid ? `运行中 #${am.pid}` : "运行中";
      const modeText = am.transportMode === "bluetooth" ? "纯蓝牙 · 0网口" : (am.transportMode === "wifi" ? "WSS加密Wi-Fi" : "蓝牙 + WSS双模");
      const btText = am.btAvailable ? "蓝牙已就绪" : (am.securityNote || "等待连接");
      $("am-desc").textContent = `${modeText} · ${btText}`;
    } else {
      $("am-state").textContent = "未启动";
      const presetText = am.mode === "bluetooth" ? "纯蓝牙 · 0 校园网" : (am.mode === "wifi" ? "WSS 加密 Wi-Fi" : "蓝牙 + WSS 证书钉扎双模");
      $("am-desc").textContent = `外置模块就绪 · 预设：${presetText}`;
    }

    // 系统代理
    const proxyOn = Boolean(st.proxy_enabled);
    setDotState($("proxy-dot"), proxyOn ? "ok" : "");
    setDotState($("side-proxy-dot"), proxyOn ? "ok" : "");
    setToggle($("toggle-proxy"), proxyOn);
    $("proxy-desc").textContent = proxyOn
      ? `已开启 · ${st.proxy_server || ""}`
      : `直连关闭 · 预设 ${st.proxy_server || ""}`;
    $("side-proxy-meta").textContent = proxyOn ? "已开启" : "直连";

    // 专注防休眠
    focusState.active = Boolean(st.focus_active);
    focusState.pid = st.focus_pid || null;
    focusState.endEpoch = Number(st.focus_end_epoch || 0);
    focusState.isResident = focusState.active && !focusState.endEpoch;
    setDotState($("focus-dot"), focusState.active ? "ok" : "");
    setDotState($("side-focus-dot"), focusState.active ? "ok" : "");
    setToggle($("toggle-focus"), focusState.active);
    updateFocusTick();

    // AHK 热键
    const ahkInstalled = Boolean(st.ahk_exe);
    const ahkRunning = Boolean(st.ahk_running);
    setDotState($("ahk-dot"), ahkRunning ? "ok" : ahkInstalled ? "warn" : "");
    if (!ahkInstalled) {
      $("ahk-desc").textContent = "未安装 AutoHotkey v2";
      $("btn-ahk").textContent = "自动安装";
    } else if (ahkRunning) {
      $("ahk-desc").textContent = "热键守护运行中";
      $("btn-ahk").textContent = "重载";
    } else {
      $("ahk-desc").textContent = "已就绪，未启动";
      $("btn-ahk").textContent = "启动";
    }

    // 每日定时任务
    const taskOn = Boolean(st.downloads_task_registered);
    setDotState($("task-dot"), taskOn ? "ok" : "");
    setToggle($("toggle-task"), taskOn);
    $("task-state").textContent = taskOn ? "已开启" : "未开启";

    // 系统集成页
    const ctxOn = Boolean(st.context_menu_installed);
    setDotState($("ctx-dot"), ctxOn ? "ok" : "");
    setToggle($("toggle-ctx"), ctxOn);
    $("ctx-state").textContent = ctxOn ? "已安装" : "未安装";

    $("env-python").textContent = st.python_version || "未知";
    $("env-config").textContent = st.local_config_exists ? "config.local.json" : "默认 config.json";
    if (payload.noteMode) {
      $("env-note-mode").textContent = payload.noteMode;
    }
    if (payload.logsDirShort) {
      $("env-logs-dir").textContent = payload.logsDirShort;
      $("env-logs-dir").title = payload.logsDirFull || payload.logsDirShort;
    }

    if (payload.hotkeyGuide) {
      renderHotkeyGuide(payload.hotkeyGuide);
    }

    if (Array.isArray(payload.clipHistory)) {
      cachedClipItems = payload.clipHistory;
      renderClipHistory(cachedClipItems);
    }
    if (Array.isArray(payload.colorHistory)) {
      const first = payload.colorHistory[0] || currentColorObj;
      renderColorState(first, payload.colorHistory);
    }
    if (Array.isArray(payload.workflowProfiles)) {
      cachedProfiles = payload.workflowProfiles;
      renderWorkflowProfiles(cachedProfiles);
    }
    if (payload.defaultScanDir && !defaultScanDir) {
      defaultScanDir = payload.defaultScanDir;
      const scanIn = $("disk-scan-input");
      if (scanIn && !scanIn.value) {
        scanIn.value = defaultScanDir;
      }
    }

    if (Array.isArray(payload.logs) && logEntries.length === 0) {
      payload.logs.forEach((item) => appendLog(item, { autoOpenOnImportant: false }));
    }
  }

  function appendLog(entry, opts = { autoOpenOnImportant: true }) {
    if (typeof entry === "string") {
      entry = JSON.parse(entry);
    }
    const level = (entry.level || "NORMAL").toUpperCase();
    const message = entry.text || "";
    logEntries.push({ level, text: message });

    const viewport = $("log-viewport");
    if (viewport) {
      const line = document.createElement("div");
      const cls = level === "OK" ? "ok" : level === "WARN" ? "warn" : level === "ERR" ? "err" : level === "INFO" ? "info" : "";
      line.className = `log-line ${cls}`.trim();
      line.textContent = message;
      viewport.appendChild(line);
      viewport.scrollTop = viewport.scrollHeight;
    }

    $("log-count").textContent = String(logEntries.length);

    const cleanSummary = message.replace(/^\[[0-9:]+\]\s*/, "").replace(/\n+/g, " · ");
    $("bar-latest").textContent = cleanSummary || "就绪";
    const barDotState = level === "ERR" ? "err" : level === "WARN" ? "warn" : level === "INFO" ? "info" : "ok";
    setDotState($("bar-dot"), barDotState);

    if (opts.autoOpenOnImportant && (level === "ERR" || message.includes("[演练]") || message.includes("占用详情") || message.includes("测试"))) {
      setDrawerOpen(true);
    }
  }

  function clearLogsUI() {
    logEntries.length = 0;
    $("log-viewport").innerHTML = "";
    $("log-count").textContent = "0";
    $("bar-latest").textContent = "日志已清空";
    setDotState($("bar-dot"), "");
  }

  function moveActivePill(tabName, animate = true) {
    const pill = $("nav-active-pill");
    const target = document.querySelector(`.nav-item[data-tab="${tabName}"]`);
    if (!pill || !target) return;

    const top = target.offsetTop;
    const height = target.offsetHeight || 36;

    if (!animate) {
      pill.style.transition = "none";
      pill.style.setProperty("--pill-h", `${height}px`);
      pill.style.setProperty("--pill-y", `${top}px`);
      pill.style.setProperty("--pill-sy", "1");
      void pill.offsetHeight;
      pill.style.transition = "";
      return;
    }

    if (pillStretchTimer) clearTimeout(pillStretchTimer);
    if (pillGlideTimer) clearTimeout(pillGlideTimer);

    pill.classList.remove("is-gliding");
    void pill.offsetWidth;

    pill.style.setProperty("--pill-h", `${height}px`);
    pill.style.setProperty("--pill-y", `${top}px`);
    pill.style.setProperty("--pill-sy", "1.11");
    pill.classList.add("is-gliding");

    pillStretchTimer = setTimeout(() => {
      pill.style.setProperty("--pill-sy", "1");
    }, 115);
    pillGlideTimer = setTimeout(() => {
      pill.classList.remove("is-gliding");
    }, 390);
  }

  function bindNavHoverPill() {
    const navList = document.querySelector(".nav-list");
    const hoverPill = $("nav-hover-pill");
    if (!navList || !hoverPill) return;

    navList.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("mouseenter", () => {
        hoverPill.style.setProperty("--pill-h", `${btn.offsetHeight || 36}px`);
        hoverPill.style.setProperty("--hover-y", `${btn.offsetTop}px`);
        hoverPill.classList.add("visible");
      });
    });

    navList.addEventListener("mouseleave", () => {
      hoverPill.classList.remove("visible");
    });
  }

  function bindGlassSpecularTracking() {
    const surfaces = document.querySelectorAll(".sidebar, .command-bar, .card, .drawer-dock");
    surfaces.forEach((surface) => {
      let rafPending = false;
      let nextX = 0;
      let nextY = 0;

      surface.addEventListener("pointermove", (e) => {
        const rect = surface.getBoundingClientRect();
        nextX = Math.round(e.clientX - rect.left);
        nextY = Math.round(e.clientY - rect.top);
        if (!rafPending) {
          rafPending = true;
          requestAnimationFrame(() => {
            rafPending = false;
            surface.style.setProperty("--mx", `${nextX}px`);
            surface.style.setProperty("--my", `${nextY}px`);
            surface.classList.add("is-lit");
          });
        }
      });

      surface.addEventListener("pointerleave", () => {
        surface.classList.remove("is-lit");
      });
    });
  }

  function setDrawerOpen(open) {
    drawerOpen = Boolean(open);
    const dock = $("drawer-dock");
    const collapse = $("log-drawer");
    if (dock) dock.classList.toggle("is-open", drawerOpen);
    if (collapse) collapse.setAttribute("aria-hidden", drawerOpen ? "false" : "true");
    $("btn-toggle-drawer").setAttribute("aria-expanded", drawerOpen ? "true" : "false");
    if (drawerOpen) {
      const vp = $("log-viewport");
      if (vp) vp.scrollTop = vp.scrollHeight;
    }
  }

  function switchTab(tabName) {
    if (tabName === currentTab) {
      moveActivePill(tabName, false);
      return;
    }

    if (viewEnterTimer) {
      clearTimeout(viewEnterTimer);
      viewEnterTimer = null;
    }

    const oldIdx = TAB_ORDER.indexOf(currentTab);
    const newIdx = TAB_ORDER.indexOf(tabName);
    const dirClass = newIdx >= oldIdx ? "entering-down" : "entering-up";
    currentTab = tabName;

    document.querySelectorAll(".nav-item").forEach((btn) => {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    moveActivePill(tabName, true);

    let activeViewEl = null;
    document.querySelectorAll(".view").forEach((view) => {
      const match = view.id === `view-${tabName}`;
      view.classList.remove("entering-down", "entering-up");
      view.classList.toggle("active", match);
      view.hidden = !match;
      if (match) {
        void view.offsetWidth;
        view.classList.add(dirClass);
        activeViewEl = view;
      }
    });

    if (activeViewEl) {
      viewEnterTimer = setTimeout(() => {
        activeViewEl.classList.remove("entering-down", "entering-up");
        viewEnterTimer = null;
      }, 440);
    }

    if (backend && backend.setActiveTab) {
      backend.setActiveTab(tabName);
    }
  }

  function flashInline(elId, text, isError = false, ms = 2200) {
    const el = $(elId);
    if (!el) return;
    el.textContent = text;
    el.className = "inline-feedback" + (isError ? " error" : "");
    el.hidden = !text;
    if (ms > 0 && text) {
      setTimeout(() => {
        if (el.textContent === text) el.hidden = true;
      }, ms);
    }
  }

  function renderClipHistory(items) {
    const host = $("clip-history-list");
    const cnt = $("clip-history-count");
    if (!host) return;
    const kw = ($("clip-search-input")?.value || "").trim().toLowerCase();
    const list = (items || []).filter((item) => {
      if (clipPinnedOnly && !item.pinned) return false;
      if (kw && !String(item.text || "").toLowerCase().includes(kw)) return false;
      return true;
    });
    if (cnt) cnt.textContent = `${list.length} 条记录`;
    host.innerHTML = "";
    if (list.length === 0) {
      const empty = document.createElement("div");
      empty.className = "clip-empty";
      empty.textContent = kw || clipPinnedOnly ? "没有匹配的剪贴板记录" : "尚无剪贴板记录，复制文本或链接后将自动收录";
      host.appendChild(empty);
      return;
    }
    list.forEach((item) => {
      const row = document.createElement("div");
      row.className = "clip-item";

      const main = document.createElement("div");
      main.className = "clip-item-main";
      main.title = "点击直接复制写回系统剪贴板";
      const badge = document.createElement("span");
      badge.className = "clip-kind mono";
      badge.textContent = item.kind || "text";
      const prev = document.createElement("span");
      prev.className = "clip-preview";
      prev.textContent = item.preview || "";
      const ts = document.createElement("span");
      ts.className = "clip-time mono";
      ts.textContent = item.timestamp || "";
      main.appendChild(badge);
      main.appendChild(prev);
      main.appendChild(ts);
      main.addEventListener("click", () => backend && backend.copyHistoryItem(item.id));

      const pinBtn = document.createElement("button");
      pinBtn.className = "mini-icon-btn" + (item.pinned ? " is-pinned" : "");
      pinBtn.title = item.pinned ? "取消置顶收藏" : "置顶收藏";
      pinBtn.textContent = item.pinned ? "★" : "☆";
      pinBtn.addEventListener("click", () => backend && backend.togglePinHistory(item.id));

      const delBtn = document.createElement("button");
      delBtn.className = "mini-icon-btn is-danger";
      delBtn.title = "删除该条记录";
      delBtn.textContent = "×";
      delBtn.addEventListener("click", () => backend && backend.deleteHistoryItem(item.id));

      row.appendChild(main);
      row.appendChild(pinBtn);
      row.appendChild(delBtn);
      host.appendChild(row);
    });
  }

  function setDevTab(mode) {
    devTab = mode;
    document.querySelectorAll("#dev-mode-tabs .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.devTab === mode);
    });
    const regexBar = $("dev-regex-bar");
    if (regexBar) regexBar.hidden = mode !== "regex";
    const pBtn = $("btn-dev-run-primary");
    const sBtn = $("btn-dev-run-secondary");
    if (!pBtn || !sBtn) return;

    if (mode === "json") {
      pBtn.textContent = "格式化";
      sBtn.textContent = "压缩";
      sBtn.hidden = false;
    } else if (mode === "base64" || mode === "url") {
      pBtn.textContent = "编码";
      sBtn.textContent = "解码";
      sBtn.hidden = false;
    } else if (mode === "timestamp") {
      pBtn.textContent = "双向转换";
      sBtn.hidden = true;
    } else if (mode === "regex") {
      pBtn.textContent = "执行匹配";
      sBtn.hidden = true;
    } else if (mode === "hash") {
      pBtn.textContent = "计算哈希";
      sBtn.hidden = true;
    }
  }

  function runDevTool(isSecondary = false) {
    if (!backend || !backend.devTransform) return;
    let tool = devTab;
    if (devTab === "json") tool = isSecondary ? "json_minify" : "json_pretty";
    else if (devTab === "base64") tool = isSecondary ? "b64_decode" : "b64_encode";
    else if (devTab === "url") tool = isSecondary ? "url_decode" : "url_encode";

    const payload = {
      input: $("dev-input")?.value || "",
      pattern: $("dev-regex-pattern")?.value || "",
      ignoreCase: Boolean($("dev-regex-icase")?.checked),
      multiline: Boolean($("dev-regex-multiline")?.checked),
    };
    backend.devTransform(tool, JSON.stringify(payload), (resStr) => {
      const res = parsePayload(resStr);
      if (!res) return;
      const meta = $("dev-meta");
      const out = $("dev-output");
      if (res.ok) {
        if (out) out.value = res.output || "";
        if (meta) meta.textContent = res.meta || "完成";
      } else {
        if (out) out.value = res.error || "执行失败";
        if (meta) meta.textContent = "参数或语法错误";
      }
    });
  }

  function renderColorState(current, items) {
    if (current && current.hex) {
      currentColorObj = current;
      const swatch = $("color-preview-swatch");
      if (swatch) swatch.style.background = current.hex;
      if ($("color-hex-val")) $("color-hex-val").textContent = current.hex;
      if ($("color-rgb-val")) $("color-rgb-val").textContent = current.rgb;
      if ($("color-hsl-val")) $("color-hsl-val").textContent = current.hsl;
      if ($("color-rgba-val")) $("color-rgba-val").textContent = current.rgba;
    }
    const grid = $("color-history-grid");
    if (!grid) return;
    grid.innerHTML = "";
    if (!items || items.length === 0) {
      const tip = document.createElement("span");
      tip.className = "clip-time";
      tip.textContent = "点击左侧「吸管取色」捕捉屏幕色值，历史色卡将保存在此";
      grid.appendChild(tip);
      return;
    }
    items.forEach((col) => {
      const chip = document.createElement("button");
      chip.className = "color-chip mono";
      chip.title = `${col.hex} · ${col.rgb}\n左键复制 HEX · 右键移除`;
      const dot = document.createElement("span");
      dot.className = "color-chip-dot";
      dot.style.background = col.hex;
      const txt = document.createElement("span");
      txt.textContent = col.hex;
      chip.appendChild(dot);
      chip.appendChild(txt);
      chip.addEventListener("click", () => {
        renderColorState(col, items);
        backend && backend.copyColorValue(col.hex);
      });
      chip.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        backend && backend.deleteColorItem(col.hex);
      });
      grid.appendChild(chip);
    });
  }

  function renderOcrResult(payload) {
    const res = parsePayload(payload);
    if (!res) return;
    const area = $("ocr-result-text");
    const meta = $("ocr-meta");
    if (res.ok) {
      if (area) area.value = res.text || "";
      if (meta) meta.textContent = res.text ? `已提取 ${res.lines || 0} 行文字` : "未检出清晰文本";
    } else {
      if (meta) meta.textContent = res.error || "识别失败";
    }
  }

  function renderStudioResult(payload) {
    const res = parsePayload(payload);
    if (!res) return;
    const meta = $("studio-result-meta");
    const openBtn = $("btn-studio-open-out");
    if (res.output_dir) {
      studioLastOutDir = res.output_dir;
      if (openBtn) openBtn.hidden = false;
    }
    if (meta) {
      meta.textContent = `处理完成：成功 ${res.processed} 张，失败 ${res.failed} 张，累计节省体积 ${res.saved_pct}% -> ${res.output_dir}`;
    }
  }

  function renderWorkflowProfiles(profiles) {
    const grid = $("workflow-profiles-grid");
    if (!grid) return;
    grid.innerHTML = "";
    (profiles || []).forEach((prof) => {
      const card = document.createElement("div");
      card.className = "profile-card";
      const head = document.createElement("div");
      head.className = "profile-card-head";
      const name = document.createElement("span");
      name.className = "profile-name";
      name.textContent = prof.name || "";
      const del = document.createElement("button");
      del.className = "mini-icon-btn is-danger";
      del.title = "移除该情景预设";
      del.textContent = "×";
      del.addEventListener("click", () => backend && backend.deleteWorkflowProfile(prof.id));
      head.appendChild(name);
      head.appendChild(del);

      const desc = document.createElement("p");
      desc.className = "profile-desc";
      desc.textContent = prof.desc || "";

      const actions = document.createElement("div");
      actions.className = "profile-card-actions";
      const runBtn = document.createElement("button");
      runBtn.className = "btn btn-secondary btn-sm";
      runBtn.dataset.module = "workflow";
      runBtn.textContent = "一键切换";
      runBtn.addEventListener("click", () => backend && backend.applyWorkflowProfile(prof.id));
      actions.appendChild(runBtn);

      card.appendChild(head);
      card.appendChild(desc);
      card.appendChild(actions);
      grid.appendChild(card);
    });
  }

  function renderSysMetrics(payload) {
    const m = parsePayload(payload);
    if (!m) return;
    if ($("metrics-cpu-val")) $("metrics-cpu-val").textContent = `${m.cpu_pct ?? 0}%`;
    if ($("metrics-cpu-bar")) $("metrics-cpu-bar").style.width = `${Math.min(100, m.cpu_pct || 0)}%`;
    if ($("metrics-mem-val")) $("metrics-mem-val").textContent = `${m.mem_used_gb ?? 0} / ${m.mem_total_gb ?? 0} G`;
    if ($("metrics-mem-bar")) $("metrics-mem-bar").style.width = `${Math.min(100, m.mem_pct || 0)}%`;
    if ($("metrics-net-val")) $("metrics-net-val").textContent = `↓ ${m.net_rx_kbps ?? 0} KB/s · ↑ ${m.net_tx_kbps ?? 0} KB/s`;

    const disks = $("metrics-disks-list");
    if (disks) {
      disks.innerHTML = "";
      (m.disks || []).forEach((d) => {
        const pill = document.createElement("span");
        pill.className = "disk-pill mono";
        pill.textContent = `${d.mount} 剩 ${d.free_gb}G (${d.percent}%)`;
        disks.appendChild(pill);
      });
    }
    const procs = $("metrics-procs-list");
    if (procs) {
      procs.innerHTML = "";
      (m.top_procs || []).forEach((p) => {
        const row = document.createElement("div");
        row.className = "proc-row mono";
        row.innerHTML = `<span></span><span></span>`;
        row.children[0].textContent = `${p.name} (#${p.pid})`;
        row.children[1].textContent = `${p.mem_mb} MB`;
        procs.appendChild(row);
      });
    }
  }

  function renderDiskScan(payload) {
    const res = parsePayload(payload);
    if (!res) return;
    const meta = $("disk-scan-meta");
    const list = $("disk-scan-list");
    if (!list) return;
    if (!res.ok) {
      if (meta) meta.textContent = res.error || "扫描失败";
      return;
    }
    if (meta) meta.textContent = `扫 ${res.scanned_files} 文件 · 共 ${res.items.length} 高占项`;
    list.innerHTML = "";
    if (!res.items || res.items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "clip-empty";
      empty.textContent = "该目录下未发现大于 10 MB 的文件或缓存目录";
      list.appendChild(empty);
      return;
    }
    res.items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "disk-item";
      row.title = it.path;
      const badge = document.createElement("span");
      badge.className = "clip-kind mono";
      badge.textContent = it.kind === "cache_dir" ? "缓存" : "文件";
      const name = document.createElement("span");
      name.className = "disk-item-name";
      name.textContent = it.name;
      const sz = document.createElement("span");
      sz.className = "disk-item-size mono";
      sz.textContent = `${it.size_mb} MB`;
      const btn = document.createElement("button");
      btn.className = "btn btn-danger btn-sm";
      btn.textContent = "回收";
      btn.addEventListener("click", () => backend && backend.recycleDiskItem(it.path));
      row.appendChild(badge);
      row.appendChild(name);
      row.appendChild(sz);
      row.appendChild(btn);
      list.appendChild(row);
    });
  }

  function applyBusy(payload) {
    if (typeof payload === "string") payload = JSON.parse(payload);
    const activeModules = new Set(payload.busyModules || []);
    document.querySelectorAll("[data-module]").forEach((el) => {
      el.disabled = activeModules.has(el.dataset.module);
    });
    const refreshBtn = $("btn-refresh");
    if (refreshBtn) {
      refreshBtn.classList.toggle("is-spinning", activeModules.has("refresh"));
    }
    const hasTasks = (payload.activeLabels || []).length > 0;
    $("bar-busy").hidden = !hasTasks;
    $("btn-abort").hidden = !hasTasks;
    if (hasTasks) {
      $("bar-busy").textContent = `执行中: ${payload.activeLabels[0]}`;
    }
  }

  function handleFeedback(payload) {
    if (typeof payload === "string") payload = JSON.parse(payload);
    const { kind, text, isError, durationMs } = payload;
    if (kind === "note") {
      const el = $("note-feedback");
      const bar = $("note-bar");
      if (noteFeedbackTimer) clearTimeout(noteFeedbackTimer);
      bar.classList.toggle("has-error", Boolean(isError));
      if (!text) {
        el.hidden = true;
        return;
      }
      el.textContent = text;
      el.className = "inline-feedback" + (isError ? " error" : "");
      el.hidden = false;
      if (durationMs > 0) {
        noteFeedbackTimer = setTimeout(() => {
          el.hidden = true;
          bar.classList.remove("has-error");
        }, durationMs);
      }
    } else if (kind === "port") {
      const input = $("port-input");
      const hint = $("port-hint");
      input.classList.toggle("has-error", Boolean(isError));
      hint.className = "row-desc port-hint" + (isError ? " error" : "");
      hint.textContent = text || "输入端口按 Enter 查询详情，终止前将二次确认";
    } else if (kind === "focus") {
      const wrap = $("focus-min-wrap");
      wrap.classList.toggle("has-error", Boolean(isError));
      if (text) {
        $("focus-desc").textContent = text;
      }
    } else if (kind === "clearNote") {
      $("note-input").value = "";
      $("note-todo-badge").hidden = true;
    } else if (kind === "hotstring") {
      flashInline("hotstring-feedback", text, isError, durationMs || 2000);
    } else if (kind === "color") {
      flashInline("color-feedback", text, isError, durationMs || 1800);
    } else if (kind === "workflow") {
      flashInline("workflow-feedback", text, isError, durationMs || 2200);
    } else if (kind === "disk") {
      flashInline("disk-feedback", text, isError, durationMs || 2600);
    } else if (kind === "downloads") {
      flashInline("dl-dir-feedback", text, isError, durationMs || 2800);
    } else if (kind === "steam") {
      flashInline("steam-modal-feedback", text, isError, durationMs || 3000);
      if (text && $("steam-desc")) {
        $("steam-desc").textContent = text;
      }
    } else if (kind === "studio") {
      const m = $("studio-result-meta");
      if (m && text) m.textContent = text;
    } else if (kind === "clipHistory") {
      flashInline("clip-feedback", text, isError, durationMs || 2200);
    } else if (kind === "global") {
      const bar = $("bar-busy");
      if (bar && text) {
        bar.textContent = text;
        bar.hidden = false;
        setTimeout(() => {
          if (bar.textContent === text) bar.hidden = true;
        }, durationMs || 2800);
      }
    }
  }

  function renderDownloadsSummary(dlCfg) {
    const btn = $("btn-dl-dirs");
    if (!btn || !dlCfg) return;
    const includeDef = Boolean(dlCfg.includeDefault);
    const customList = Array.isArray(dlCfg.customDirs) ? dlCfg.customDirs : [];
    const total = (includeDef ? 1 : 0) + customList.length;

    if (total === 0) {
      btn.textContent = "整理范围: 未启用目录 · 点击添加";
      btn.title = "点击打开多目录管理弹窗";
    } else if (includeDef && customList.length === 0) {
      btn.textContent = "整理范围: 系统下载 · 添加多目录";
      btn.title = `当前仅整理: ${dlCfg.defaultDir || "系统下载目录"}（点击添加更多目录）`;
    } else if (!includeDef && customList.length === 1) {
      btn.textContent = `整理范围: ${customList[0].name} · 管理目录`;
      btn.title = `当前整理: ${customList[0].path}`;
    } else {
      btn.textContent = `整理范围: 共 ${total} 个目录 · 点击管理`;
      btn.title = (dlCfg.effectiveDirs || []).join("\n");
    }
  }

  function renderDownloadDirsModal() {
    const dlCfg = cachedDownloadsConfig || {
      includeDefault: true,
      defaultDir: "",
      defaultExists: true,
      customDirs: [],
      effectiveDirs: [],
    };

    const includeDef = Boolean(dlCfg.includeDefault);
    setToggle($("toggle-dl-default"), includeDef);
    const defBadge = $("dl-default-status");
    if (defBadge) {
      defBadge.textContent = includeDef ? "已启用" : "已停用";
      defBadge.className = "dl-dir-badge mono" + (includeDef ? "" : " is-off");
    }
    const defPathBtn = $("btn-dl-default-open");
    if (defPathBtn) {
      defPathBtn.textContent = dlCfg.defaultDir || "未解析";
      defPathBtn.title = dlCfg.defaultDir ? `点击在资源管理器中打开 ${dlCfg.defaultDir}` : "";
    }

    const customList = Array.isArray(dlCfg.customDirs) ? dlCfg.customDirs : [];
    if ($("dl-custom-count")) {
      $("dl-custom-count").textContent = `${customList.length} 个目录`;
    }
    const totalActive = (includeDef ? 1 : 0) + customList.length;
    setDotState($("dl-dirs-modal-dot"), totalActive > 0 ? "ok" : "warn");

    const listEl = $("dl-custom-dirs-list");
    if (!listEl) return;
    listEl.innerHTML = "";
    if (customList.length === 0) {
      const empty = document.createElement("div");
      empty.className = "clip-empty";
      empty.textContent = "暂未添加额外下载目录，可输入路径或点击「浏览」加入浏览器 / IDM / 网盘等目录";
      listEl.appendChild(empty);
      return;
    }

    customList.forEach((item) => {
      const row = document.createElement("div");
      row.className = "dl-dir-item";

      const info = document.createElement("div");
      info.className = "dl-dir-info";

      const titleRow = document.createElement("div");
      titleRow.className = "dl-dir-title-row";
      const nameSpan = document.createElement("span");
      nameSpan.className = "dl-dir-name";
      nameSpan.textContent = item.name || item.path;
      titleRow.appendChild(nameSpan);

      if (item.exists === false) {
        const warnTag = document.createElement("span");
        warnTag.className = "dl-dir-badge mono is-warn";
        warnTag.textContent = "目录不存在";
        titleRow.appendChild(warnTag);
      }

      const pathBtn = document.createElement("button");
      pathBtn.type = "button";
      pathBtn.className = "link-btn mono dl-dir-path-btn";
      pathBtn.textContent = item.path;
      pathBtn.title = `点击在资源管理器中打开 ${item.path}`;
      pathBtn.addEventListener("click", () => backend && backend.openDownloadDir(item.path));

      info.appendChild(titleRow);
      info.appendChild(pathBtn);

      const actions = document.createElement("div");
      actions.className = "dl-dir-item-actions";

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "mini-icon-btn is-danger";
      rmBtn.title = "从整理列表移除（不会删除本地文件）";
      rmBtn.textContent = "×";
      rmBtn.addEventListener("click", () => {
        if (!backend) return;
        backend.removeDownloadDir(item.path, (resStr) => {
          const res = parsePayload(resStr);
          if (res && res.downloadsConfig) {
            cachedDownloadsConfig = res.downloadsConfig;
            renderDownloadsSummary(cachedDownloadsConfig);
            renderDownloadDirsModal();
            flashInline("dl-dir-feedback", "已从整理列表移除", false, 1800);
          }
        });
      });

      actions.appendChild(rmBtn);
      row.appendChild(info);
      row.appendChild(actions);
      listEl.appendChild(row);
    });
  }

  function openDownloadDirsModal() {
    renderDownloadDirsModal();
    const fb = $("dl-dir-feedback");
    if (fb) fb.hidden = true;
    const backdrop = $("dl-dirs-modal-backdrop");
    if (!backdrop) return;
    backdrop.setAttribute("aria-hidden", "false");
    backdrop.classList.add("is-open");
  }

  function closeDownloadDirsModal() {
    const backdrop = $("dl-dirs-modal-backdrop");
    if (!backdrop || !backdrop.classList.contains("is-open")) return;
    backdrop.classList.remove("is-open");
    backdrop.setAttribute("aria-hidden", "true");
  }

  function applySteamDirectState(payload) {
    const data = parsePayload(payload);
    if (!data) return;
    cachedSteamDirect = Object.assign({}, cachedSteamDirect || {}, data);
    const enabled = Boolean(cachedSteamDirect.enabled);
    const hasVirt = Boolean(cachedSteamDirect.hasVirtual);
    const virtList = Array.isArray(cachedSteamDirect.virtualNames) ? cachedSteamDirect.virtualNames : [];
    const physAlias = cachedSteamDirect.physicalAlias || "";
    const fakeDetected = Boolean(cachedSteamDirect.fakeIpDetected);

    setDotState($("steam-dot"), enabled ? "ok" : fakeDetected ? "warn" : "");
    setToggle($("toggle-steam"), enabled);
    if ($("steam-state")) {
      $("steam-state").textContent = enabled ? "物理直连中" : "未开启";
    }
    if ($("steam-desc")) {
      if (enabled) {
        $("steam-desc").textContent = physAlias
          ? `已绑定 ${physAlias} 直连 (${cachedSteamDirect.domainCount || 0} 节点 · 0 VPN 流量)`
          : "物理宽带直连分流已启用";
      } else if (hasVirt && fakeDetected) {
        $("steam-desc").textContent = `检测到 ${virtList[0] || "虚拟网卡"} 正接管 Steam 下载`;
      } else {
        $("steam-desc").textContent = "开启虚拟网卡时绕过 VPN，走物理宽带下载";
      }
    }
    if ($("steam-direct-modal-backdrop")?.classList.contains("is-open")) {
      renderSteamDirectModal();
    }
  }

  function renderSteamDirectModal() {
    const data = cachedSteamDirect || {};
    const enabled = Boolean(data.enabled);
    setDotState($("steam-modal-dot"), enabled ? "ok" : data.fakeIpDetected ? "warn" : "");

    if ($("steam-phys-info")) {
      $("steam-phys-info").textContent = data.physicalAlias
        ? `${data.physicalAlias} (${data.physicalGateway || "-"})`
        : "未检测到物理默认网关";
    }
    if ($("steam-virt-info")) {
      const virtNames = Array.isArray(data.virtualNames) && data.virtualNames.length > 0 ? data.virtualNames.join(", ") : "";
      if (virtNames) {
        $("steam-virt-info").textContent = `${virtNames}${data.fakeIpDetected ? " · Fake-IP 拦截中" : ""}`;
      } else {
        $("steam-virt-info").textContent = data.fakeIpDetected ? "Fake-IP 已接管" : "未检测到活跃 VPN/TUN";
      }
    }

    const modalToggleBtn = $("btn-steam-modal-toggle");
    if (modalToggleBtn) {
      modalToggleBtn.textContent = enabled ? "关闭物理直连" : "开启物理直连";
      modalToggleBtn.className = `btn ${enabled ? "btn-danger" : "btn-primary"} btn-sm`;
    }

    const discList = Array.isArray(data.discoveredDomains) ? data.discoveredDomains : [];
    if ($("steam-domain-count")) {
      $("steam-domain-count").textContent = String(data.domainCount || discList.length || 0);
    }

    const listEl = $("steam-verify-list");
    if (!listEl) return;
    listEl.innerHTML = "";

    const checks = Array.isArray(data.checks) ? data.checks : [];
    if ($("steam-verify-summary")) {
      if (checks.length > 0) {
        const physOk = checks.filter((c) => c.viaPhysical).length;
        $("steam-verify-summary").textContent =
          physOk === checks.length ? `${physOk}/${checks.length} 节点全部物理直连` : `${physOk}/${checks.length} 物理直连`;
      } else {
        $("steam-verify-summary").textContent = "点击「实时核验出口」刷新";
      }
    }

    if (checks.length === 0) {
      const empty = document.createElement("div");
      empty.className = "clip-empty";
      empty.textContent = data.probeDomain && data.probeIp
        ? `当前探测 ${data.probeDomain} -> ${data.probeIp}，点击「实时核验出口」查看完整出口链路`
        : "点击「实时核验出口」检测各 Steam 下载节点实际出口网卡";
      listEl.appendChild(empty);
      return;
    }

    checks.forEach((item) => {
      const row = document.createElement("div");
      row.className = "steam-verify-row";

      const domSpan = document.createElement("span");
      domSpan.className = "steam-verify-domain mono";
      domSpan.textContent = item.domain || "";
      domSpan.title = item.domain || "";

      const ipSpan = document.createElement("span");
      ipSpan.className = "steam-verify-ip mono";
      ipSpan.textContent = item.ip || "解析失败";

      const badge = document.createElement("span");
      badge.className = "dl-dir-badge mono" + (item.viaPhysical ? "" : " is-warn");
      if (item.viaPhysical) {
        badge.textContent = `物理直连 (${item.egressAlias || "物理网卡"})`;
      } else if (item.isFakeIp) {
        badge.textContent = `走虚拟网卡 (${item.egressAlias || "Fake-IP"})`;
      } else {
        badge.textContent = item.egressAlias ? `经 ${item.egressAlias}` : "未直连";
      }

      row.appendChild(domSpan);
      row.appendChild(ipSpan);
      row.appendChild(badge);
      listEl.appendChild(row);
    });
  }

  function openSteamDirectModal() {
    renderSteamDirectModal();
    const fb = $("steam-modal-feedback");
    if (fb) fb.hidden = true;
    const backdrop = $("steam-direct-modal-backdrop");
    if (!backdrop) return;
    backdrop.setAttribute("aria-hidden", "false");
    backdrop.classList.add("is-open");
    if (backend && typeof backend.verifySteamDirect === "function") {
      backend.verifySteamDirect();
    }
  }

  function closeSteamDirectModal() {
    const backdrop = $("steam-direct-modal-backdrop");
    if (!backdrop || !backdrop.classList.contains("is-open")) return;
    backdrop.classList.remove("is-open");
    backdrop.setAttribute("aria-hidden", "true");
  }

  function submitAddDownloadDir(rawPath) {
    if (!backend) return;
    backend.addDownloadDir(rawPath || "", (resStr) => {
      const res = parsePayload(resStr);
      if (!res) return;
      if (res.downloadsConfig) {
        cachedDownloadsConfig = res.downloadsConfig;
        renderDownloadsSummary(cachedDownloadsConfig);
        renderDownloadDirsModal();
      }
      if (res.ok) {
        if ($("dl-dir-input")) $("dl-dir-input").value = "";
        flashInline("dl-dir-feedback", res.message || "已添加下载目录", false, 2200);
      } else {
        flashInline("dl-dir-feedback", res.error || "添加目录失败", true, 3200);
      }
    });
  }

  function openConfirmModal(payload) {
    if (typeof payload === "string") payload = JSON.parse(payload);
    activeConfirmId = payload.requestId;
    $("modal-title").textContent = payload.title || "确认操作";
    $("modal-message").textContent = payload.message || "";

    const detailEl = $("modal-detail");
    if (payload.detailText) {
      detailEl.textContent = payload.detailText;
      detailEl.hidden = false;
    } else {
      detailEl.hidden = true;
      detailEl.textContent = "";
    }

    const variant = payload.variant || "primary";
    const showCancel = payload.showCancel !== false;
    setDotState($("modal-dot"), variant === "danger" ? "err" : showCancel ? "info" : "ok");

    const cancelBtn = $("modal-cancel");
    const confirmBtn = $("modal-confirm");
    cancelBtn.hidden = !showCancel;
    cancelBtn.textContent = payload.cancelText || "取消";
    confirmBtn.textContent = payload.confirmText || "确认";
    confirmBtn.className = `btn ${variant === "danger" ? "btn-danger" : "btn-primary"}`;

    const backdrop = $("modal-backdrop");
    backdrop.setAttribute("aria-hidden", "false");
    backdrop.classList.add("is-open");
    if (showCancel && variant === "danger") {
      cancelBtn.focus();
    } else {
      confirmBtn.focus();
    }
  }

  function closeModal(accepted) {
    const backdrop = $("modal-backdrop");
    if (!backdrop.classList.contains("is-open")) return;
    backdrop.classList.remove("is-open");
    backdrop.setAttribute("aria-hidden", "true");
    const reqId = activeConfirmId;
    activeConfirmId = null;
    if (reqId && backend) {
      backend.resolveConfirm(reqId, Boolean(accepted));
    }
  }

  function renderAirMouseModal() {
    if (!cachedAirMouseInfo || !cachedAirMouseInfo.running) return;
    const mode = cachedAirMouseInfo.transportMode || cachedAirMouseInfo.mode || "dual";
    const isBtOnly = mode === "bluetooth";
    const isDual = mode === "dual";
    $("qr-mode-bt").classList.toggle("is-active", isBtOnly);
    $("qr-mode-dual").classList.toggle("is-active", isDual);

    const hasSetup = Boolean(cachedAirMouseInfo.setupUrl);
    const viewTabs = $("qr-view-tabs");
    if (viewTabs) {
      viewTabs.hidden = isBtOnly;
    }
    $("qr-tab-setup").disabled = !hasSetup;
    const isSetup = !isBtOnly && activeQrTab === "setup" && hasSetup;
    $("qr-tab-pair").classList.toggle("is-active", !isSetup);
    $("qr-tab-setup").classList.toggle("is-active", isSetup);

    const imgSrc = isSetup ? cachedAirMouseInfo.setupQrDataUri : cachedAirMouseInfo.pairQrDataUri;
    const previewWrap = $("qr-preview-wrap");
    if (previewWrap) {
      previewWrap.hidden = !imgSrc;
    }
    if (imgSrc) {
      $("qr-preview-img").src = imgSrc;
    }

    const btLine = cachedAirMouseInfo.btAvailable
      ? `蓝牙直连已就绪（${cachedAirMouseInfo.btName || "本机蓝牙"} · MAC ${cachedAirMouseInfo.btMac || ""}）`
      : (cachedAirMouseInfo.btMessage || "本机蓝牙未开启");
    const secLine = cachedAirMouseInfo.securityNote || "";

    if (isSetup) {
      $("qr-modal-hint").textContent = "iPhone Safari 首次开启 60Hz 陀螺仪：扫码下载本地证书并信任一次（Android App 已内置指纹钉扎，无需此步）。";
      $("qr-modal-url").textContent = cachedAirMouseInfo.setupUrl || "";
    } else if (isBtOnly) {
      $("qr-modal-hint").textContent = `${btLine} · 纯蓝牙隔离模式已开启，不开放任何校园网端口。请在手机点「蓝牙」一键直连。`;
      $("qr-modal-url").textContent = `蓝牙名称: ${cachedAirMouseInfo.btName || "请先打开 Windows 蓝牙"}\n蓝牙 MAC: ${cachedAirMouseInfo.btMac || "-"}\n通道号  : ${cachedAirMouseInfo.btChannel || "-"}`;
    } else if (mode === "wifi") {
      $("qr-modal-hint").textContent = `仅加密 Wi-Fi 模式${secLine ? " · " + secLine : ""}${cachedAirMouseInfo.tlsEnabled ? " · WSS 证书指纹钉扎" : ""}`;
      $("qr-modal-url").textContent = cachedAirMouseInfo.pairUrl || "";
    } else {
      $("qr-modal-hint").textContent = `${btLine}${secLine ? " · " + secLine : ""}${cachedAirMouseInfo.tlsEnabled ? " · WSS 证书指纹钉扎" : ""}`;
      $("qr-modal-url").textContent = cachedAirMouseInfo.pairUrl || btLine;
    }
  }

  let airMousePollSeq = 0;

  function applyAirMousePairingPayload(raw) {
    const info = parsePayload(raw);
    if (!info) return null;
    if (info.running) {
      cachedAirMouseInfo = info;
      activeQrTab = "pair";
      renderAirMouseModal();
      const backdrop = $("qr-modal-backdrop");
      backdrop.setAttribute("aria-hidden", "false");
      backdrop.classList.add("is-open");
    }
    return info;
  }

  function openAirMouseModal(autoStartIfStopped = true, retryOnStopped = false) {
    if (!backend) return;
    const mySeq = ++airMousePollSeq;
    const pollInfo = (retriesLeft) => {
      if (mySeq !== airMousePollSeq) return;
      const ask = () => {
        backend.getAirMousePairingInfo((raw) => {
          if (mySeq !== airMousePollSeq) return;
          const info = applyAirMousePairingPayload(raw);
          if (info && info.running) return;
          if (retriesLeft > 0) {
            setTimeout(() => pollInfo(retriesLeft - 1), 350);
          } else {
            const errMsg = (info && info.error) || "空中飞鼠服务启动或切换超时，请查看输出日志";
            handleFeedback({ kind: "global", text: errMsg, isError: true, durationMs: 3600 });
            if ($("qr-modal-backdrop")?.classList.contains("is-open")) {
              $("qr-modal-hint").textContent = errMsg;
            }
          }
        });
      };
      ask();
    };

    backend.getAirMousePairingInfo((raw) => {
      if (mySeq !== airMousePollSeq) return;
      const info = applyAirMousePairingPayload(raw);
      if (info && info.running) {
        return;
      }
      if (autoStartIfStopped && info && info.available) {
        backend.toggleAirMouse();
        pollInfo(14);
      } else if (retryOnStopped) {
        pollInfo(14);
      } else if (info && info.error) {
        handleFeedback({ kind: "global", text: info.error, isError: true, durationMs: 3200 });
      }
    });
  }

  function closeQrModal() {
    const backdrop = $("qr-modal-backdrop");
    if (!backdrop) return;
    backdrop.classList.remove("is-open");
    backdrop.setAttribute("aria-hidden", "true");
  }

  function applyWindowState(payload) {
    const data = parsePayload(payload);
    if (!data) return;
    const maximized = Boolean(data.maximized);
    const frame = $("window-frame");
    if (frame) frame.classList.toggle("is-maximized", maximized);
    const maxBtn = $("btn-win-max");
    if (maxBtn) {
      const label = maximized ? "还原" : "最大化";
      maxBtn.title = label;
      maxBtn.setAttribute("aria-label", label);
    }
  }

  function bindWindowChrome() {
    const minBtn = $("btn-win-min");
    const maxBtn = $("btn-win-max");
    const closeBtn = $("btn-win-close");

    if (minBtn) minBtn.addEventListener("click", () => backend && backend.windowMinimize());
    if (maxBtn) maxBtn.addEventListener("click", () => backend && backend.windowToggleMaximize());
    if (closeBtn) closeBtn.addEventListener("click", () => backend && backend.windowClose());

    document.querySelectorAll('[data-window-drag="true"]').forEach((zone) => {
      zone.addEventListener("dblclick", (e) => {
        if (e.button !== 0) return;
        if (e.target.closest("button, input, textarea, a, .command-bar, .win-controls")) return;
        backend && backend.windowToggleMaximize();
      });
      zone.addEventListener("mousedown", (e) => {
        if (e.button !== 0 || e.detail !== 1) return;
        if (e.target.closest("button, input, textarea, a, .command-bar, .win-controls")) return;
        if (backend && backend.windowStartDrag) {
          backend.windowStartDrag();
        }
      });
    });

    document.querySelectorAll(".resize-handle").forEach((handle) => {
      handle.addEventListener("mousedown", (e) => {
        const edge = handle.dataset.edge;
        if (e.button === 0 && edge && backend && backend.windowStartResize) {
          e.preventDefault();
          backend.windowStartResize(edge);
        }
      });
    });
  }

  function bindEvents() {
    bindWindowChrome();
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("btn-refresh").addEventListener("click", () => backend && backend.refreshStatus());
    $("btn-open-config").addEventListener("click", () => backend && backend.openLocalConfig());
    $("btn-open-root").addEventListener("click", () => backend && backend.openRootFolder());

    // 侧栏快捷点击
    $("side-proxy-btn").addEventListener("click", () => backend && backend.toggleProxy());
    $("side-focus-btn").addEventListener("click", () => backend && backend.toggleFocus($("focus-min-input").value));
    $("side-clip-btn").addEventListener("click", () => backend && backend.toggleWatcher("clipboard"));
    $("side-ss-btn").addEventListener("click", () => backend && backend.toggleWatcher("screenshot"));

    // Command Bar 随手记
    const noteInput = $("note-input");
    noteInput.addEventListener("input", () => {
      const val = noteInput.value;
      $("note-todo-badge").hidden = !val.trimStart().startsWith("/t");
      $("note-bar").classList.remove("has-error");
      if (!$("note-feedback").hidden && $("note-feedback").classList.contains("error")) {
        $("note-feedback").hidden = true;
      }
    });
    noteInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        backend && backend.submitNote(noteInput.value);
      }
    });
    $("btn-submit-note").addEventListener("click", () => backend && backend.submitNote(noteInput.value));
    $("btn-quick-popup").addEventListener("click", () => backend && backend.openQuickCapture());
    $("btn-note-target").addEventListener("click", () => backend && backend.openNoteFile());

    // 日常控制卡片
    $("toggle-clip").addEventListener("click", () => backend && backend.toggleWatcher("clipboard"));
    $("btn-purify-once").addEventListener("click", () => backend && backend.runPurifyOnce());
    $("toggle-ss").addEventListener("click", () => backend && backend.toggleWatcher("screenshot"));
    $("btn-ss-preview").addEventListener("click", () => backend && backend.runScreenshots(true));
    $("btn-ss-batch").addEventListener("click", () => backend && backend.runScreenshots(false));
    $("btn-ss-dir").addEventListener("click", () => backend && backend.openScreenshotsFolder());
    $("toggle-am").addEventListener("click", () => backend && backend.toggleAirMouse());
    $("btn-am-connect").addEventListener("click", () => openAirMouseModal(true));

    $("toggle-proxy").addEventListener("click", () => backend && backend.toggleProxy());
    $("toggle-focus").addEventListener("click", () => backend && backend.toggleFocus($("focus-min-input").value));
    $("focus-min-input").addEventListener("input", () => {
      $("focus-min-wrap").classList.remove("has-error");
    });
    $("focus-min-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        backend && backend.toggleFocus($("focus-min-input").value);
      }
    });
    $("btn-ahk").addEventListener("click", () => backend && backend.launchOrInstallAhk());

    $("btn-dl-dirs")?.addEventListener("click", openDownloadDirsModal);
    $("btn-dl-dry").addEventListener("click", () => backend && backend.runDownloads(true));
    $("btn-dl-run").addEventListener("click", () => backend && backend.runDownloads(false));
    $("toggle-task").addEventListener("click", () => backend && backend.toggleDownloadTask());

    $("btn-dl-default-open")?.addEventListener("click", () => {
      if (backend && cachedDownloadsConfig) {
        backend.openDownloadDir(cachedDownloadsConfig.defaultDir || "");
      }
    });
    $("toggle-dl-default")?.addEventListener("click", () => {
      if (!backend) return;
      const next = !(cachedDownloadsConfig ? Boolean(cachedDownloadsConfig.includeDefault) : true);
      backend.setIncludeDefaultDownloads(next, (resStr) => {
        const res = parsePayload(resStr);
        if (res && res.downloadsConfig) {
          cachedDownloadsConfig = res.downloadsConfig;
          renderDownloadsSummary(cachedDownloadsConfig);
          renderDownloadDirsModal();
        }
        if (res && res.message) {
          flashInline("dl-dir-feedback", res.message, false, 2000);
        }
      });
    });
    $("btn-dl-dir-browse")?.addEventListener("click", () => {
      if (!backend) return;
      backend.pickDownloadDir((folder) => {
        if (folder) {
          if ($("dl-dir-input")) $("dl-dir-input").value = folder;
          submitAddDownloadDir(folder);
        }
      });
    });
    $("btn-dl-dir-add")?.addEventListener("click", () => {
      submitAddDownloadDir($("dl-dir-input")?.value || "");
    });
    $("dl-dir-input")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submitAddDownloadDir($("dl-dir-input").value);
      }
    });
    $("dl-dirs-close-btn")?.addEventListener("click", closeDownloadDirsModal);
    $("dl-dirs-modal-backdrop")?.addEventListener("click", (e) => {
      if (e.target === $("dl-dirs-modal-backdrop")) closeDownloadDirsModal();
    });

    const portInput = $("port-input");
    portInput.addEventListener("input", () => {
      portInput.classList.remove("has-error");
      const hint = $("port-hint");
      hint.className = "row-desc port-hint";
      hint.textContent = "输入端口按 Enter 查询详情，终止前将二次确认";
    });
    portInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        backend && backend.inspectPort(portInput.value);
      }
    });
    $("btn-port-inspect").addEventListener("click", () => backend && backend.inspectPort(portInput.value));
    $("btn-port-kill").addEventListener("click", () => backend && backend.killPort(portInput.value));

    $("toggle-steam")?.addEventListener("click", () => {
      if (!backend || typeof backend.toggleSteamDirect !== "function") return;
      const curOn = cachedSteamDirect ? Boolean(cachedSteamDirect.enabled) : false;
      backend.toggleSteamDirect(!curOn);
    });
    $("btn-steam-detail")?.addEventListener("click", openSteamDirectModal);
    $("btn-steam-modal-toggle")?.addEventListener("click", () => {
      if (!backend || typeof backend.toggleSteamDirect !== "function") return;
      const curOn = cachedSteamDirect ? Boolean(cachedSteamDirect.enabled) : false;
      backend.toggleSteamDirect(!curOn);
    });
    $("btn-steam-sync")?.addEventListener("click", () => backend && backend.syncSteamDirectNodes && backend.syncSteamDirectNodes());
    $("btn-steam-verify")?.addEventListener("click", () => backend && backend.verifySteamDirect && backend.verifySteamDirect());
    $("btn-steam-toggle-yaml")?.addEventListener("click", () => {
      const box = $("steam-yaml-preview");
      if (!box) return;
      if (box.hidden && backend && typeof backend.getSteamDirectMihomoYaml === "function") {
        backend.getSteamDirectMihomoYaml((yamlText) => {
          box.textContent = yamlText || "";
          box.hidden = false;
          $("btn-steam-toggle-yaml").textContent = "收起 Mihomo 规则";
        });
      } else {
        box.hidden = true;
        $("btn-steam-toggle-yaml").textContent = "查看 Mihomo 永久直连规则";
      }
    });
    $("btn-steam-copy-yaml")?.addEventListener("click", () => {
      if (!backend || typeof backend.getSteamDirectMihomoYaml !== "function") return;
      backend.getSteamDirectMihomoYaml((yamlText) => {
        if (yamlText) {
          backend.copyText(yamlText);
          flashInline("steam-modal-feedback", "已复制 Clash / Mihomo 永久直连规则到剪贴板", false, 2400);
        }
      });
    });
    $("steam-modal-close")?.addEventListener("click", closeSteamDirectModal);
    $("steam-direct-modal-backdrop")?.addEventListener("click", (e) => {
      if (e.target === $("steam-direct-modal-backdrop")) closeSteamDirectModal();
    });

    // 系统集成视图
    $("toggle-ctx").addEventListener("click", () => backend && backend.toggleContextMenu());
    $("btn-install-ps").addEventListener("click", () => backend && backend.installPsProfile());
    $("btn-install-shortcuts").addEventListener("click", () => backend && backend.installDesktopShortcuts());
    $("btn-self-test").addEventListener("click", () => {
      setDrawerOpen(true);
      backend && backend.runSelfTests();
    });

    // 视图 2：剪贴板历史 & 开发者工具盒
    $("clip-search-input")?.addEventListener("input", () => renderClipHistory(cachedClipItems));
    $("btn-clip-pinned-only")?.addEventListener("click", (e) => {
      clipPinnedOnly = !clipPinnedOnly;
      e.currentTarget.setAttribute("aria-pressed", clipPinnedOnly ? "true" : "false");
      e.currentTarget.textContent = clipPinnedOnly ? "全部记录" : "仅看收藏";
      renderClipHistory(cachedClipItems);
    });
    $("btn-clip-clear-unpinned")?.addEventListener("click", () => backend && backend.clearUnpinnedHistory());
    document.querySelectorAll("#dev-mode-tabs .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => setDevTab(btn.dataset.devTab));
    });
    $("btn-dev-run-primary")?.addEventListener("click", () => runDevTool(false));
    $("btn-dev-run-secondary")?.addEventListener("click", () => runDevTool(true));
    $("btn-dev-from-clip")?.addEventListener("click", () => {
      backend && backend.readClipboardText((txt) => {
        if ($("dev-input")) $("dev-input").value = txt || "";
      });
    });
    $("btn-dev-copy")?.addEventListener("click", () => {
      const out = $("dev-output")?.value || "";
      if (out && backend) {
        backend.copyText(out);
        const btn = $("btn-dev-copy");
        btn.textContent = "已复制";
        setTimeout(() => { btn.textContent = "复制结果"; }, 1200);
      }
    });

    // 视图 3：取色器、离线 OCR & 本地图片百宝箱
    $("btn-launch-picker")?.addEventListener("click", () => backend && backend.launchColorPicker());
    document.querySelectorAll("[data-copy-color]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.copyColor;
        const val = currentColorObj[key] || btn.textContent;
        backend && backend.copyColorValue(val);
      });
    });
    $("btn-ocr-screen")?.addEventListener("click", () => {
      const lang = $("ocr-lang-select")?.value || "zh-Hans-CN";
      backend && backend.launchScreenOcr(lang);
    });
    $("btn-ocr-clip")?.addEventListener("click", () => {
      const lang = $("ocr-lang-select")?.value || "zh-Hans-CN";
      backend && backend.runClipboardOcr(lang);
    });
    $("btn-ocr-file")?.addEventListener("click", () => {
      const lang = $("ocr-lang-select")?.value || "zh-Hans-CN";
      backend && backend.pickAndRunImageOcr(lang);
    });
    $("btn-ocr-copy")?.addEventListener("click", () => {
      const txt = $("ocr-result-text")?.value || "";
      if (txt && backend) {
        backend.copyText(txt);
        const b = $("btn-ocr-copy");
        b.textContent = "已复制";
        setTimeout(() => { b.textContent = "复制结果"; }, 1200);
      }
    });
    $("btn-ocr-to-note")?.addEventListener("click", () => {
      const txt = ($("ocr-result-text")?.value || "").trim();
      if (txt && $("note-input")) {
        $("note-input").value = txt.replace(/\s*\n+\s*/g, " ");
        $("note-input").focus();
      }
    });
    $("btn-studio-files")?.addEventListener("click", () => {
      backend && backend.pickStudioFiles((jsonStr) => {
        const arr = parsePayload(jsonStr);
        if (Array.isArray(arr) && arr.length > 0) {
          studioSelectedPaths = arr;
          $("studio-selected-summary").textContent = `已选择 ${arr.length} 张图片 (${arr[0]})`;
        }
      });
    });
    $("btn-studio-folder")?.addEventListener("click", () => {
      backend && backend.pickStudioFolder((folder) => {
        if (folder) {
          studioSelectedPaths = [folder];
          $("studio-selected-summary").textContent = `已选目录: ${folder}`;
        }
      });
    });
    $("btn-studio-run")?.addEventListener("click", () => {
      if (!backend) return;
      backend.runImageStudio(JSON.stringify({
        paths: studioSelectedPaths,
        format: $("studio-format")?.value || "webp",
        maxWidth: Number($("studio-max-width")?.value || 0),
        quality: Number($("studio-quality")?.value || 88),
        stripExif: Boolean($("toggle-studio-exif")?.checked),
      }));
    });
    $("btn-studio-open-out")?.addEventListener("click", () => {
      if (studioLastOutDir && backend) backend.openFolderPath(studioLastOutDir);
    });

    // 视图 4：情景工作区 & 系统资源体检
    $("btn-new-profile-toggle")?.addEventListener("click", () => {
      const panel = $("profile-editor-panel");
      if (panel) panel.hidden = !panel.hidden;
    });
    $("btn-prof-cancel")?.addEventListener("click", () => {
      const panel = $("profile-editor-panel");
      if (panel) panel.hidden = true;
    });
    $("btn-prof-save")?.addEventListener("click", () => {
      if (!backend) return;
      const targetsRaw = ($("prof-targets")?.value || "").trim();
      backend.saveWorkflowProfile(JSON.stringify({
        id: $("prof-id")?.value || "",
        name: $("prof-name")?.value || "",
        desc: $("prof-desc")?.value || "",
        proxy: $("prof-proxy")?.value || "keep",
        focus_minutes: Number($("prof-focus")?.value || 0),
        clipboard_watcher: $("prof-clip")?.value || "keep",
        screenshot_watcher: $("prof-ss")?.value || "keep",
        launch_targets: targetsRaw ? targetsRaw.split(/\r?\n|;/).map((s) => s.trim()).filter(Boolean) : [],
      }));
      const panel = $("profile-editor-panel");
      if (panel) panel.hidden = true;
      if ($("prof-id")) $("prof-id").value = "";
      if ($("prof-name")) $("prof-name").value = "";
      if ($("prof-desc")) $("prof-desc").value = "";
      if ($("prof-targets")) $("prof-targets").value = "";
    });
    $("btn-metrics-refresh")?.addEventListener("click", () => backend && backend.refreshSystemMetrics());
    $("btn-disk-pick")?.addEventListener("click", () => {
      backend && backend.pickScanFolder((folder) => {
        if (folder && $("disk-scan-input")) $("disk-scan-input").value = folder;
      });
    });
    $("btn-disk-scan")?.addEventListener("click", () => {
      backend && backend.scanDiskSpace($("disk-scan-input")?.value || "", 10);
    });
    document.querySelectorAll("[data-scan-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.scanPreset;
        const map = {
          downloads: "%USERPROFILE%\\Downloads",
          documents: "%USERPROFILE%\\Documents",
          desktop: "%USERPROFILE%\\Desktop",
        };
        if ($("disk-scan-input") && map[key]) {
          $("disk-scan-input").value = map[key];
          backend && backend.scanDiskSpace(map[key], 10);
        }
      });
    });

    // 视图 6：快捷短语可视化编辑器
    $("btn-hs-save")?.addEventListener("click", () => {
      backend && backend.saveHotstring(
        $("hs-old-trigger")?.value || "",
        $("hs-trigger-input")?.value || "",
        $("hs-content-input")?.value || ""
      );
      if ($("hs-old-trigger")) $("hs-old-trigger").value = "";
      if ($("hs-trigger-input")) $("hs-trigger-input").value = "";
      if ($("hs-content-input")) $("hs-content-input").value = "";
    });
    $("btn-hs-reset")?.addEventListener("click", () => {
      if ($("hs-old-trigger")) $("hs-old-trigger").value = "";
      if ($("hs-trigger-input")) $("hs-trigger-input").value = "";
      if ($("hs-content-input")) $("hs-content-input").value = "";
    });

    // 底部输出抽屉
    $("btn-toggle-drawer").addEventListener("click", () => setDrawerOpen(!drawerOpen));
    $("btn-collapse-log").addEventListener("click", () => setDrawerOpen(false));
    $("btn-clear-log").addEventListener("click", () => {
      clearLogsUI();
      backend && backend.clearLogs();
    });
    $("btn-copy-log").addEventListener("click", () => {
      const text = logEntries.map((item) => item.text).join("\n").trim();
      const copyBtn = $("btn-copy-log");
      if (!text) {
        copyBtn.textContent = "暂无日志";
        setTimeout(() => { copyBtn.textContent = "复制"; }, 1200);
        return;
      }
      backend && backend.copyText(text);
      copyBtn.textContent = "已复制";
      setTimeout(() => { copyBtn.textContent = "复制"; }, 1200);
    });
    $("btn-abort").addEventListener("click", () => backend && backend.abortTasks());

    // 模态弹窗
    $("modal-cancel").addEventListener("click", () => closeModal(false));
    $("modal-confirm").addEventListener("click", () => closeModal(true));
    $("qr-mode-bt").addEventListener("click", () => {
      if (!backend) return;
      backend.setAirMouseMode("bluetooth");
      setTimeout(() => openAirMouseModal(false, true), 350);
    });
    $("qr-mode-dual").addEventListener("click", () => {
      if (!backend) return;
      backend.setAirMouseMode("dual");
      setTimeout(() => openAirMouseModal(false, true), 350);
    });
    $("qr-tab-pair").addEventListener("click", () => {
      activeQrTab = "pair";
      renderAirMouseModal();
    });
    $("qr-tab-setup").addEventListener("click", () => {
      activeQrTab = "setup";
      renderAirMouseModal();
    });
    $("qr-copy-url").addEventListener("click", () => {
      const urlText = $("qr-modal-url").textContent || "";
      if (backend && urlText) {
        if (typeof backend.copySensitiveText === "function") {
          backend.copySensitiveText(urlText);
        } else {
          backend.copyText(urlText);
        }
        $("qr-copy-url").textContent = "已复制";
        setTimeout(() => { $("qr-copy-url").textContent = "复制连接信息"; }, 1200);
      }
    });
    $("qr-close-btn").addEventListener("click", closeQrModal);

    // 全局快捷键
    document.addEventListener("keydown", (e) => {
      if ($("steam-direct-modal-backdrop")?.classList.contains("is-open")) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeSteamDirectModal();
        }
        return;
      }
      if ($("dl-dirs-modal-backdrop")?.classList.contains("is-open")) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeDownloadDirsModal();
        }
        return;
      }
      if ($("qr-modal-backdrop").classList.contains("is-open")) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeQrModal();
        }
        return;
      }
      if ($("modal-backdrop").classList.contains("is-open")) {
        if (e.key === "Escape") {
          e.preventDefault();
          closeModal(false);
        }
        return;
      }
      if (e.key === "F5") {
        e.preventDefault();
        backend && backend.refreshStatus();
        return;
      }
      if (e.ctrlKey && !e.altKey) {
        const key = e.key.toLowerCase();
        if (key === "k") {
          e.preventDefault();
          noteInput.focus();
          noteInput.select();
        } else if (["1", "2", "3", "4", "5", "6"].includes(key)) {
          e.preventDefault();
          switchTab(TAB_ORDER[Number(key) - 1]);
        } else if (key === "j") {
          e.preventDefault();
          setDrawerOpen(!drawerOpen);
        } else if (key === "l") {
          e.preventDefault();
          clearLogsUI();
          backend && backend.clearLogs();
        } else if (e.shiftKey && key === "p") {
          e.preventDefault();
          backend && backend.runPurifyOnce();
        }
      }
    });
  }

  window.__CBOX_PUSH__ = function (eventName, payload) {
    if (eventName === "stateChanged") applyState(payload);
    else if (eventName === "windowStateChanged") applyWindowState(payload);
    else if (eventName === "logAppended") appendLog(payload, { autoOpenOnImportant: true });
    else if (eventName === "logsCleared") clearLogsUI();
    else if (eventName === "busyChanged") applyBusy(payload);
    else if (eventName === "confirmRequested") openConfirmModal(payload);
    else if (eventName === "inlineFeedback") handleFeedback(payload);
    else if (eventName === "clipHistoryChanged") {
      const data = parsePayload(payload);
      if (data && Array.isArray(data.items)) {
        cachedClipItems = data.items;
        renderClipHistory(cachedClipItems);
      }
    } else if (eventName === "colorHistoryChanged") {
      const data = parsePayload(payload);
      if (data) renderColorState(data.current || null, data.items || []);
    } else if (eventName === "ocrResultReady") renderOcrResult(payload);
    else if (eventName === "studioResultReady") renderStudioResult(payload);
    else if (eventName === "sysMetricsUpdated") renderSysMetrics(payload);
    else if (eventName === "diskScanReady") renderDiskScan(payload);
    else if (eventName === "steamDirectChanged") applySteamDirectState(payload);
  };

  function initChannel() {
    if (typeof QWebChannel === "undefined" || typeof qt === "undefined" || !qt.webChannelTransport) {
      return;
    }
    new QWebChannel(qt.webChannelTransport, (channel) => {
      backend = channel.objects.backend;
      backend.getInitialState((jsonStr) => {
        applyState(jsonStr);
        if (typeof backend.refreshSteamDirect === "function") {
          backend.refreshSteamDirect();
        }
      });
    });
  }

  // 供自动化测试检查 DOM 几何、零裁剪及前端状态联动
  window.__CBOX_TEST__ = {
    isReady: () => Boolean(backend),
    getTab: () => currentTab,
    isDrawerOpen: () => drawerOpen,
    switchTab,
    setDrawerOpen,
    applyState,
    inspectLayout: () => {
      const ws = document.querySelector(".workspace");
      const overflowX =
        document.documentElement.scrollWidth > window.innerWidth + 1 ||
        (ws ? ws.scrollWidth > ws.clientWidth + 1 : false);
      const clipped = [];
      document.querySelectorAll(".btn, .nav-item, .card-title, .toggle").forEach((el) => {
        if (el.closest('[aria-hidden="true"]')) return;
        const rect = el.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          if (el.scrollWidth > el.clientWidth + 2) {
            clipped.push(`${el.id || el.textContent.trim()}: sw=${el.scrollWidth} > cw=${el.clientWidth}`);
          }
          if (rect.right > window.innerWidth - 2) {
            clipped.push(`${el.id || el.textContent.trim()}: right=${Math.round(rect.right)} > winW=${window.innerWidth}`);
          }
        }
      });
      const statusbarH = document.querySelector(".statusbar")?.getBoundingClientRect().height || 0;
      const sidebar = document.querySelector(".sidebar");
      const sidebarOverflowY = sidebar ? sidebar.scrollHeight > sidebar.clientHeight + 2 : false;
      return {
        overflowX,
        sidebarOverflowY,
        scrollWidth: document.documentElement.scrollWidth,
        wsScrollWidth: ws ? ws.scrollWidth : 0,
        wsClientWidth: ws ? ws.clientWidth : 0,
        innerWidth: window.innerWidth,
        statusbarH,
        clipped,
        drawerOpen,
        logCount: logEntries.length,
      };
    },
  };

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    bindNavHoverPill();
    bindGlassSpecularTracking();
    moveActivePill(currentTab, false);
    window.addEventListener("resize", () => moveActivePill(currentTab, false));
    focusCountdownTimer = setInterval(updateFocusTick, 1000);
    initChannel();
  });
})();
