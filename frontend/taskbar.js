(() => {
  const $ = (id) => document.getElementById(id);
  const state = {
    status: null,
    windows: [],
    winsSig: "",
    ws: null,
    wsTimer: null,
    wsGen: 0,
    wsRetry: 0,
  };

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

  function updateClock() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    $("clkTime").textContent = `${hh}:${mm}`;
    $("clkDate").textContent = `${now.getMonth() + 1}/${now.getDate()}`;
  }

  function renderStatus(st) {
    if (!st) return;
    state.status = st;
    const theme = st.config?.appearance?.theme || "sky_light";
    document.documentElement.setAttribute("data-theme", theme);

    $("btnStart").classList.toggle("active", !!st.panel_open);

    const activeZone = st.work_area_zone || st.config?.work_area_zone || "circle_4_3";
    document.querySelectorAll(".ratio-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.zone === activeZone);
    });

    const occ = Number(st.occluded_count || 0);
    const badge = $("occBadge");
    badge.textContent = String(occ);
    badge.classList.toggle("hidden", occ <= 0);

    const sinBtn = $("btnSinmai");
    const isPlaying = st.game_running || st.sinmai_running || st.mode === "play";
    sinBtn.classList.toggle("playing", isPlaying);
    $("sinmaiBtnText").textContent = isPlaying ? "游玩中" : "游戏模式";
  }

  function renderWindows(windows) {
    state.windows = windows || [];
    const isDual = !!state.status?.is_dual_screen;
    const sig = JSON.stringify([
      isDual,
      state.windows.map((w) => [w.hwnd, w.title, w.process_name, w.is_foreground, w.is_occluded, w.is_minimized]),
    ]);
    if (sig === state.winsSig) return;
    state.winsSig = sig;
    const list = $("taskList");
    if (!state.windows.length) {
      list.innerHTML = `<span class="task-empty">当前无打开窗口 — 点下圆「开始」即可进入 DX 选游戏页</span>`;
      return;
    }

    list.innerHTML = state.windows
      .map((w) => {
        const cls = [
          "task-chip",
          w.is_foreground ? "fg" : "",
          w.is_occluded ? "occluded" : "",
          w.is_minimized ? "min" : "",
        ]
          .filter(Boolean)
          .join(" ");
        const label = w.title || w.process_name || "窗口";
        const secBtn = isDual ? `<button class="task-mini" data-act="sec" data-hwnd="${w.hwnd}" title="移到 2P 副圆屏">2P</button>` : "";
        return `
          <div class="${cls}" data-hwnd="${w.hwnd}" title="${escapeHtml(label)} (${escapeHtml(w.process_name)})">
            <span class="task-dot"></span>
            <span class="task-label">${escapeHtml(label)}</span>
            <span class="task-mini-acts">
              <button class="task-mini" data-act="top" data-hwnd="${w.hwnd}" title="移到上屏">上</button>
              <button class="task-mini" data-act="circle" data-hwnd="${w.hwnd}" title="适配圆屏">圆</button>
              ${secBtn}
              <button class="task-mini x" data-act="close" data-hwnd="${w.hwnd}" title="关闭窗口">×</button>
            </span>
          </div>`;
      })
      .join("");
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
        if (msg.status) renderStatus(msg.status);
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

  function bind() {
    $("btnStart").addEventListener("click", async () => {
      if (state.status?.panel_open) {
        await api("/api/panel/close", "POST");
      } else {
        await api("/api/panel/open", "POST", { tab: "start" });
      }
    });

    $("btnShowDesktop").addEventListener("click", async () => {
      await api("/api/panel/close", "POST").catch(() => {});
      await api("/api/actions/show-desktop", "POST");
    });

    document.querySelectorAll(".ratio-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const st = await api("/api/actions/circle-preset", "POST", {
          zone: btn.dataset.zone,
          apply_to_active: true,
        });
        renderStatus(st);
      });
    });

    $("btnGather").addEventListener("click", async () => {
      const z = state.status?.work_area_zone || "circle_4_3";
      await api("/api/actions/gather", "POST", { zone: z, tile: false, only_occluded: false });
    });

    $("btnVolDown").addEventListener("click", () => api("/api/system/volume", "POST", { action: "down" }));
    $("btnVolMute").addEventListener("click", () => api("/api/system/volume", "POST", { action: "mute" }));
    $("btnVolUp").addEventListener("click", () => api("/api/system/volume", "POST", { action: "up" }));

    $("btnSettingsQuick").addEventListener("click", async () => {
      await api("/api/panel/open", "POST", { tab: "settings" });
    });

    $("btnSinmai").addEventListener("click", async () => {
      const nextMode = state.status?.mode === "play" ? "debug" : "play";
      const st = await api("/api/actions/mode", "POST", { mode: nextMode });
      renderStatus(st);
    });

    $("taskList").addEventListener("click", async (ev) => {
      const mini = ev.target.closest("button[data-act]");
      if (mini) {
        ev.stopPropagation();
        const hwnd = Number(mini.dataset.hwnd);
        const act = mini.dataset.act;
        if (act === "top") {
          await api(`/api/windows/${hwnd}/move`, "POST", { zone: "top", activate: true });
        } else if (act === "circle") {
          const z = state.status?.work_area_zone || "circle_4_3";
          const target = z === "top" ? "circle_4_3" : z;
          await api(`/api/windows/${hwnd}/move`, "POST", { zone: target, activate: true });
        } else if (act === "sec") {
          await api(`/api/windows/${hwnd}/move`, "POST", { zone: "secondary_circle_4_3", activate: true });
        } else if (act === "close") {
          await api(`/api/windows/${hwnd}/close`, "POST");
        }
        return;
      }
      const chip = ev.target.closest(".task-chip");
      if (!chip) return;
      const hwnd = Number(chip.dataset.hwnd);
      const win = state.windows.find((w) => w.hwnd === hwnd);
      if (win && win.is_foreground && !win.is_minimized && !win.is_occluded) {
        await api(`/api/windows/${hwnd}/minimize`, "POST");
      } else {
        await api(`/api/windows/${hwnd}/focus`, "POST");
      }
    });
  }

  function fitTaskbar() {
    const el = $("tbLogical");
    if (!el) return;
    const sx = (window.innerWidth || 1080) / 1080;
    const sy = (window.innerHeight || 56) / 56;
    el.style.transform = `scale(${sx}, ${sy})`;
  }

  async function init() {
    fitTaskbar();
    window.addEventListener("resize", fitTaskbar);
    updateClock();
    setInterval(updateClock, 5000);
    bind();
    try {
      const [st, wins] = await Promise.all([api("/api/status"), api("/api/windows")]);
      renderStatus(st);
      renderWindows(wins.windows || []);
    } catch (e) {}
    connectWS();
  }

  init();
})();
