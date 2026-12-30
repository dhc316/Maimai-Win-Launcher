(() => {
  const $ = (id) => document.getElementById(id);
  const BUILTIN_LOGOS = {
    prism_star: "/static/assets/logos/prism_star.svg",
    dx_rainbow: "/static/assets/logos/dx_rainbow.svg",
    cab_ring: "/static/assets/logos/cab_ring.svg",
    pastel_cloud: "/static/assets/logos/pastel_cloud.svg",
  };

  const state = {
    status: null,
    activeTab: "start",
    wasPanelOpen: false,
    lastServerPanelTab: null,
    windows: [],
    desktopShortcuts: [],
    monitors: [],
    serialPorts: [],
    editingGameId: null,
    editingAppId: null,
    iconVersion: Date.now(),
    toastTimer: null,
    confirmPower: { act: null, armedAt: 0, expiresAt: 0, timer: null, busy: false },
    draggingOpacity: false,
    draggingLedBrightness: false,
    hwTestActive: false,
    hwTestSeq: 0,
    hwActiveBySource: {},
    hwSeenZones: new Set(),
    hwSeenButtons: new Set(),
    hwKeyTimers: {},
    hwLogs: [],
    updateInfo: null,
    gamesSig: "",
    appsSig: "",
    shortcutsSig: "",
    winsSig: "",
    ws: null,
    wsTimer: null,
    wsGen: 0,
    wsRetry: 0,
    lastPanelNavByAction: {},
  };

  async function verifyImageUrl(url) {
    try {
      const res = await fetch(url, { method: "GET", cache: "no-store" });
      return res.ok;
    } catch (e) {
      return false;
    }
  }

  function resetPowerConfirm() {
    clearTimeout(state.confirmPower.timer);
    state.confirmPower.act = null;
    state.confirmPower.armedAt = 0;
    state.confirmPower.expiresAt = 0;
    state.confirmPower.timer = null;
    state.confirmPower.busy = false;
    if ($("btnRestart")) $("btnRestart").textContent = "重启";
    if ($("btnShutdown")) $("btnShutdown").textContent = "关机";
  }

  async function api(path, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 2500);
  }

  const TABS = ["start", "windows", "appearance", "settings", "hwtest"];
  const TAB_TOUCH_ZONES = {
    E8: "start",
    B8: "windows",
    B1: "appearance",
    B2: "settings",
    E1: "hwtest",
  };

  function renderHwTestButton() {
    const btn = $("btnHwTestToggle");
    if (!btn) return;
    btn.textContent = state.hwTestActive ? "退出测试模式" : "进入测试模式";
    btn.classList.toggle("orange", state.hwTestActive);
    btn.classList.toggle("primary", !state.hwTestActive);
  }

  async function setHardwareTestMode(enabled) {
    const next = !!enabled;
    const seq = ++state.hwTestSeq;
    state.hwTestActive = next;
    renderHwTestButton();
    try {
      const st = await api("/api/hardware-test/mode", "POST", { enabled: next });
      if (seq !== state.hwTestSeq) return;
      state.hwTestActive = !!st.hardware_test_active;
      renderHwTestButton();
    } catch (e) {
      if (seq !== state.hwTestSeq) return;
      state.hwTestActive = !next;
      renderHwTestButton();
      showToast(e.message || "切换硬件测试模式失败");
    }
  }

  function switchTab(tab, opts = {}) {
    const valid = TABS.includes(tab) ? tab : "start";
    const prev = state.activeTab;
    const changed = prev !== valid;
    if (changed) resetPowerConfirm();
    if (prev === "hwtest" && valid !== "hwtest" && state.hwTestActive) {
      setHardwareTestMode(false);
    }
    state.activeTab = valid;
    document.querySelectorAll(".nav-pill").forEach((b) => {
      const active = b.dataset.tab === valid;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${valid}`));
    const body = $("panelBody");
    if (body && (changed || opts.resetScroll === true)) body.scrollTop = 0;
    if (changed && opts.syncBackend !== false) {
      api("/api/panel/tab", "POST", { tab: valid }).catch(() => {});
    }
  }
  window.__setPanelTab = (tab) => switchTab(tab, { resetScroll: true, syncBackend: false });

  function flashSideNav(id) {
    const el = $(id);
    if (!el) return;
    el.classList.add("pressed");
    setTimeout(() => el.classList.remove("pressed"), 170);
  }

  function stepTab(delta) {
    const idx = TABS.indexOf(state.activeTab || "start");
    const next = TABS[(idx + delta + TABS.length) % TABS.length];
    flashSideNav(delta < 0 ? "btnPanelPrevTab" : "btnPanelNextTab");
    switchTab(next);
  }

  function isTypingInField() {
    const el = document.activeElement;
    if (!el) return false;
    const tag = el.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
  }

  function scrollPanelBy(deltaY) {
    const body = $("panelBody");
    if (body) body.scrollBy({ top: deltaY, behavior: "smooth" });
  }

  const ACT_ICONS = {
    edit: `<svg viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`,
    play: `<svg viewBox="0 0 24 24"><path d="M7 5.2v13.6a1 1 0 0 0 1.52.85l10.8-6.8a1 1 0 0 0 0-1.7L8.52 4.35A1 1 0 0 0 7 5.2Z"/></svg>`,
    trash: `<svg viewBox="0 0 24 24"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M6 6l1 14a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-14"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`,
  };

  function renderGamesList() {
    const q = ($("appSearch").value || "").trim().toLowerCase();
    const games = (state.status?.config?.games || []).filter(
      (g) => !q || (g.name || "").toLowerCase().includes(q) || (g.path || "").toLowerCase().includes(q)
    );
    const sig = JSON.stringify([q, games.map((g) => [g.id, g.name, g.tag, g.accent, g.path])]);
    if (sig === state.gamesSig) return;
    state.gamesSig = sig;
    const el = $("gamesList");
    if (!games.length) {
      el.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--text-muted);padding:10px;">暂无游戏，点击右上角「+ 添加游戏」选择任意 .exe/.bat</div>`;
      return;
    }
    el.innerHTML = games
      .map(
        (g) => `
        <div class="item-row">
          <div class="item-badge" style="background:${escapeHtml(g.accent || "#ff5e9c")}">${escapeHtml((g.tag || "G").slice(0, 2))}</div>
          <div class="item-meta">
            <div class="name">${escapeHtml(g.name)}</div>
            <div class="path" title="${escapeHtml(g.path || "未指定可执行文件")}">${escapeHtml(g.path || "点击改路径")}</div>
          </div>
          <button class="btn row-btn" data-edit-game="${escapeHtml(g.id)}" title="编辑游戏">${ACT_ICONS.edit}</button>
          <button class="btn orange row-btn play-icon" data-launch-game="${escapeHtml(g.id)}" title="启动游戏">${ACT_ICONS.play}</button>
          <button class="btn danger row-btn" data-del-game="${escapeHtml(g.id)}" title="删除游戏">${ACT_ICONS.trash}</button>
        </div>`
      )
      .join("");
  }

  function resolveAppIconUrl(a) {
    const raw = (a.icon_path || "").trim();
    if (raw.startsWith("preset:")) {
      const key = raw.slice("preset:".length);
      if (BUILTIN_LOGOS[key]) return BUILTIN_LOGOS[key];
    }
    return `/api/desktop-apps/${encodeURIComponent(a.id)}/icon?v=${state.iconVersion}`;
  }

  function renderPinnedApps() {
    const q = ($("appSearch").value || "").trim().toLowerCase();
    const apps = (state.status?.config?.desktop_apps || []).filter(
      (a) => !q || a.name.toLowerCase().includes(q) || a.path.toLowerCase().includes(q)
    );
    const sig = JSON.stringify([q, state.iconVersion, apps.map((a) => [a.id, a.name, a.path, a.icon_path, a.color, a.run_as_admin])]);
    if (sig === state.appsSig) return;
    state.appsSig = sig;
    const el = $("pinnedAppsList");
    if (!apps.length) {
      el.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--text-muted);padding:10px;">没有匹配的工具软件</div>`;
      return;
    }
    el.innerHTML = apps
      .map(
        (a) => `
        <div class="item-row">
          <div class="item-badge is-real-icon" data-fallback-letter="${escapeHtml(a.name.slice(0, 1))}" data-fallback-bg="${escapeHtml(a.color || "#1697f5")}">
            <img src="${resolveAppIconUrl(a)}" alt="${escapeHtml(a.name)}" />
          </div>
          <div class="item-meta">
            <div class="name">${escapeHtml(a.name)}${a.run_as_admin ? " · 管理员" : ""}</div>
            <div class="path" title="${escapeHtml(a.path)}">${escapeHtml(a.path)}</div>
          </div>
          <button class="btn row-btn" data-edit-app="${escapeHtml(a.id)}" title="编辑软件">${ACT_ICONS.edit}</button>
          <button class="btn primary row-btn play-icon" data-launch-app="${escapeHtml(a.id)}" title="打开软件">${ACT_ICONS.play}</button>
          <button class="btn danger row-btn" data-del-app="${escapeHtml(a.id)}" title="删除软件">${ACT_ICONS.trash}</button>
        </div>`
      )
      .join("");
    el.querySelectorAll(".item-badge img").forEach((img) => {
      img.addEventListener("error", () => {
        const box = img.parentElement;
        if (!box) return;
        box.classList.remove("is-real-icon");
        box.style.background = box.dataset.fallbackBg || "#1697f5";
        box.textContent = box.dataset.fallbackLetter || "A";
      }, { once: true });
    });
  }

  function renderDesktopShortcuts() {
    const q = ($("appSearch").value || "").trim().toLowerCase();
    const items = (state.desktopShortcuts || []).filter((s) => !q || s.name.toLowerCase().includes(q));
    const sig = JSON.stringify([q, items.slice(0, 48).map((s) => [s.name, s.path, s.ext, s.source])]);
    if (sig === state.shortcutsSig) return;
    state.shortcutsSig = sig;
    const el = $("desktopShortcutsGrid");
    if (!items.length) {
      el.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--text-muted);padding:12px;">未扫描到桌面快捷方式</div>`;
      return;
    }
    el.innerHTML = items
      .slice(0, 48)
      .map(
        (s) => `
        <button class="win-sc" data-sc-path="${escapeHtml(s.path)}" title="${escapeHtml(s.path)}">
          <span class="win-sc-name">${escapeHtml(s.name)}</span>
          <span class="win-sc-ext">${escapeHtml(s.ext)} · ${s.source === "public" ? "公共桌面" : "我的桌面"}</span>
        </button>`
      )
      .join("");
  }

  function renderWindows(wins) {
    state.windows = wins || [];
    const isDual = !!state.status?.is_dual_screen;
    const sig = JSON.stringify([isDual, state.windows.map((w) => [w.hwnd, w.title, w.process_name, w.zone, w.is_occluded, w.is_minimized, w.rect?.width, w.rect?.height])]);
    if (sig === state.winsSig) return;
    state.winsSig = sig;
    const el = $("winManagerList");
    if (!state.windows.length) {
      el.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:20px;">当前没有打开普通调试窗口</div>`;
      return;
    }
    el.innerHTML = state.windows
      .map((w) => {
        const cls = w.is_occluded ? "occ" : w.is_minimized ? "min" : "safe";
        const label = w.is_occluded ? "被遮挡" : w.is_minimized ? "最小化"
          : w.zone === "top" ? "上屏"
          : w.zone === "secondary_top" ? "2P上屏"
          : String(w.zone || "").startsWith("secondary_") ? "2P圆屏"
          : "圆屏安全";
        const secBtn = isDual
          ? `<button class="btn" style="height:28px;padding:0 8px;" data-wact="move" data-zone="secondary_circle_4_3" data-hwnd="${w.hwnd}">2P</button>`
          : "";
        return `
          <div class="win-item ${w.is_occluded ? "occluded" : ""}">
            <div style="min-width:0;flex:1;">
              <div style="display:flex;align-items:center;">
                <span class="zone-pill ${cls}">${label}</span>
                <strong style="font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(w.title || w.process_name)}</strong>
              </div>
              <div style="font-size:11px;color:var(--text-muted);font-family:var(--font-mono);margin-top:2px;">
                ${escapeHtml(w.process_name)} · ${w.rect.width}×${w.rect.height}
              </div>
            </div>
            <div style="display:flex;gap:4px;flex-shrink:0;">
              <button class="btn" style="height:28px;padding:0 8px;" data-wact="move" data-zone="circle_4_3" data-hwnd="${w.hwnd}">4:3</button>
              <button class="btn" style="height:28px;padding:0 8px;" data-wact="move" data-zone="circle_square" data-hwnd="${w.hwnd}">方</button>
              <button class="btn" style="height:28px;padding:0 8px;" data-wact="move" data-zone="top" data-hwnd="${w.hwnd}">上屏</button>
              ${secBtn}
              <button class="btn danger" style="height:28px;padding:0 8px;" data-wact="close" data-hwnd="${w.hwnd}">×</button>
            </div>
          </div>`;
      })
      .join("");
  }

  function renderStatus(st, syncForms = false) {
    if (!st) return;
    state.status = st;
    const cfg = st.config || {};
    const ap = cfg.appearance || {};
    document.documentElement.setAttribute("data-theme", ap.theme || "sky_light");

    document.querySelectorAll(".theme-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.themePick === (ap.theme || "sky_light"));
    });

    const curLogo = ap.center_logo || "prism_star";
    document.querySelectorAll(".logo-pick-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.logoPick === curLogo);
    });
    if ($("centerLogoDisplay")) {
      $("centerLogoDisplay").textContent = BUILTIN_LOGOS[curLogo]
        ? "当前使用内置舞萌 Logo（点击下方切换或选本地图片）"
        : `自定义图片：${curLogo}`;
    }

    $("wpPathDisplay").textContent = ap.wallpaper_path || "当前使用 DX 蓝天白云背景";
    const op = typeof ap.wallpaper_opacity === "number" ? ap.wallpaper_opacity : 0.4;
    if (!state.draggingOpacity) {
      $("rngWpOpacity").value = String(op);
      $("lblWpOpacity").textContent = `${Math.round(op * 100)}%`;
    }
    $("chkShowTopClock").checked = ap.show_top_clock !== false;

    renderGamesList();
    renderPinnedApps();

    const ts = st.touch_sensor || {};
    const statusEl = $("touchStatusText");
    if (statusEl) {
      if (!ts.enabled) statusEl.textContent = "串口触屏已关闭";
      else if (ts.released) statusEl.textContent = `已安全释放 ${ts.port || "COM"}（原因：${ts.release_reason || "游戏模式"}）`;
      else if (ts.connected) statusEl.textContent = `已连接 ${ts.port} (${ts.baudrate} bps) · 启动游戏前自动释放`;
      else statusEl.textContent = `等待连接 ${ts.port || "COM3"}${ts.last_error ? " · " + ts.last_error : ""}`;
    }

    const hi = st.hid_input || {};
    const hidStatusEl = $("hidStatusText");
    if (hidStatusEl) {
      const devs = Array.isArray(hi.connected_devices) ? hi.connected_devices : [];
      if (!hi.enabled) {
        hidStatusEl.textContent = "原生 USB HID 输入已关闭";
      } else if (hi.released) {
        hidStatusEl.textContent = `已安全释放 HID 句柄（原因：${hi.release_reason || "游戏模式"}）`;
      } else if (hi.connected && devs.length) {
        const names = devs.map((d) => `${d.name || d.profile}${d.player ? ` (${d.player}P)` : ""}`).join("、");
        hidStatusEl.textContent = `已连接：${names} · 启动游戏前自动释放`;
      } else {
        hidStatusEl.textContent = `等待热插拔检测 IO4 / Maimoller / ADX / NPro / PDX / FLTouch${hi.last_error ? " · " + hi.last_error : ""}`;
      }
    }

    const led = st.led_output || {};
    const ledStatusEl = $("ledStatusText");
    if (ledStatusEl) {
      const bks = Array.isArray(led.connected_backends) ? led.connected_backends : [];
      if (led.enabled === false || led.mode === "off") {
        ledStatusEl.textContent = "外圈 RGB 灯光联动已关闭";
      } else if (led.released) {
        ledStatusEl.textContent = `已熄灯并释放灯板（原因：${led.release_reason || "游戏模式"}）`;
      } else if (bks.length) {
        ledStatusEl.textContent = `已联动：${bks.join("、")} · 游戏启动前自动释放`;
      } else {
        ledStatusEl.textContent = `等待灯板连接（支持 Maimoller / NPro / 串口灯板）${led.last_error ? " · " + led.last_error : ""}`;
      }
    }

    if ($("appVersionText") && st.version) {
      $("appVersionText").textContent = `当前版本：v${st.version} · Maimai-Win-Launcher`;
    }
    if (typeof st.hardware_test_active === "boolean" && st.hardware_test_active !== state.hwTestActive) {
      state.hwTestActive = st.hardware_test_active;
      const btn = $("btnHwTestToggle");
      if (btn) {
        btn.textContent = state.hwTestActive ? "退出测试模式" : "进入测试模式";
        btn.classList.toggle("orange", state.hwTestActive);
        btn.classList.toggle("primary", !state.hwTestActive);
      }
    }

    const isDual = !!st.is_dual_screen;
    $("btnGatherSecCircle")?.classList.toggle("hidden", !isDual);
    $("btnGatherSecTop")?.classList.toggle("hidden", !isDual);

    if (syncForms) {
      $("setAutoGuard").checked = !!cfg.auto_guard_enabled;
      $("setWorkLock").checked = !!cfg.work_area_lock_enabled;
      $("setHideNativeTb").checked = cfg.hide_native_taskbar !== false;
      $("setAutoPlay").checked = !!cfg.auto_play_mode_on_sinmai;
      $("setAutostart").checked = !!st.autostart_enabled;
      if ($("setSwallowKeys")) $("setSwallowKeys").checked = cfg.cabinet_buttons?.swallow_keys !== false;
      if ($("setDisplayPreset")) $("setDisplayPreset").value = cfg.display_preset || "auto";
      if ($("setDualPrimarySide")) $("setDualPrimarySide").value = cfg.dual_primary_side || "left";
      $("setWorkZone").value = cfg.work_area_zone || "circle_4_3";
      $("setWhitelist").value = (cfg.whitelist_processes || []).join("\n");
      const tsc = cfg.touch_sensor || {};
      if ($("setTouchEnabled")) $("setTouchEnabled").checked = tsc.enabled !== false;
      if ($("setTouchBaud")) $("setTouchBaud").value = String(tsc.baudrate || 9600);
      renderSerialPorts(tsc.port || "COM3");
      const hic = cfg.hid_input || {};
      const hip = hic.profiles || {};
      if ($("setHidEnabled")) $("setHidEnabled").checked = hic.enabled !== false;
      if ($("setHidPlayer")) $("setHidPlayer").value = String(hic.player ?? 1);
      if ($("setHidSegaIo4")) $("setHidSegaIo4").checked = hip.sega_io4 !== false;
      if ($("setHidMaimoller")) $("setHidMaimoller").checked = hip.maimoller !== false;
      if ($("setHidAdx")) $("setHidAdx").checked = hip.adx_hid !== false;
      if ($("setHidNpro")) $("setHidNpro").checked = hip.npro_dx !== false;
      if ($("setHidNproWinusb")) $("setHidNproWinusb").checked = hip.npro_winusb !== false;
      if ($("setHidPdxTouch")) $("setHidPdxTouch").checked = hip.pdx_touch !== false;
      if ($("setHidFlTouch")) $("setHidFlTouch").checked = hip.fl_touch !== false;
      const ledc = cfg.led_output || {};
      if ($("setLedEnabled")) $("setLedEnabled").checked = ledc.enabled !== false;
      if ($("setLedMode")) $("setLedMode").value = ledc.mode || "prism_guide";
      if ($("setLedSerialBaud")) $("setLedSerialBaud").value = String(ledc.serial_baudrate || 115200);
      renderLedSerialPorts(ledc.serial_port || "");
      const lb = typeof ledc.brightness === "number" ? ledc.brightness : 0.75;
      if (!state.draggingLedBrightness && $("setLedBrightness")) {
        $("setLedBrightness").value = String(lb);
        if ($("lblLedBrightness")) $("lblLedBrightness").textContent = `${Math.round(lb * 100)}%`;
      }
      const hk = cfg.hotkeys || {};
      Object.keys(hk).forEach((k) => {
        const inp = $(`hk_${k}`);
        if (inp) inp.value = hk[k] || "";
      });
      if (state.monitors.length) {
        $("setMonitor").value = String(cfg.monitor_index ?? 0);
      }
    }
  }

  function clearGameForm() {
    state.editingGameId = null;
    $("gName").value = "";
    $("gTag").value = "DX";
    $("gColor").value = "#ff5e9c";
    $("gPath").value = "";
    $("gCover").value = "";
    $("gSubtitle").value = "";
    $("gWatch").value = "";
    if ($("gAdmin")) $("gAdmin").checked = false;
    $("btnSaveGame").textContent = "保存游戏";
  }

  function clearAppForm() {
    state.editingAppId = null;
    $("addName").value = "";
    $("addPath").value = "";
    $("addIconPath").value = "";
    $("addLogoPreset").value = "";
    $("addAdmin").checked = false;
    $("btnConfirmAddApp").textContent = "添加";
  }

  async function loadDesktopShortcuts() {
    try {
      const res = await api("/api/desktop-shortcuts");
      state.desktopShortcuts = res.shortcuts || [];
      renderDesktopShortcuts();
    } catch (e) {}
  }

  function renderSerialPorts(selectedPort, preserveCurrent = false) {
    const sel = $("setTouchPort");
    if (!sel) return;
    const picked = preserveCurrent ? (sel.value || "") : "";
    const cur = (picked || (selectedPort !== undefined ? selectedPort : sel.value) || "COM3").toUpperCase();
    const list = Array.from(new Set([...(state.serialPorts || []), cur, "COM3"].filter(Boolean)));
    sel.innerHTML = list
      .map((p) => {
        const found = (state.serialPorts || []).includes(p);
        return `<option value="${escapeHtml(p)}">${escapeHtml(p)}${found ? " (在线)" : ""}</option>`;
      })
      .join("");
    sel.value = cur;
  }

  function renderLedSerialPorts(selectedPort, preserveCurrent = false) {
    const sel = $("setLedSerialPort");
    if (!sel) return;
    const picked = preserveCurrent ? sel.value : null;
    const cur = (picked !== null ? picked : (selectedPort || "")).toUpperCase();
    const ports = Array.from(new Set([...(state.serialPorts || []), ...(cur ? [cur] : [])]));
    sel.innerHTML = `<option value="">不启用独立串口灯板</option>` + ports
      .map((p) => {
        const found = (state.serialPorts || []).includes(p);
        return `<option value="${escapeHtml(p)}">${escapeHtml(p)}${found ? " (在线)" : ""}</option>`;
      })
      .join("");
    sel.value = cur;
  }

  async function loadSerialPorts(preserveCurrent = false) {
    try {
      const res = await api("/api/serial-ports");
      state.serialPorts = res.ports || [];
      renderSerialPorts(state.status?.config?.touch_sensor?.port || "COM3", preserveCurrent);
      renderLedSerialPorts(state.status?.config?.led_output?.serial_port || "", preserveCurrent);
    } catch (e) {}
  }

  // Build crisp 1:1 34-zone + 8-outer-key interactive SVG hardware test diagram
  function initHardwareTesterSvg() {
    const svg = $("hwTestSvg");
    if (!svg) return;
    const cx = 180, cy = 180;
    const pt = (r, deg) => {
      const rad = (deg * Math.PI) / 180;
      return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
    };
    const sector = (r1, r2, a1, a2) => {
      const [x1, y1] = pt(r2, a1);
      const [x2, y2] = pt(r2, a2);
      const [x3, y3] = pt(r1, a2);
      const [x4, y4] = pt(r1, a1);
      return `M${x1.toFixed(1)},${y1.toFixed(1)} A${r2},${r2} 0 0,1 ${x2.toFixed(1)},${y2.toFixed(1)} L${x3.toFixed(1)},${y3.toFixed(1)} A${r1},${r1} 0 0,0 ${x4.toFixed(1)},${y4.toFixed(1)} Z`;
    };
    const parts = [];
    // Outer ring background circle
    parts.push(`<circle cx="${cx}" cy="${cy}" r="172" fill="#e8f1fd" stroke="#c2d6f0" stroke-width="2"/>`);
    parts.push(`<circle cx="${cx}" cy="${cy}" r="138" fill="#ffffff" stroke="#c7d8ee" stroke-width="2"/>`);

    // 8 Outer physical buttons (clockwise from 12:45: 1..8)
    for (let i = 0; i < 8; i++) {
      const mid = -67.5 + i * 45;
      const d = sector(142, 169, mid - 16, mid + 16);
      const [lx, ly] = pt(155.5, mid);
      parts.push(`<path class="hw-key" data-hw-btn="${i + 1}" d="${d}"/>`);
      parts.push(`<text class="hw-key-lbl" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}">${i + 1}</text>`);
    }

    // A1..A8 (outer touch sectors) & D1..D8 (between A sectors)
    for (let i = 0; i < 8; i++) {
      const aMid = -67.5 + i * 45;
      const [alx, aly] = pt(116, aMid);
      parts.push(`<path class="hw-zone" data-hw-zone="A${i + 1}" d="${sector(96, 134, aMid - 14.5, aMid + 14.5)}"/>`);
      parts.push(`<text class="hw-zone-lbl" x="${alx.toFixed(1)}" y="${aly.toFixed(1)}">A${i + 1}</text>`);

      const dMid = -90 + i * 45;
      const [dlx, dly] = pt(117, dMid);
      parts.push(`<path class="hw-zone" data-hw-zone="D${i + 1}" d="${sector(100, 134, dMid - 6.8, dMid + 6.8)}"/>`);
      parts.push(`<text class="hw-zone-lbl" style="font-size:9px;" x="${dlx.toFixed(1)}" y="${dly.toFixed(1)}">D${i + 1}</text>`);
    }

    // E1..E8 (between A/D and B ring)
    for (let i = 0; i < 8; i++) {
      const eMid = -90 + i * 45;
      const [ex, ey] = pt(84, eMid);
      const r = 13;
      const pts = `${ex},${ey - r} ${ex + r},${ey} ${ex},${ey + r} ${ex - r},${ey}`;
      parts.push(`<polygon class="hw-zone" data-hw-zone="E${i + 1}" points="${pts}"/>`);
      parts.push(`<text class="hw-zone-lbl" style="font-size:9px;" x="${ex.toFixed(1)}" y="${ey.toFixed(1)}">E${i + 1}</text>`);
    }

    // B1..B8 (inner ring around C)
    for (let i = 0; i < 8; i++) {
      const bMid = -67.5 + i * 45;
      const [blx, bly] = pt(63, bMid);
      parts.push(`<path class="hw-zone" data-hw-zone="B${i + 1}" d="${sector(44, 82, bMid - 15, bMid + 15)}"/>`);
      parts.push(`<text class="hw-zone-lbl" x="${blx.toFixed(1)}" y="${bly.toFixed(1)}">B${i + 1}</text>`);
    }

    // Center C1 (right half) & C2 (left half)
    parts.push(`<path class="hw-zone" data-hw-zone="C1" d="M181,143 A37,37 0 0,1 181,217 Z"/>`);
    parts.push(`<text class="hw-zone-lbl" x="197" y="180">C1</text>`);
    parts.push(`<path class="hw-zone" data-hw-zone="C2" d="M179,217 A37,37 0 0,1 179,143 Z"/>`);
    parts.push(`<text class="hw-zone-lbl" x="163" y="180">C2</text>`);

    svg.innerHTML = parts.join("");
  }

  function updateHwTestCounter() {
    const el = $("hwTestCounter");
    if (el) el.textContent = `已测分区：${state.hwSeenZones.size} / 34 · 已测外键：${state.hwSeenButtons.size} / 8`;
  }

  function appendHwLog(summary, source) {
    const srcName = source || "unknown";
    if ($("hwLastSource")) $("hwLastSource").textContent = srcName;
    const now = new Date();
    const ts = `${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}:${String(now.getSeconds()).padStart(2, "0")}`;
    state.hwLogs.unshift({ summary, srcName, ts });
    if (state.hwLogs.length > 10) state.hwLogs.pop();
    const box = $("hwTestLog");
    if (!box) return;
    box.innerHTML = state.hwLogs
      .map((r) => `<div class="hw-log-row"><span><strong>${escapeHtml(r.summary)}</strong></span><span><span class="hw-src-tag">${escapeHtml(r.srcName)}</span> ${r.ts}</span></div>`)
      .join("");
  }

  function handleHwTestEvent(msg) {
    const svg = $("hwTestSvg");
    if (!svg) return;
    const source = msg.source || "unknown";
    if (msg.kind === "button") {
      const btnNum = Number(msg.button || 0);
      if (btnNum >= 1 && btnNum <= 8) {
        state.hwSeenButtons.add(btnNum);
        const el = svg.querySelector(`[data-hw-btn="${btnNum}"]`);
        if (el) {
          el.classList.add("seen", "active");
          clearTimeout(state.hwKeyTimers[btnNum]);
          state.hwKeyTimers[btnNum] = setTimeout(() => el.classList.remove("active"), 260);
        }
        appendHwLog(`${btnNum} 号键按下`, source);
      } else {
        appendHwLog(`系统键 (${msg.action || msg.key || "?"})`, source);
      }
      updateHwTestCounter();
      return;
    }
    if (msg.kind === "touch") {
      const active = new Set(Array.isArray(msg.active) ? msg.active : []);
      const pressed = Array.isArray(msg.pressed) ? msg.pressed : [];
      state.hwActiveBySource[source] = active;
      const mergedActive = new Set();
      Object.values(state.hwActiveBySource).forEach((set) => set.forEach((z) => mergedActive.add(z)));
      pressed.forEach((z) => state.hwSeenZones.add(z));
      svg.querySelectorAll("[data-hw-zone]").forEach((el) => {
        const z = el.dataset.hwZone;
        if (state.hwSeenZones.has(z)) el.classList.add("seen");
        el.classList.toggle("active", mergedActive.has(z));
      });
      if (pressed.length) appendHwLog(`触屏 ${pressed.join(", ")}`, source);
      updateHwTestCounter();
    }
  }

  async function loadMonitors() {
    try {
      const res = await api("/api/monitors");
      state.monitors = res.monitors || [];
      $("setMonitor").innerHTML = state.monitors
        .map((m) => `<option value="${m.index}">#${m.index} ${m.width}×${m.height}${m.is_primary ? " (主屏)" : ""}</option>`)
        .join("");
      $("setMonitor").value = String(res.selected_index ?? 0);
    } catch (e) {}
  }

  function bind() {
    document.querySelectorAll(".nav-pill").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $("btnPanelPrevTab")?.addEventListener("click", () => stepTab(-1));
    $("btnPanelNextTab")?.addEventListener("click", () => stepTab(1));

    $("btnClosePanel").addEventListener("click", () => {
      resetPowerConfirm();
      api("/api/panel/close", "POST");
    });
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        resetPowerConfirm();
        api("/api/panel/close", "POST");
      }
    });

    $("appSearch").addEventListener("input", () => {
      renderGamesList();
      renderPinnedApps();
      renderDesktopShortcuts();
    });

    // Games CRUD
    $("btnToggleAddGame").addEventListener("click", () => {
      clearGameForm();
      $("addGameForm").classList.toggle("hidden");
    });

    $("btnBrowseGameExe").addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择游戏可执行文件 (.exe / .bat / .cmd / .lnk)",
        file_types: ["Executable (*.exe;*.bat;*.cmd;*.lnk)", "All files (*.*)"],
      });
      if (res.path) {
        $("gPath").value = res.path;
        const fname = res.path.split(/[\\/]/).pop() || "";
        if (!$("gName").value.trim()) {
          $("gName").value = fname.replace(/\.[^.]+$/, "");
        }
        if (fname.toLowerCase().endsWith(".exe") && !$("gWatch").value.trim()) {
          $("gWatch").value = fname;
        }
      }
    });

    $("btnBrowseGameCover").addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择游戏封面图（建议正方形）",
        file_types: ["Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp)", "All files (*.*)"],
      });
      if (res.path) $("gCover").value = res.path;
    });

    $("btnSaveGame").addEventListener("click", async () => {
      const payload = {
        name: $("gName").value.trim(),
        tag: $("gTag").value.trim() || "GAME",
        accent: $("gColor").value,
        path: $("gPath").value.trim(),
        cover_path: $("gCover").value.trim(),
        subtitle: $("gSubtitle").value.trim(),
        watch_process: $("gWatch").value.trim(),
        run_as_admin: !!($("gAdmin") && $("gAdmin").checked),
      };
      if (!payload.name || !payload.path) return showToast("请填写游戏名称并选择可执行文件");
      try {
        if (state.editingGameId) {
          await api(`/api/games/${encodeURIComponent(state.editingGameId)}`, "PUT", payload);
          showToast(`已更新游戏：${payload.name}`);
        } else {
          await api("/api/games", "POST", payload);
          showToast(`已添加游戏：${payload.name}`);
        }
        clearGameForm();
        $("addGameForm").classList.add("hidden");
        const st = await api("/api/status");
        renderStatus(st, false);
      } catch (e) {
        showToast(e.message);
      }
    });

    $("gamesList").addEventListener("click", async (ev) => {
      const edit = ev.target.closest("[data-edit-game]");
      const launch = ev.target.closest("[data-launch-game]");
      const del = ev.target.closest("[data-del-game]");
      if (edit) {
        const g = (state.status?.config?.games || []).find((x) => x.id === edit.dataset.editGame);
        if (!g) return;
        state.editingGameId = g.id;
        $("gName").value = g.name || "";
        $("gTag").value = g.tag || "GAME";
        $("gColor").value = g.accent || "#ff5e9c";
        $("gPath").value = g.path || "";
        $("gCover").value = g.cover_path || "";
        $("gSubtitle").value = g.subtitle || "";
        $("gWatch").value = g.watch_process || "";
        if ($("gAdmin")) $("gAdmin").checked = !!g.run_as_admin;
        $("btnSaveGame").textContent = "更新游戏";
        $("addGameForm").classList.remove("hidden");
      } else if (launch) {
        try {
          await api(`/api/games/${encodeURIComponent(launch.dataset.launchGame)}/launch`, "POST");
        } catch (e) {
          showToast(e.message);
        }
      } else if (del) {
        await api(`/api/games/${encodeURIComponent(del.dataset.delGame)}`, "DELETE");
        const st = await api("/api/status");
        renderStatus(st, false);
        showToast("已删除游戏");
      }
    });

    // Pinned tool apps CRUD
    $("btnImportDesktopApps")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/desktop-apps/import-desktop", "POST", { replace: false });
        state.iconVersion = Date.now();
        const st = await api("/api/status");
        renderStatus(st, false);
        showToast(`已从桌面导入（当前主页共 ${(res.apps || []).length} 个软件）`);
      } catch (e) {
        showToast(e.message || "扫描桌面失败");
      }
    });

    $("btnToggleAddForm").addEventListener("click", () => {
      clearAppForm();
      $("addAppForm").classList.toggle("hidden");
    });

    $("btnBrowseApp").addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择工具软件或脚本",
        file_types: ["Executable (*.exe;*.bat;*.cmd;*.lnk)", "All files (*.*)"],
      });
      if (res.path) {
        $("addPath").value = res.path;
        if (!$("addName").value.trim()) {
          const base = res.path.split(/[\\/]/).pop() || "";
          $("addName").value = base.replace(/\.[^.]+$/, "");
        }
      }
    });

    $("btnBrowseAppIcon").addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择自定义软件图标图片",
        file_types: ["Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.ico;*.svg)", "All files (*.*)"],
      });
      if (res.path) {
        $("addIconPath").value = res.path;
        $("addLogoPreset").value = "";
      }
    });

    $("addLogoPreset").addEventListener("change", () => {
      if ($("addLogoPreset").value) {
        $("addIconPath").value = $("addLogoPreset").value;
      } else if ($("addIconPath").value.startsWith("preset:")) {
        $("addIconPath").value = "";
      }
    });

    $("btnConfirmAddApp").addEventListener("click", async () => {
      const name = $("addName").value.trim();
      const path = $("addPath").value.trim();
      const icon_path = ($("addIconPath").value.trim() || $("addLogoPreset").value || "");
      const run_as_admin = !!$("addAdmin").checked;
      if (!name || !path) return showToast("请填写软件名称和路径");
      try {
        if (state.editingAppId) {
          await api(`/api/desktop-apps/${encodeURIComponent(state.editingAppId)}`, "PUT", {
            name,
            path,
            icon_path,
            run_as_admin,
          });
          showToast(`已更新软件：${name}`);
        } else {
          await api("/api/desktop-apps", "POST", {
            name,
            path,
            icon: "app",
            icon_path,
            run_as_admin,
          });
          showToast(`已添加到主页：${name}`);
        }
        state.iconVersion = Date.now();
        clearAppForm();
        $("addAppForm").classList.add("hidden");
        const st = await api("/api/status");
        renderStatus(st, false);
      } catch (e) {
        showToast(e.message);
      }
    });

    $("pinnedAppsList").addEventListener("click", async (ev) => {
      const edit = ev.target.closest("[data-edit-app]");
      const launch = ev.target.closest("[data-launch-app]");
      const del = ev.target.closest("[data-del-app]");
      if (edit) {
        const a = (state.status?.config?.desktop_apps || []).find((x) => x.id === edit.dataset.editApp);
        if (!a) return;
        state.editingAppId = a.id;
        $("addName").value = a.name || "";
        $("addPath").value = a.path || "";
        $("addIconPath").value = a.icon_path || "";
        $("addLogoPreset").value = (a.icon_path || "").startsWith("preset:") ? a.icon_path : "";
        $("addAdmin").checked = !!a.run_as_admin;
        $("btnConfirmAddApp").textContent = "更新软件";
        $("addAppForm").classList.remove("hidden");
      } else if (launch) {
        try {
          await api(`/api/desktop-apps/${encodeURIComponent(launch.dataset.launchApp)}/launch`, "POST");
        } catch (e) {
          showToast(e.message);
        }
      } else if (del) {
        await api(`/api/desktop-apps/${encodeURIComponent(del.dataset.delApp)}`, "DELETE");
        state.iconVersion = Date.now();
        const st = await api("/api/status");
        renderStatus(st, false);
        showToast("已移除软件");
      }
    });

    $("desktopShortcutsGrid").addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-sc-path]");
      if (!btn) return;
      try {
        await api("/api/launch/shortcut", "POST", { path: btn.dataset.scPath });
        await api("/api/panel/close", "POST");
      } catch (e) {
        showToast(e.message);
      }
    });

    $("btnReloadDesktopSc").addEventListener("click", loadDesktopShortcuts);

    document.querySelectorAll("[data-tool]").forEach((b) => {
      b.addEventListener("click", async () => {
        await api("/api/system/tool", "POST", { tool: b.dataset.tool });
        await api("/api/panel/close", "POST");
      });
    });

    // Power (atomic per-action confirmation state machine)
    $("btnLock").addEventListener("click", async () => {
      resetPowerConfirm();
      try {
        await api("/api/system/power", "POST", { action: "lock", confirm: true });
      } catch (e) {
        showToast(e.message || "锁屏失败");
      }
    });
    const confirmPower = async (act, btn, label) => {
      if (state.confirmPower.busy) return;
      const now = performance.now();
      if (state.confirmPower.act !== act || now > state.confirmPower.expiresAt) {
        resetPowerConfirm();
        state.confirmPower.act = act;
        state.confirmPower.armedAt = now;
        state.confirmPower.expiresAt = now + 4000;
        btn.textContent = `确认${label}?`;
        state.confirmPower.timer = setTimeout(resetPowerConfirm, 4000);
        return;
      }
      if (now - state.confirmPower.armedAt < 450) return;
      resetPowerConfirm();
      state.confirmPower.busy = true;
      try {
        await api("/api/system/power", "POST", { action: act, confirm: true });
      } catch (e) {
        showToast(e.message || `${label}指令执行失败`);
      } finally {
        state.confirmPower.busy = false;
      }
    };
    window.addEventListener("blur", resetPowerConfirm);
    $("btnRestart").addEventListener("click", () => confirmPower("restart", $("btnRestart"), "重启"));
    $("btnShutdown").addEventListener("click", () => confirmPower("shutdown", $("btnShutdown"), "关机"));
    $("btnQuit").addEventListener("click", () => {
      resetPowerConfirm();
      api("/api/app/quit", "POST");
    });

    // Windows manager
    $("btnEmergency").addEventListener("click", async () => {
      try {
        await api("/api/actions/emergency-recover", "POST");
        const st = await api("/api/status");
        renderStatus(st, true);
        showToast("已恢复原生任务栏与桌面工作区");
      } catch (e) {
        showToast(e.message || "紧急恢复失败");
      }
    });
    $("btnGatherCircle").addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "circle_4_3", tile: false, only_occluded: false }));
    $("btnGatherSq").addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "circle_square", tile: false, only_occluded: false }));
    $("btnGatherWide").addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "circle_wide", tile: false, only_occluded: false }));
    $("btnGatherTop").addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "top", tile: false, only_occluded: false }));
    $("btnTileTop").addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "top", tile: true, only_occluded: false }));
    $("btnGatherSecCircle")?.addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "secondary_circle_4_3", tile: false, only_occluded: false }));
    $("btnGatherSecTop")?.addEventListener("click", () => api("/api/actions/gather", "POST", { zone: "secondary_top", tile: false, only_occluded: false }));
    $("btnPanelShowDesktop").addEventListener("click", async () => {
      await api("/api/actions/show-desktop", "POST");
      await api("/api/panel/close", "POST");
    });
    $("btnRefreshWin").addEventListener("click", async () => {
      const r = await api("/api/windows");
      renderWindows(r.windows);
    });
    $("winManagerList").addEventListener("click", async (ev) => {
      const b = ev.target.closest("[data-wact]");
      if (!b) return;
      const hwnd = Number(b.dataset.hwnd);
      if (b.dataset.wact === "move") {
        await api(`/api/windows/${hwnd}/move`, "POST", { zone: b.dataset.zone, activate: true });
        await api("/api/panel/close", "POST");
      } else if (b.dataset.wact === "close") {
        await api(`/api/windows/${hwnd}/close`, "POST");
        const r = await api("/api/windows");
        renderWindows(r.windows);
      }
    });

    // Appearance
    document.querySelectorAll(".theme-card").forEach((c) => {
      c.addEventListener("click", async () => {
        const st = await api("/api/config", "PUT", { appearance: { theme: c.dataset.themePick } });
        renderStatus(st, false);
        showToast("已切换主题风格");
      });
    });

    document.querySelectorAll(".logo-pick-card").forEach((c) => {
      c.addEventListener("click", async () => {
        const st = await api("/api/config", "PUT", { appearance: { center_logo: c.dataset.logoPick } });
        renderStatus(st, false);
        showToast("已切换主页中心图标");
      });
    });

    $("btnPickCenterLogo")?.addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择主页中心图标图片",
        file_types: ["Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.ico;*.svg)", "All files (*.*)"],
      });
      if (res.path) {
        try {
          const st = await api("/api/config", "PUT", { appearance: { center_logo: res.path } });
          renderStatus(st, false);
          const ok = await verifyImageUrl(`/api/center-logo?t=${Date.now()}`);
          showToast(ok ? "已应用自定义中心图标" : "路径已保存，但图片校验未通过（格式或尺寸不符）");
        } catch (e) {
          showToast(e.message || "应用中心图标失败");
        }
      }
    });

    $("btnPickWallpaper").addEventListener("click", async () => {
      const res = await api("/api/dialog/pick-file", "POST", {
        title: "选择自定义桌面壁纸图片",
        file_types: ["Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp)", "All files (*.*)"],
      });
      if (res.path) {
        try {
          const st = await api("/api/config", "PUT", { appearance: { wallpaper_path: res.path } });
          renderStatus(st, false);
          const ok = await verifyImageUrl(`/api/wallpaper?t=${Date.now()}`);
          showToast(ok ? "已应用自定义壁纸" : "路径已保存，但图片校验未通过（格式或尺寸不符）");
        } catch (e) {
          showToast(e.message || "应用壁纸失败");
        }
      }
    });

    $("btnClearWallpaper").addEventListener("click", async () => {
      const st = await api("/api/config", "PUT", { appearance: { wallpaper_path: "" } });
      renderStatus(st, false);
      showToast("已恢复 DX 蓝天白云背景");
    });

    $("rngWpOpacity").addEventListener("pointerdown", () => { state.draggingOpacity = true; });
    $("rngWpOpacity").addEventListener("input", () => {
      const val = Number($("rngWpOpacity").value);
      $("lblWpOpacity").textContent = `${Math.round(val * 100)}%`;
    });
    $("rngWpOpacity").addEventListener("change", async () => {
      state.draggingOpacity = false;
      const val = Number($("rngWpOpacity").value);
      $("lblWpOpacity").textContent = `${Math.round(val * 100)}%`;
      try {
        const st = await api("/api/config", "PUT", { appearance: { wallpaper_opacity: val } });
        renderStatus(st, false);
      } catch (e) {
        showToast(e.message || "保存透明度失败");
      }
    });
    window.addEventListener("pointerup", () => { state.draggingOpacity = false; });

    $("chkShowTopClock").addEventListener("change", async () => {
      const st = await api("/api/config", "PUT", { appearance: { show_top_clock: $("chkShowTopClock").checked } });
      renderStatus(st, false);
    });

    // Settings
    $("btnStartPractice")?.addEventListener("click", async () => {
      try {
        await api("/api/onboarding/practice", "POST");
      } catch (e) {
        showToast(e.message || "启动实操引导失败");
      }
    });

    $("btnReplayOnboarding")?.addEventListener("click", async () => {
      try {
        await api("/api/config", "PUT", { onboarding_completed: false });
        await api("/api/panel/close", "POST");
      } catch (e) {
        showToast(e.message);
      }
    });

    $("btnOpenCalib").addEventListener("click", async () => {
      await api("/api/panel/close", "POST");
      await api("/api/calibration/open", "POST");
    });

    $("btnScrollUp")?.addEventListener("click", () => scrollPanelBy(-220));
    $("btnScrollDown")?.addEventListener("click", () => scrollPanelBy(220));

    // Smooth touch/pointer drag-to-scroll inside panel body
    const bodyEl = $("panelBody");
    if (bodyEl) {
      let dragY = null;
      let startTop = 0;
      bodyEl.addEventListener("pointerdown", (ev) => {
        if (ev.target.closest("button, input, select, textarea, label")) return;
        dragY = ev.clientY;
        startTop = bodyEl.scrollTop;
      });
      bodyEl.addEventListener("pointermove", (ev) => {
        if (dragY === null) return;
        bodyEl.scrollTop = startTop - (ev.clientY - dragY);
      });
      const endDrag = () => { dragY = null; };
      bodyEl.addEventListener("pointerup", endDrag);
      bodyEl.addEventListener("pointercancel", endDrag);
    }

    $("setAutostart").addEventListener("change", async () => {
      const desired = $("setAutostart").checked;
      try {
        const res = await api("/api/autostart", "POST", { enabled: desired });
        $("setAutostart").checked = !!res.enabled;
        showToast(res.enabled ? "已开启开机自启动" : "已关闭开机自启动");
      } catch (e) {
        $("setAutostart").checked = !desired;
        showToast(e.message || "修改开机自启动失败");
      }
    });

    $("btnRefreshPorts")?.addEventListener("click", async () => {
      await loadSerialPorts(true);
      showToast(`已扫描到 ${state.serialPorts.length} 个串口`);
    });

    $("btnScanHid")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/hid-devices");
        const devs = res.devices || [];
        const box = $("hidDevicesList");
        if (box) {
          box.textContent = devs.length
            ? "已检测到：" + devs.map((d) => `${d.name || d.profile} (${d.vid}:${d.pid}${d.player ? ` · ${d.player}P` : ""})`).join("  |  ")
            : "当前未检测到已连接的 IO4 / Maimoller / ADX / NPro / PDX / FLTouch 设备";
        }
        showToast(devs.length ? `已检测到 ${devs.length} 个 USB 机台设备` : "未检测到受支持的 HID / WinUSB 设备");
      } catch (e) {
        showToast(e.message || "扫描 HID 设备失败");
      }
    });

    $("setLedBrightness")?.addEventListener("pointerdown", () => { state.draggingLedBrightness = true; });
    $("setLedBrightness")?.addEventListener("input", () => {
      const val = Number($("setLedBrightness").value);
      if ($("lblLedBrightness")) $("lblLedBrightness").textContent = `${Math.round(val * 100)}%`;
    });
    window.addEventListener("pointerup", () => { state.draggingLedBrightness = false; });

    $("btnCheckUpdate")?.addEventListener("click", async () => {
      const btn = $("btnCheckUpdate");
      const box = $("updateInfoBox");
      const applyBtn = $("btnApplyUpdate");
      btn.disabled = true;
      btn.textContent = "检查中...";
      try {
        const info = await api("/api/update/check");
        state.updateInfo = info;
        if (box) {
          box.classList.remove("hidden");
          if (info.has_update) {
            box.innerHTML = `<strong>发现新版本 v${escapeHtml(info.latest_version)}</strong>（当前 v${escapeHtml(info.current_version)}）<br/>SHA256: <code style="font-size:11px;">${escapeHtml(info.sha256 || "未提供")}</code>`;
          } else {
            box.innerHTML = `当前已是最新版本（<strong>v${escapeHtml(info.current_version)}</strong>）`;
          }
        }
        if (applyBtn) {
          applyBtn.classList.toggle("hidden", !(info.has_update && info.can_self_update));
        }
        showToast(info.has_update ? `发现新版本 v${info.latest_version}` : "当前已是最新版本");
      } catch (e) {
        showToast(e.message || "检查更新失败");
      } finally {
        btn.disabled = false;
        btn.textContent = "检查更新";
      }
    });

    $("btnApplyUpdate")?.addEventListener("click", async () => {
      const btn = $("btnApplyUpdate");
      btn.disabled = true;
      btn.textContent = "下载校验中...";
      try {
        await api("/api/update/apply", "POST", { confirm: true });
        showToast("校验通过，正在自动替换并重启...");
      } catch (e) {
        showToast(e.message || "自动更新失败");
        btn.disabled = false;
        btn.textContent = "下载并更新";
      }
    });

    $("btnHwTestToggle")?.addEventListener("click", () => {
      setHardwareTestMode(!state.hwTestActive);
    });

    $("btnHwTestClear")?.addEventListener("click", () => {
      state.hwActiveBySource = {};
      state.hwSeenZones.clear();
      state.hwSeenButtons.clear();
      state.hwLogs = [];
      const svg = $("hwTestSvg");
      if (svg) svg.querySelectorAll(".seen, .active").forEach((el) => el.classList.remove("seen", "active"));
      if ($("hwTestLog")) $("hwTestLog").innerHTML = `<div class="hw-log-row"><span>记录已清空，等待输入信号...</span></div>`;
      if ($("hwLastSource")) $("hwLastSource").textContent = "待机";
      updateHwTestCounter();
    });

    document.querySelectorAll("[data-led-test]").forEach((b) => {
      b.addEventListener("click", async () => {
        try {
          await api("/api/led/test", "POST", { effect: b.dataset.ledTest });
          showToast(`已发送试灯指令：${b.textContent}`);
        } catch (e) {
          showToast(e.message || "试灯指令发送失败");
        }
      });
    });

    $("btnSaveAllSettings").addEventListener("click", async () => {
      const wl = $("setWhitelist").value
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const wz = $("setWorkZone").value;
      try {
        const st = await api("/api/config", "PUT", {
          monitor_index: Number($("setMonitor").value || 0),
          display_preset: $("setDisplayPreset") ? $("setDisplayPreset").value : "auto",
          dual_primary_side: $("setDualPrimarySide") ? $("setDualPrimarySide").value : "left",
          work_area_zone: wz,
          default_target_zone: wz,
          auto_guard_enabled: $("setAutoGuard").checked,
          work_area_lock_enabled: $("setWorkLock").checked,
          hide_native_taskbar: $("setHideNativeTb").checked,
          auto_play_mode_on_sinmai: $("setAutoPlay").checked,
          whitelist_processes: wl,
          cabinet_buttons: {
            swallow_keys: $("setSwallowKeys") ? $("setSwallowKeys").checked : true,
          },
          touch_sensor: {
            enabled: $("setTouchEnabled") ? $("setTouchEnabled").checked : true,
            port: $("setTouchPort") ? $("setTouchPort").value : "COM3",
            baudrate: Number($("setTouchBaud") ? $("setTouchBaud").value : 9600),
          },
          hid_input: {
            enabled: $("setHidEnabled") ? $("setHidEnabled").checked : true,
            player: Number($("setHidPlayer") ? $("setHidPlayer").value : 1),
            profiles: {
              sega_io4: $("setHidSegaIo4") ? $("setHidSegaIo4").checked : true,
              maimoller: $("setHidMaimoller") ? $("setHidMaimoller").checked : true,
              adx_hid: $("setHidAdx") ? $("setHidAdx").checked : true,
              npro_dx: $("setHidNpro") ? $("setHidNpro").checked : true,
              npro_winusb: $("setHidNproWinusb") ? $("setHidNproWinusb").checked : true,
              pdx_touch: $("setHidPdxTouch") ? $("setHidPdxTouch").checked : true,
              fl_touch: $("setHidFlTouch") ? $("setHidFlTouch").checked : true,
            },
          },
          led_output: {
            enabled: $("setLedEnabled") ? $("setLedEnabled").checked : true,
            mode: $("setLedMode") ? $("setLedMode").value : "prism_guide",
            brightness: Number($("setLedBrightness") ? $("setLedBrightness").value : 0.75),
            serial_port: $("setLedSerialPort") ? $("setLedSerialPort").value : "",
            serial_baudrate: Number($("setLedSerialBaud") ? $("setLedSerialBaud").value : 115200),
          },
          hotkeys: {
            toggle_mode: $("hk_toggle_mode").value.trim(),
            gather_all: $("hk_gather_all").value.trim(),
            move_active_top: $("hk_move_active_top").value.trim(),
            move_active_circle: $("hk_move_active_circle").value.trim(),
            toggle_hud: $("hk_toggle_hud").value.trim(),
            emergency_recover: $("hk_emergency_recover").value.trim(),
          },
        });
        renderStatus(st, true);
        showToast("全部设置已保存并生效");
      } catch (e) {
        showToast(e.message);
      }
    });
  }

  function dispatchPanelNav(navAction, source = "button") {
    const now = performance.now();
    const cooldown = (navAction === "scroll_up" || navAction === "scroll_down") ? 110 : 200;
    if (now - (state.lastPanelNavByAction[navAction] || 0) < cooldown) return;
    state.lastPanelNavByAction[navAction] = now;

    if (navAction === "close") {
      resetPowerConfirm();
      api("/api/panel/close", "POST").catch(() => {});
    } else if (navAction === "prev_tab") {
      stepTab(-1);
    } else if (navAction === "next_tab") {
      stepTab(1);
    } else if (navAction === "scroll_up") {
      scrollPanelBy(-220);
    } else if (navAction === "scroll_down") {
      scrollPanelBy(220);
    } else if (navAction.startsWith("tab:")) {
      switchTab(navAction.slice(4));
    }
  }

  function handlePanelButton(msg) {
    const action = typeof msg === "string" ? msg : msg?.action;
    const source = (typeof msg === "object" && msg?.source) ? msg.source : "keyboard";
    if (!action) return;
    // Allow close / non-keyboard hardware sources even when an input has focus, while protecting text typing from keyboard keys.
    if (isTypingInField() && source === "keyboard" && action !== "back" && action !== "top_left" && action !== "home_close") {
      return;
    }
    if (action === "top_left" || action === "home_close" || action === "back") {
      dispatchPanelNav("close", source);
    } else if (action === "left") {
      dispatchPanelNav("prev_tab", source);
    } else if (action === "right") {
      dispatchPanelNav("next_tab", source);
    } else if (action === "upper_left") {
      dispatchPanelNav("scroll_up", source);
    } else if (action === "upper_right") {
      dispatchPanelNav("scroll_down", source);
    }
  }

  function handlePanelTouch(msg) {
    const pressed = Array.isArray(msg.pressed) ? msg.pressed : [];
    if (!pressed.length) return;
    if (pressed.some((z) => z === "D2" || z === "E2" || z === "A8" || z === "A5")) {
      dispatchPanelNav("close", "touch");
      return;
    }
    for (const z of pressed) {
      if (z in TAB_TOUCH_ZONES) {
        dispatchPanelNav(`tab:${TAB_TOUCH_ZONES[z]}`, "touch");
        return;
      }
    }
    if (pressed.includes("A6")) dispatchPanelNav("prev_tab", "touch");
    else if (pressed.includes("A3")) dispatchPanelNav("next_tab", "touch");
    else if (pressed.some((z) => z === "B7" || z === "A7")) dispatchPanelNav("scroll_up", "touch");
    else if (pressed.some((z) => z === "A2" || z === "B6" || z === "B5" || z === "B4" || z === "B3")) dispatchPanelNav("scroll_down", "touch");
  }

  function connectWS() {
    clearTimeout(state.wsTimer);
    const gen = ++state.wsGen;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/events`);
    state.ws = ws;
    ws.onopen = () => {
      if (gen !== state.wsGen) return;
      state.wsRetry = 0;
    };
    ws.onmessage = (ev) => {
      if (gen !== state.wsGen) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "hw_test_event") {
          handleHwTestEvent(msg);
          return;
        }
        if (msg.type === "panel_button" && msg.action) {
          handlePanelButton(msg);
          return;
        }
        if (msg.type === "panel_touch") {
          handlePanelTouch(msg);
          return;
        }
        if (msg.status) {
          const isOpen = !!msg.status.panel_open;
          const serverTab = msg.status.panel_tab || null;
          const justOpened = isOpen && !state.wasPanelOpen;
          if (!isOpen && state.wasPanelOpen) {
            resetPowerConfirm();
            state.hwActiveBySource = {};
          }
          // Re-sync form controls whenever the hidden panel is re-opened so external config updates are never overwritten!
          renderStatus(msg.status, justOpened);
          if (isOpen && serverTab && (justOpened || serverTab !== state.lastServerPanelTab)) {
            switchTab(serverTab, { resetScroll: justOpened, syncBackend: false });
          }
          state.wasPanelOpen = isOpen;
          state.lastServerPanelTab = serverTab;
        }
        if (msg.windows) renderWindows(msg.windows);
      } catch (e) {}
    };
    ws.onclose = (ev) => {
      if (gen !== state.wsGen) return;
      if (ev.code === 1008) return;
      const base = ev.code === 1013 ? 3000 : 1000;
      const delay = Math.min(15000, base * Math.pow(1.6, state.wsRetry)) + Math.floor(Math.random() * 400);
      state.wsRetry = Math.min(state.wsRetry + 1, 8);
      state.wsTimer = setTimeout(connectWS, delay);
    };
  }
  window.addEventListener("beforeunload", () => {
    state.wsGen++;
    clearTimeout(state.wsTimer);
    try { state.ws?.close(); } catch (e) {}
  });

  function fitPanel() {
    const el = $("panelShell");
    if (!el) return;
    const vw = window.innerWidth || 740;
    const vh = window.innerHeight || 740;
    const scale = Math.min(vw / 740, vh / 740);
    const ox = Math.floor((vw - 740 * scale) / 2);
    const oy = Math.floor((vh - 740 * scale) / 2);
    el.style.transform = `translate(${ox}px, ${oy}px) scale(${scale})`;
  }

  async function init() {
    fitPanel();
    window.addEventListener("resize", fitPanel);
    initHardwareTesterSvg();
    bind();
    // Subscribe to WebSocket immediately so early outer-key / touch events are never lost while scanning shortcuts/ports!
    connectWS();
    try {
      const [st, wins] = await Promise.all([api("/api/status"), api("/api/windows")]);
      renderStatus(st, true);
      renderWindows(wins.windows || []);
      if (st.panel_tab) switchTab(st.panel_tab, { syncBackend: false });
    } catch (e) {}
    Promise.all([loadMonitors(), loadDesktopShortcuts(), loadSerialPorts()]).catch(() => {});
  }

  init();
})();
