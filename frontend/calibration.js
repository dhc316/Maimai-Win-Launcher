(() => {
  const geom = {
    screen_w: 1080,
    screen_h: 1920,
    top_x: 0,
    top_y: 0,
    top_w: 1080,
    top_h: 450,
    dock_h: 56,
    cx: 540,
    cy: 1380,
    r: 540,
    margin: 16,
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
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    return data;
  }

  function showCalibError(msg) {
    const el = $("calibError");
    if (!el) return;
    if (!msg) {
      el.textContent = "";
      el.classList.add("hidden");
    } else {
      el.textContent = msg;
      el.classList.remove("hidden");
    }
  }

  function clampGeom() {
    const W = geom.screen_w || 1080;
    const H = geom.screen_h || 1920;
    geom.top_x = Math.max(0, Math.min(W - 200, geom.top_x));
    geom.top_w = Math.max(200, Math.min(W - geom.top_x, geom.top_w));
    geom.top_y = Math.max(0, Math.min(Math.min(300, H - 160), geom.top_y));
    geom.top_h = Math.max(160, Math.min(Math.min(900, H - geom.top_y), geom.top_h));
    geom.dock_h = Math.max(36, Math.min(geom.top_h - 40, geom.dock_h));
    const maxR = Math.floor(Math.min(W, H) / 2);
    geom.r = Math.max(150, Math.min(maxR, geom.r));
    geom.cx = Math.max(geom.r, Math.min(W - geom.r, geom.cx));
    geom.cy = Math.max(geom.r, Math.min(H - geom.r, geom.cy));
    geom.margin = Math.max(0, Math.min(Math.min(120, geom.r - 40), geom.margin));
  }

  function computeInscribed() {
    const rEff = Math.max(60, geom.r - geom.margin);
    const makeEven = (n) => (n % 2 === 1 ? n - 1 : n);

    const sqSide = makeEven(Math.floor(rEff * Math.SQRT2));
    const sq = { x: Math.round(geom.cx - sqSide / 2), y: Math.round(geom.cy - sqSide / 2), w: sqSide, h: sqSide };

    const k43 = rEff / 2.5;
    const w43 = makeEven(Math.floor(4 * k43));
    const h43 = makeEven(Math.floor(3 * k43));
    const c43 = { x: Math.round(geom.cx - w43 / 2), y: Math.round(geom.cy - h43 / 2), w: w43, h: h43 };

    const wideW = makeEven(Math.floor((2 * rEff * 16) / Math.sqrt(337)));
    const wideH = Math.floor((wideW * 9) / 16);
    const wide = { x: Math.round(geom.cx - wideW / 2), y: Math.round(geom.cy - wideH / 2), w: wideW, h: wideH };

    return { sq, c43, wide };
  }

  function fitCalibStage() {
    const el = $("calibLogical");
    if (!el) return;
    const sw = geom.screen_w || 1080;
    const sh = geom.screen_h || 1920;
    const vw = window.innerWidth || sw;
    const vh = window.innerHeight || sh;
    const scale = Math.min(vw / sw, vh / sh);
    const ox = Math.floor((vw - sw * scale) / 2);
    const oy = Math.floor((vh - sh * scale) / 2);
    el.style.width = `${sw}px`;
    el.style.height = `${sh}px`;
    el.style.transform = `translate(${ox}px, ${oy}px) scale(${scale})`;
  }

  function render() {
    fitCalibStage();
    $("val_top_h").textContent = geom.top_h;
    $("val_top_y").textContent = geom.top_y;
    $("val_dock_h").textContent = geom.dock_h;
    $("val_cx").textContent = geom.cx;
    $("val_cy").textContent = geom.cy;
    $("val_r").textContent = geom.r;
    $("val_margin").textContent = geom.margin;

    const svg = $("overlaySvg");
    const W = geom.screen_w || 1080;
    const H = geom.screen_h || 1920;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

    const { sq, c43, wide } = computeInscribed();
    const deadY = geom.top_y + geom.top_h;
    const deadH = Math.max(0, geom.cy - geom.r - deadY);

    svg.innerHTML = `
      <rect x="${geom.top_x + 2}" y="${geom.top_y + 2}" width="${geom.top_w - 4}" height="${geom.top_h - 4}"
            fill="rgba(14,165,233,0.08)" stroke="#0ea5e9" stroke-width="4"/>
      <line x1="${geom.top_x}" y1="${geom.top_y + geom.dock_h}" x2="${geom.top_x + geom.top_w}" y2="${geom.top_y + geom.dock_h}"
            stroke="#f43f8e" stroke-width="2" stroke-dasharray="10 6"/>
      <text x="${geom.top_x + 18}" y="${geom.top_y + 34}" fill="#38bdf8" font-size="20" font-family="Consolas,monospace" font-weight="700">
        TOP 12:5 SCREEN: ${geom.top_w}×${geom.top_h} (Taskbar: ${geom.dock_h}px)
      </text>

      <rect x="0" y="${deadY}" width="${W}" height="${deadH}" fill="rgba(244,63,142,0.06)"/>
      <text x="${W / 2}" y="${deadY + deadH / 2}" text-anchor="middle" fill="rgba(251,113,133,0.75)" font-size="22" font-family="Microsoft YaHei UI,sans-serif" font-weight="700">
        机台物理框遮挡区 (Y: ${deadY} .. ${deadY + deadH})
      </text>

      <circle cx="${geom.cx}" cy="${geom.cy}" r="${geom.r - 2}"
              fill="rgba(244,63,142,0.05)" stroke="#f43f8e" stroke-width="5"/>
      <circle cx="${geom.cx}" cy="${geom.cy}" r="${Math.max(40, geom.r - geom.margin)}"
              fill="none" stroke="rgba(244,63,142,0.45)" stroke-width="2" stroke-dasharray="8 8"/>

      <rect x="${wide.x}" y="${wide.y}" width="${wide.w}" height="${wide.h}"
            fill="rgba(245,158,11,0.06)" stroke="#f59e0b" stroke-width="2.5" stroke-dasharray="12 8"/>
      <rect x="${sq.x}" y="${sq.y}" width="${sq.w}" height="${sq.h}"
            fill="rgba(16,185,129,0.06)" stroke="#10b981" stroke-width="2.5" stroke-dasharray="12 8"/>
      <rect x="${c43.x}" y="${c43.y}" width="${c43.w}" height="${c43.h}"
            fill="rgba(14,165,233,0.12)" stroke="#38bdf8" stroke-width="4"/>

      <text x="${c43.x + 14}" y="${c43.y + 30}" fill="#38bdf8" font-size="20" font-family="Consolas,monospace" font-weight="700">
        DEFAULT 4:3 SAFE WORK AREA: ${c43.w}×${c43.h}
      </text>
      <text x="${sq.x + 12}" y="${sq.y + 24}" fill="#34d399" font-size="16" font-family="Consolas,monospace" font-weight="700">
        SQUARE: ${sq.w}×${sq.h}
      </text>
      <text x="${wide.x + 12}" y="${wide.y + wide.h - 12}" fill="#fbbf24" font-size="16" font-family="Consolas,monospace" font-weight="700">
        16:9 WIDE: ${wide.w}×${wide.h}
      </text>
      <text x="${geom.cx}" y="${geom.cy + 14}" text-anchor="middle" fill="#f9a8d4" font-size="18" font-family="Consolas,monospace" font-weight="700">
        CIRCLE CENTER (${geom.cx}, ${geom.cy}) · R=${geom.r} · MARGIN=${geom.margin}
      </text>
    `;
  }

  function applyDelta(key, delta) {
    showCalibError("");
    geom[key] += delta;
    clampGeom();
    render();
  }

  async function init() {
    try {
      const cfg = await api("/api/config");
      if (cfg.screen?.width) geom.screen_w = cfg.screen.width;
      if (cfg.screen?.height) geom.screen_h = cfg.screen.height;
      geom.top_x = cfg.top_zone.x;
      geom.top_y = cfg.top_zone.y;
      geom.top_w = cfg.top_zone.width;
      geom.top_h = cfg.top_zone.height;
      geom.dock_h = cfg.dock_bar.height;
      geom.cx = cfg.bottom_circle.cx;
      geom.cy = cfg.bottom_circle.cy;
      geom.r = cfg.bottom_circle.radius;
      geom.margin = cfg.bottom_circle.margin;
      clampGeom();
    } catch (e) {
      showCalibError(`读取当前配置失败：${e.message || e}`);
    }
    render();

    document.querySelectorAll("button[data-key]").forEach((btn) => {
      btn.addEventListener("click", () => applyDelta(btn.dataset.key, Number(btn.dataset.delta)));
    });
    $("btnToggleBg").addEventListener("click", () => document.body.classList.toggle("light-bg"));
    $("btnReset").addEventListener("click", () => {
      showCalibError("");
      Object.assign(geom, {
        top_x: 0, top_y: 0, top_w: geom.screen_w, top_h: 450, dock_h: 56,
        cx: Math.floor(geom.screen_w / 2), cy: geom.screen_h - Math.floor(geom.screen_w / 2),
        r: Math.floor(geom.screen_w / 2), margin: 16,
      });
      clampGeom();
      render();
    });
    $("btnCancel").addEventListener("click", () => api("/api/calibration/close", "POST").catch(() => {}));
    $("btnSave").addEventListener("click", async () => {
      showCalibError("");
      clampGeom();
      const saveBtn = $("btnSave");
      saveBtn.disabled = true;
      try {
        await api("/api/config", "PUT", {
          top_zone: { x: geom.top_x, y: geom.top_y, width: geom.top_w, height: geom.top_h },
          dock_bar: { height: geom.dock_h },
          bottom_circle: { cx: geom.cx, cy: geom.cy, radius: geom.r, margin: geom.margin },
        });
        await api("/api/calibration/close", "POST");
      } catch (e) {
        showCalibError(`保存标定失败（未关闭窗口）：${e.message || "参数越界或校验未通过"}`);
      } finally {
        saveBtn.disabled = false;
      }
    });
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") api("/api/calibration/close", "POST").catch(() => {});
    });
    window.addEventListener("resize", render);
  }

  init();
})();
