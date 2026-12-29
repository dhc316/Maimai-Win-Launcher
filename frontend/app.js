(() => {
  const state = {
    status: null,
    windows: [],
    monitors: [],
    expanded: false,
    activeTab: "windows",
    ws: null,
    toastTimer: null,
    powerConfirm: { action: null, timer: null },
    dirtyConfigFields: false,
  };

  const $ = (id) => document.getElementById(id);

  async function api(path, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `请求失败 (${res.status})`);
    }
    return data;
  }

  function showToast(msg, level = "info") {
    const el = $("toast");
    el.textContent = msg;
    el.className = `toast ${level === "error" ? "error" : ""}`;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  function setExpandedUI(expanded) {
    state.expanded = !!expanded;
    $("drawer").classList.toggle("hidden", !state.expanded);
    $("expandLabel").textContent = state.expanded ? "收起" : "控制台";
    $("expandChevron").textContent = state.expanded ? "▴" : "▾";
  }

  async function toggleExpand(targetState = null) {
    const next = targetState === null ? !state.expanded : !!targetState;
    try {
      const res = await api("/api/hud/expand", "POST", { expanded: next });
      setExpandedUI(res.hud_expanded);
    } catch (e) {
      setExpandedUI(next);
    }
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabName}`);
    });
    if (tabName === "settings" || tabName === "calibration") {
      populateConfigForms(true);
    }
  }

  function renderStatus(st) {
    if (!st) return;
    state.status = st;

    // Mode pills
    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === st.mode);
    });

    // Sinmai running status
    const pill = $("sinmaiPill");
    pill.classList.toggle("running", !!st.sinmai_running);
    $("sinmaiStatusText").textContent = st.sinmai_running
      ? `Sinmai 运行中 (${(st.sinmai_pids || []).length})`
      : "Sinmai 未运行";

    // Occluded count badge
    const occ = Number(st.occluded_count || 0);
    const badge = $("occludedBadge");
    badge.textContent = String(occ);
    badge.classList.toggle("hidden", occ <= 0);
    $("statOccluded").textContent = String(occ);

    // Work area toggle pill
    $("btnWorkAreaLock").classList.toggle("on", !!st.work_area_locked);
    $("statWorkLock").textContent = st.work_area_locked ? "已锁定上屏" : "未锁定";
    $("statAutoGuard").textContent = st.auto_guard_enabled ? "开启" : "关闭";

    // Sync drawer expanded state
    if (typeof st.hud_expanded === "boolean" && st.hud_expanded !== state.expanded) {
      setExpandedUI(st.hud_expanded);
    }

    // Zone summary & mini SVG
    const rel = st.zones?.relative;
    if (rel) {
      const tf = rel.top_full;
      const topW = rel.top;
      const bc = rel.bottom_circle;
      const csq = rel.circle_square;
      const cw = rel.circle_wide;
      $("zoneSummaryText").textContent = `上屏 ${tf.width}×${tf.height} · 下圆 D${bc.radius * 2}`;
      $("computedZonesLine").textContent =
        `上屏工作区: ${topW.width}×${topW.height} · 圆内方区: ${csq.width}×${csq.height} · 圆内宽区: ${cw.width}×${cw.height}`;
      updateMiniSvg(rel);
    }

    // Hotkey status dots
    const hkStatus = st.hotkeys_status || {};
    Object.keys(hkStatus).forEach((k) => {
      const dot = $(`hkst_${k}`);
      if (dot) {
        dot.className = `hk-st ${hkStatus[k] ? "ok" : "fail"}`;
        dot.title = hkStatus[k] ? "已注册生效" : "注册失败（可能与其他软件冲突）";
      }
    });

    if (!state.dirtyConfigFields) {
      populateConfigForms(false);
    }
    renderShortcuts(st.config?.shortcuts || []);
  }

  function updateMiniSvg(rel) {
    const setAttr = (id, attrs) => {
      const el = $(id);
      if (!el) return;
      Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
    };
    const tf = rel.top_full;
    const db = rel.dock_bar;
    const bc = rel.bottom_circle;
    const csq = rel.circle_square;
    const cw = rel.circle_wide;
    setAttr("svgTopFull", { x: tf.x, y: tf.y, width: tf.width, height: tf.height });
    setAttr("svgDockBar", { x: db.x, y: db.y, width: db.width, height: db.height });
    setAttr("svgDeadZone", { x: 0, y: tf.y + tf.height, width: 1080, height: Math.max(0, bc.cy - bc.radius - (tf.y + tf.height)) });
    setAttr("svgCircle", { cx: bc.cx, cy: bc.cy, r: bc.radius });
    setAttr("svgCircleSq", { x: csq.x, y: csq.y, width: csq.width, height: csq.height });
    setAttr("svgCircleWide", { x: cw.x, y: cw.y, width: cw.width, height: cw.height });
  }

  function renderWindows(windows) {
    state.windows = windows || [];
    $("tabWinCount").textContent = String(state.windows.length);
    const list = $("windowList");
    if (!state.windows.length) {
      list.innerHTML = `<div class="empty-state">当前没有检测到普通调试窗口（白名单进程已自动隐藏）</div>`;
      return;
    }

    list.innerHTML = state.windows
      .map((w) => {
        const zoneMap = {
          top: ["上屏安全", "top"],
          circle_square: ["圆方安全", "circle"],
          circle_wide: ["圆宽安全", "circle"],
          occluded: ["被机台框遮挡", "occluded"],
          minimized: ["已最小化", "minimized"],
        };
        const [zLabel, zCls] = zoneMap[w.zone] || ["未知", "minimized"];
        const r = w.rect || { x: 0, y: 0, width: 0, height: 0 };
        return `
          <div class="win-row ${w.is_occluded ? "occluded" : ""}">
            <div class="win-info">
              <div class="win-title-line">
                <span class="zone-tag ${zCls}">${zLabel}</span>
                <span class="win-title" title="${escapeHtml(w.title)}">${escapeHtml(w.title || "(无标题)")}</span>
              </div>
              <div class="win-sub">${escapeHtml(w.process_name)} · PID ${w.pid} · (${r.x},${r.y}) ${r.width}×${r.height}</div>
            </div>
            <div class="win-actions">
              <button class="win-act" data-act="move" data-zone="top" data-hwnd="${w.hwnd}">上屏</button>
              <button class="win-act" data-act="move" data-zone="circle_square" data-hwnd="${w.hwnd}">圆方</button>
              <button class="win-act" data-act="move" data-zone="circle_wide" data-hwnd="${w.hwnd}">圆宽</button>
              <button class="win-act" data-act="focus" data-hwnd="${w.hwnd}">聚焦</button>
              <button class="win-act close" data-act="close" data-hwnd="${w.hwnd}">✕</button>
            </div>
          </div>`;
      })
      .join("");
  }

  function renderShortcuts(shortcuts) {
    const el = $("shortcutList");
    if (!shortcuts.length) {
      el.innerHTML = `<div class="empty-state" style="padding:18px 0;">暂无自定义快捷方式</div>`;
      return;
    }
    el.innerHTML = shortcuts
      .map(
        (sc) => `
      <div class="sc-item">
        <div class="sc-item-info">
          <div class="sc-item-name">${escapeHtml(sc.name)}</div>
          <div class="sc-item-path" title="${escapeHtml(sc.path)}">${escapeHtml(sc.path)}</div>
        </div>
        <button class="mini-btn cyan" data-sc-run="${escapeHtml(sc.id)}">运行</button>
        <button class="mini-btn danger" data-sc-del="${escapeHtml(sc.id)}">删</button>
      </div>`
      )
      .join("");
  }

  function populateConfigForms(force) {
    const st = state.status;
    if (!st || !st.config) return;
    if (!force && document.activeElement && ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
      return;
    }
    const cfg = st.config;

    // Sinmai launchpad
    $("inputSinmaiPath").value = cfg.sinmai?.exe_path || "";
    $("inputSinmaiArgs").value = cfg.sinmai?.args || "";
    $("inputSinmaiCwd").value = cfg.sinmai?.working_dir || "";
    $("sinmaiPathPreview").textContent = cfg.sinmai?.exe_path || "尚未指定 Sinmai.exe 或启动脚本路径";

    // Geometry
    $("geoTopX").value = cfg.top_zone.x;
    $("geoTopY").value = cfg.top_zone.y;
    $("geoTopW").value = cfg.top_zone.width;
    $("geoTopH").value = cfg.top_zone.height;
    $("geoDockH").value = cfg.dock_bar.height;
    $("geoCx").value = cfg.bottom_circle.cx;
    $("geoCy").value = cfg.bottom_circle.cy;
    $("geoR").value = cfg.bottom_circle.radius;
    $("geoMargin").value = cfg.bottom_circle.margin;

    // Settings
    $("chkAutoGuard").checked = !!cfg.auto_guard_enabled;
    $("chkWorkAreaLock").checked = !!cfg.work_area_lock_enabled;
    $("chkAutoPlaySinmai").checked = !!cfg.auto_play_mode_on_sinmai;
    $("chkAutoHidePlay").checked = !!cfg.dock_bar?.auto_hide_in_play;
    $("chkAutostart").checked = !!st.autostart_enabled;
    $("selDefaultZone").value = cfg.default_target_zone || "top";

    $("txtGameProcs").value = (cfg.game_processes || []).join("\n");
    $("txtWhitelistProcs").value = (cfg.whitelist_processes || []).join("\n");

    const hk = cfg.hotkeys || {};
    Object.keys(hk).forEach((k) => {
      const inp = $(`hk_${k}`);
      if (inp) inp.value = hk[k] || "";
    });

    if (state.monitors.length) {
      $("selMonitor").value = String(cfg.monitor_index ?? 0);
    }
    state.dirtyConfigFields = false;
  }

  async function loadMonitors() {
    try {
      const res = await api("/api/monitors");
      state.monitors = res.monitors || [];
      const sel = $("selMonitor");
      sel.innerHTML = state.monitors
        .map(
          (m) =>
            `<option value="${m.index}">#${m.index} ${m.width}×${m.height}${m.is_primary ? " (主屏)" : ""}</option>`
        )
        .join("");
      sel.value = String(res.selected_index ?? 0);
    } catch (e) {
      console.error(e);
    }
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/events`);
    state.ws = ws;

    ws.onopen = () => {
      $("connDot").classList.remove("offline");
    };
    ws.onclose = () => {
      $("connDot").classList.add("offline");
      setTimeout(connectWebSocket, 1500);
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.status) renderStatus(msg.status);
        if (msg.windows) renderWindows(msg.windows);
        if (msg.toast?.message) showToast(msg.toast.message, msg.toast.level || "info");
      } catch (e) {
        console.error(e);
      }
    };
  }

  function bindEvents() {
    // Expand toggle
    $("btnToggleExpand").addEventListener("click", () => toggleExpand());

    // Tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Mode switch
    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const st = await api("/api/actions/mode", "POST", { mode: btn.dataset.mode });
          renderStatus(st);
          showToast(`已切换至 ${btn.textContent}模式`);
        } catch (e) {
          showToast(e.message, "error");
        }
      });
    });

    // Quick Dock buttons
    $("btnQuickGather").addEventListener("click", async () => {
      try {
        const res = await api("/api/actions/gather", "POST", { zone: "top", tile: false, only_occluded: false });
        showToast(`已聚拢 ${res.moved_count} 个窗口到上屏安全区`);
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnActiveTop").addEventListener("click", async () => {
      try {
        const wins = await api("/api/windows");
        const fg = (wins.windows || []).find((w) => w.is_foreground) || (wins.windows || [])[0];
        if (fg) {
          await api(`/api/windows/${fg.hwnd}/move`, "POST", { zone: "top", activate: true });
          showToast(`已移动「${fg.title.slice(0, 18)}」到上屏`);
        } else {
          showToast("当前没有可移动的调试窗口");
        }
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnActiveCircle").addEventListener("click", async () => {
      try {
        const wins = await api("/api/windows");
        const fg = (wins.windows || []).find((w) => w.is_foreground) || (wins.windows || [])[0];
        if (fg) {
          await api(`/api/windows/${fg.hwnd}/move`, "POST", { zone: "circle_square", activate: true });
          showToast(`已移动「${fg.title.slice(0, 18)}」到下圆安全方区`);
        } else {
          showToast("当前没有可移动的调试窗口");
        }
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnWorkAreaLock").addEventListener("click", async () => {
      try {
        const locked = !state.status?.work_area_locked;
        const st = await api("/api/actions/work-area", "POST", { locked });
        renderStatus(st);
        showToast(locked ? "系统工作区已锁定至上屏安全区" : "已还原完整桌面工作区");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    const launchSinmaiHandler = async () => {
      try {
        await api("/api/launch/sinmai", "POST");
        showToast("正在启动 Sinmai.exe ...");
      } catch (e) {
        showToast(e.message, "error");
        if (!state.expanded) await toggleExpand(true);
        switchTab("launchpad");
      }
    };
    $("btnQuickSinmai").addEventListener("click", launchSinmaiHandler);
    $("btnLaunchSinmaiMain").addEventListener("click", launchSinmaiHandler);

    const openCalibHandler = async () => {
      try {
        await api("/api/calibration/open", "POST");
      } catch (e) {
        showToast(e.message, "error");
      }
    };
    $("btnQuickCalib").addEventListener("click", openCalibHandler);
    $("btnOpenCalibOverlay").addEventListener("click", openCalibHandler);

    // Volume
    $("btnVolDown").addEventListener("click", () => api("/api/system/volume", "POST", { action: "down" }));
    $("btnVolMute").addEventListener("click", () => api("/api/system/volume", "POST", { action: "mute" }));
    $("btnVolUp").addEventListener("click", () => api("/api/system/volume", "POST", { action: "up" }));

    // Emergency recover
    $("btnEmergencyRecover").addEventListener("click", async () => {
      try {
        const st = await api("/api/actions/emergency-recover", "POST");
        renderStatus(st);
        showToast("已执行紧急恢复：还原工作区并聚拢窗口");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    // Window list delegated actions
    $("windowList").addEventListener("click", async (ev) => {
      const btn = ev.target.closest("button[data-act]");
      if (!btn) return;
      const hwnd = Number(btn.dataset.hwnd);
      const act = btn.dataset.act;
      try {
        if (act === "move") {
          await api(`/api/windows/${hwnd}/move`, "POST", { zone: btn.dataset.zone, activate: true });
        } else if (act === "focus") {
          await api(`/api/windows/${hwnd}/focus`, "POST");
        } else if (act === "close") {
          await api(`/api/windows/${hwnd}/close`, "POST");
        }
        const res = await api("/api/windows");
        renderWindows(res.windows);
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnRefreshWindows").addEventListener("click", async () => {
      const res = await api("/api/windows");
      renderWindows(res.windows);
    });

    // Side gather buttons
    $("btnGatherOccluded").addEventListener("click", async () => {
      const r = await api("/api/actions/gather", "POST", { zone: "top", tile: false, only_occluded: true });
      showToast(`已拉回 ${r.moved_count} 个被遮挡窗口`);
    });
    $("btnGatherTop").addEventListener("click", async () => {
      const r = await api("/api/actions/gather", "POST", { zone: "top", tile: false, only_occluded: false });
      showToast(`已聚拢 ${r.moved_count} 个窗口到上屏`);
    });
    $("btnTileTop").addEventListener("click", async () => {
      const r = await api("/api/actions/gather", "POST", { zone: "top", tile: true, only_occluded: false });
      showToast(`已在上屏平铺 ${r.moved_count} 个窗口`);
    });
    $("btnGatherCircleSq").addEventListener("click", async () => {
      const r = await api("/api/actions/gather", "POST", { zone: "circle_square", tile: false, only_occluded: false });
      showToast(`已移动 ${r.moved_count} 个窗口到下圆方区`);
    });
    $("btnGatherCircleWide").addEventListener("click", async () => {
      const r = await api("/api/actions/gather", "POST", { zone: "circle_wide", tile: false, only_occluded: false });
      showToast(`已移动 ${r.moved_count} 个窗口到下圆宽区`);
    });

    // Launchpad Sinmai config
    $("btnBrowseSinmai").addEventListener("click", async () => {
      try {
        const res = await api("/api/dialog/pick-file", "POST", {
          title: "选择 Sinmai.exe 或启动脚本",
          file_types: ["Executable (*.exe;*.bat;*.cmd)", "All files (*.*)"],
        });
        if (res.path) {
          $("inputSinmaiPath").value = res.path;
        }
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnSaveSinmaiPath").addEventListener("click", async () => {
      try {
        const st = await api("/api/config", "PUT", {
          sinmai: {
            exe_path: $("inputSinmaiPath").value.trim(),
            args: $("inputSinmaiArgs").value.trim(),
            working_dir: $("inputSinmaiCwd").value.trim(),
          },
        });
        renderStatus(st);
        showToast("Sinmai 启动配置已保存");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    // System tools
    document.querySelectorAll(".tool-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api("/api/system/tool", "POST", { tool: btn.dataset.tool });
        } catch (e) {
          showToast(e.message, "error");
        }
      });
    });

    // Shortcuts
    $("btnBrowseShortcut").addEventListener("click", async () => {
      try {
        const res = await api("/api/dialog/pick-file", "POST", {
          title: "选择快捷启动程序或脚本",
          file_types: ["Executable (*.exe;*.bat;*.cmd;*.lnk)", "All files (*.*)"],
        });
        if (res.path) {
          $("newScPath").value = res.path;
          if (!$("newScName").value.trim()) {
            const parts = res.path.split(/[\\/]/);
            $("newScName").value = (parts[parts.length - 1] || "").replace(/\.[^.]+$/, "");
          }
        }
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnAddShortcut").addEventListener("click", async () => {
      const name = $("newScName").value.trim();
      const path = $("newScPath").value.trim();
      if (!name || !path) {
        showToast("请填写快捷方式名称和路径", "error");
        return;
      }
      try {
        const res = await api("/api/shortcuts", "POST", { name, path, args: "", working_dir: "", icon: "app" });
        renderShortcuts(res.shortcuts || res);
        $("newScName").value = "";
        $("newScPath").value = "";
        showToast(`已添加快捷方式「${name}」`);
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("shortcutList").addEventListener("click", async (ev) => {
      const runBtn = ev.target.closest("button[data-sc-run]");
      const delBtn = ev.target.closest("button[data-sc-del]");
      try {
        if (runBtn) {
          await api("/api/launch/shortcut", "POST", { id: runBtn.dataset.scRun });
          showToast("已启动快捷方式");
        } else if (delBtn) {
          const res = await api(`/api/shortcuts/${encodeURIComponent(delBtn.dataset.scDel)}`, "DELETE");
          renderShortcuts(res.shortcuts || res);
          showToast("已删除快捷方式");
        }
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    // Power controls (two-click confirm for restart/shutdown)
    $("btnPowerLock").addEventListener("click", () => api("/api/system/power", "POST", { action: "lock", confirm: true }));

    const handleDangerousPower = async (action, btnEl, defaultLabel) => {
      if (state.powerConfirm.action !== action) {
        clearTimeout(state.powerConfirm.timer);
        state.powerConfirm.action = action;
        btnEl.textContent = `再点确认${defaultLabel}`;
        state.powerConfirm.timer = setTimeout(() => {
          state.powerConfirm.action = null;
          btnEl.textContent = defaultLabel;
        }, 4000);
        return;
      }
      clearTimeout(state.powerConfirm.timer);
      state.powerConfirm.action = null;
      btnEl.textContent = defaultLabel;
      try {
        await api("/api/system/power", "POST", { action, confirm: true });
      } catch (e) {
        showToast(e.message, "error");
      }
    };

    $("btnPowerRestart").addEventListener("click", () => handleDangerousPower("restart", $("btnPowerRestart"), "重启机台"));
    $("btnPowerShutdown").addEventListener("click", () => handleDangerousPower("shutdown", $("btnPowerShutdown"), "关机"));
    $("btnQuitApp").addEventListener("click", async () => {
      try {
        await api("/api/app/quit", "POST");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    // Geometry Save & Reset
    $("btnSaveGeometry").addEventListener("click", async () => {
      try {
        const st = await api("/api/config", "PUT", {
          top_zone: {
            x: Number($("geoTopX").value),
            y: Number($("geoTopY").value),
            width: Number($("geoTopW").value),
            height: Number($("geoTopH").value),
          },
          dock_bar: {
            height: Number($("geoDockH").value),
          },
          bottom_circle: {
            cx: Number($("geoCx").value),
            cy: Number($("geoCy").value),
            radius: Number($("geoR").value),
            margin: Number($("geoMargin").value),
          },
        });
        renderStatus(st);
        showToast("安全区几何参数已更新并保存");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    $("btnResetGeometry").addEventListener("click", async () => {
      try {
        const st = await api("/api/config/reset", "POST", { keep_paths: true });
        renderStatus(st);
        populateConfigForms(true);
        showToast("已恢复 1080×1920 默认机台尺寸 (12:5 + D1080)");
      } catch (e) {
        showToast(e.message, "error");
      }
    });

    // Autostart immediate toggle
    $("chkAutostart").addEventListener("change", async () => {
      try {
        const res = await api("/api/autostart", "POST", { enabled: $("chkAutostart").checked });
        $("chkAutostart").checked = !!res.enabled;
        showToast(res.enabled ? "已开启 Windows 开机自启动" : "已关闭开机自启动");
      } catch (e) {
        $("chkAutostart").checked = !$("chkAutostart").checked;
        showToast(e.message, "error");
      }
    });

    // Save Settings
    $("btnSaveSettings").addEventListener("click", async () => {
      const parseLines = (v) =>
        v
          .split(/\r?\n/)
          .map((s) => s.trim())
          .filter(Boolean);
      try {
        const st = await api("/api/config", "PUT", {
          monitor_index: Number($("selMonitor").value || 0),
          default_target_zone: $("selDefaultZone").value,
          auto_guard_enabled: $("chkAutoGuard").checked,
          work_area_lock_enabled: $("chkWorkAreaLock").checked,
          auto_play_mode_on_sinmai: $("chkAutoPlaySinmai").checked,
          dock_bar: {
            auto_hide_in_play: $("chkAutoHidePlay").checked,
          },
          game_processes: parseLines($("txtGameProcs").value),
          whitelist_processes: parseLines($("txtWhitelistProcs").value),
          hotkeys: {
            toggle_mode: $("hk_toggle_mode").value.trim(),
            gather_all: $("hk_gather_all").value.trim(),
            move_active_top: $("hk_move_active_top").value.trim(),
            move_active_circle: $("hk_move_active_circle").value.trim(),
            toggle_hud: $("hk_toggle_hud").value.trim(),
            emergency_recover: $("hk_emergency_recover").value.trim(),
          },
        });
        renderStatus(st);
        showToast("全部设置与热键已保存");
      } catch (e) {
        showToast(e.message, "error");
      }
    });
  }

  async function init() {
    bindEvents();
    await loadMonitors();
    try {
      const [st, wins] = await Promise.all([api("/api/status"), api("/api/windows")]);
      renderStatus(st);
      renderWindows(wins.windows || []);
      populateConfigForms(true);
    } catch (e) {
      showToast("连接本地服务失败: " + e.message, "error");
    }
    connectWebSocket();
  }

  init();
})();
