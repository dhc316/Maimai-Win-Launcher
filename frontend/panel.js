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
    confirmPower: { act: null, timer: null, busy: false },
    draggingOpacity: false,
    gamesSig: "",
    appsSig: "",
    shortcutsSig: "",
    winsSig: "",
    ws: null,
    wsTimer: null,
    wsGen: 0,
    wsRetry: 0,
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

  const TABS = ["start", "windows", "appearance", "settings"];

  function switchTab(tab, opts = {}) {
    const valid = TABS.includes(tab) ? tab : "start";
    const changed = state.activeTab !== valid;
    state.activeTab = valid;
    document.querySelectorAll(".nav-pill").forEach((b) => {
      const active = b.dataset.tab === valid;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${valid}`));
    const body = $("panelBody");
    if (body && (changed || opts.resetScroll === true)) body.scrollTop = 0;
  }
  window.__setPanelTab = (tab) => switchTab(tab, { resetScroll: true });

  function stepTab(delta) {
    const idx = TABS.indexOf(state.activeTab || "start");
    const next = TABS[(idx + delta + TABS.length) % TABS.length];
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
    const sig = JSON.stringify(state.windows.map((w) => [w.hwnd, w.title, w.process_name, w.zone, w.is_occluded, w.is_minimized, w.rect?.width, w.rect?.height]));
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
        const label = w.is_occluded ? "被遮挡" : w.is_minimized ? "最小化" : w.zone === "top" ? "上屏" : "圆屏安全";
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

    if (syncForms) {
      $("setAutoGuard").checked = !!cfg.auto_guard_enabled;
      $("setWorkLock").checked = !!cfg.work_area_lock_enabled;
      $("setHideNativeTb").checked = cfg.hide_native_taskbar !== false;
      $("setAutoPlay").checked = !!cfg.auto_play_mode_on_sinmai;
      $("setAutostart").checked = !!st.autostart_enabled;
      if ($("setSwallowKeys")) $("setSwallowKeys").checked = cfg.cabinet_buttons?.swallow_keys !== false;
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

  async function loadSerialPorts(preserveCurrent = false) {
    try {
      const res = await api("/api/serial-ports");
      state.serialPorts = res.ports || [];
      renderSerialPorts(state.status?.config?.touch_sensor?.port || "COM3", preserveCurrent);
    } catch (e) {}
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
      if (state.confirmPower.act !== act) {
        resetPowerConfirm();
        state.confirmPower.act = act;
        btn.textContent = `确认${label}?`;
        state.confirmPower.timer = setTimeout(resetPowerConfirm, 4000);
        return;
      }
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

    $("btnSaveAllSettings").addEventListener("click", async () => {
      const wl = $("setWhitelist").value
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const wz = $("setWorkZone").value;
      try {
        const st = await api("/api/config", "PUT", {
          monitor_index: Number($("setMonitor").value || 0),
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

  function handlePanelButton(action) {
    if (isTypingInField()) return;
    if (action === "top_left" || action === "home_close" || action === "back") {
      api("/api/panel/close", "POST").catch(() => {});
    } else if (action === "left") {
      stepTab(-1);
    } else if (action === "right") {
      stepTab(1);
    } else if (action === "upper_left") {
      scrollPanelBy(-220);
    } else if (action === "upper_right") {
      scrollPanelBy(220);
    }
  }

  function handlePanelTouch(msg) {
    const pressed = Array.isArray(msg.pressed) ? msg.pressed : [];
    if (!pressed.length) return;
    if (pressed.some((z) => z === "D2" || z === "E2" || z === "A8" || z === "A5")) {
      api("/api/panel/close", "POST").catch(() => {});
      return;
    }
    if (pressed.includes("E8")) switchTab("start");
    else if (pressed.includes("B8")) switchTab("windows");
    else if (pressed.includes("B1")) switchTab("appearance");
    else if (pressed.includes("B2")) switchTab("settings");
    else if (pressed.includes("A6")) stepTab(-1);
    else if (pressed.includes("A3")) stepTab(1);
    else if (pressed.some((z) => z === "B7" || z === "A7")) scrollPanelBy(-220);
    else if (pressed.some((z) => z === "B6" || z === "B5" || z === "B4" || z === "B3")) scrollPanelBy(220);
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
        if (msg.type === "panel_button" && msg.action) {
          handlePanelButton(msg.action);
          return;
        }
        if (msg.type === "panel_touch") {
          handlePanelTouch(msg);
          return;
        }
        if (msg.status) {
          const isOpen = !!msg.status.panel_open;
          const serverTab = msg.status.panel_tab || null;
          if (!isOpen && state.wasPanelOpen) {
            resetPowerConfirm();
          }
          renderStatus(msg.status, false);
          // Only sync tab when panel transitions closed -> open OR backend explicitly requested a new tab!
          if (isOpen && serverTab && (!state.wasPanelOpen || serverTab !== state.lastServerPanelTab)) {
            switchTab(serverTab, { resetScroll: !state.wasPanelOpen });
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
    bind();
    await Promise.all([loadMonitors(), loadDesktopShortcuts(), loadSerialPorts()]);
    try {
      const [st, wins] = await Promise.all([api("/api/status"), api("/api/windows")]);
      renderStatus(st, true);
      renderWindows(wins.windows || []);
      if (st.panel_tab) switchTab(st.panel_tab);
    } catch (e) {}
    connectWS();
  }

  init();
})();
