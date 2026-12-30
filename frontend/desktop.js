(() => {
  const $ = (id) => document.getElementById(id);
  const WEEKDAYS = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];

  const BUILTIN_LOGOS = {
    prism_star: "/static/assets/logos/prism_star.svg",
    dx_rainbow: "/static/assets/logos/dx_rainbow.svg",
    cab_ring: "/static/assets/logos/cab_ring.svg",
    pastel_cloud: "/static/assets/logos/pastel_cloud.svg",
  };

  // Outer 8 physical keys (clockwise from 11:15: q w e d c x z a) <-> exact adjacent inner A1..A8 touch zones!
  const TOUCH_A_TO_ACTION = {
    A8: "top_left",
    A1: "top_right",
    A2: "upper_right",
    A3: "right",
    A4: "confirm",
    A5: "back",
    A6: "left",
    A7: "upper_left",
  };

  // Clean cohesive flat jacket colors (no garish multi-stop rainbow gradients)
  const SOLID_COVERS = ["#2aa6f5", "#5a6ee6", "#ec5b2b", "#20a88a", "#7b61d6"];

  // Exact maimai DX physical touch-sensor tessellation in 1056x1056 inner-frame space (center = 528, 528):
  //   - Center C (C1+C2): exact regular octagon (204x204) for Game Hub.
  //   - Ring 1 (0..7):  B1..B8 exact 7-vertex maimai lotus petals (8-fold dihedral symmetry).
  //   - Ring 2 (8..11): E2, E4, E6, E8 exact corner squares (102x102), revealed once B1..B8 is full.
  //   - Ring 3 (12..15): E1, E3, E5, E7 exact 45-degree cardinal diamonds (138x138), revealed once corners are full.
  const STAGE_CX = 528;
  const STAGE_CY = 528;

  const rot90 = (pts, k) => {
    let cur = pts;
    for (let i = 0; i < ((k % 4) + 4) % 4; i++) cur = cur.map(([x, y]) => [-y, x]);
    return cur;
  };
  const mirrorDiag = (pts) => [...pts].reverse().map(([x, y]) => [-y, -x]);

  // Exact B1 7-vertex sensor polygon (clockwise, relative to stage center)
  const B1_REL = [
    [10, -224], [64, -276], [154, -240], [154, -162], [128, -138], [58, -138], [10, -186],
  ];
  const B2_REL = mirrorDiag(B1_REL);
  // Exact E2 corner square (102x102) & E1 cardinal diamond (138x138)
  const E2_REL = [[166, -268], [268, -268], [268, -166], [166, -166]];
  const E1_REL = [[0, -375], [69, -306], [0, -237], [-69, -306]];

  function polygonCentroid(pts) {
    let a = 0, cx = 0, cy = 0;
    for (let i = 0; i < pts.length; i++) {
      const [x0, y0] = pts[i];
      const [x1, y1] = pts[(i + 1) % pts.length];
      const cr = x0 * y1 - x1 * y0;
      a += cr;
      cx += (x0 + x1) * cr;
      cy += (y0 + y1) * cr;
    }
    if (Math.abs(a) < 1e-4) {
      return [
        pts.reduce((s, p) => s + p[0], 0) / pts.length,
        pts.reduce((s, p) => s + p[1], 0) / pts.length,
      ];
    }
    return [cx / (3 * a), cy / (3 * a)];
  }

  function buildSensorSlot(zone, ring, kind, relPts) {
    const absPts = relPts.map(([x, y]) => [STAGE_CX + x, STAGE_CY + y]);
    const xs = absPts.map((p) => p[0]);
    const ys = absPts.map((p) => p[1]);
    const pad = 4;
    const minX = Math.floor(Math.min(...xs)) - pad;
    const minY = Math.floor(Math.min(...ys)) - pad;
    const maxX = Math.ceil(Math.max(...xs)) + pad;
    const maxY = Math.ceil(Math.max(...ys)) + pad;
    const w = maxX - minX;
    const h = maxY - minY;
    const localPts = absPts.map(([x, y]) => [x - minX, y - minY]);
    const [centX, centY] = polygonCentroid(absPts);
    return {
      zone, ring, kind,
      left: minX, top: minY, w, h,
      localPts,
      cx: centX, cy: centY,
      localCx: centX - minX, localCy: centY - minY,
    };
  }

  const HOME_TOUCH_SLOTS = [
    // Ring 1: B1..B8 (clockwise)
    buildSensorSlot("B1", "B", "petal", B1_REL),
    buildSensorSlot("B2", "B", "petal", B2_REL),
    buildSensorSlot("B3", "B", "petal", rot90(B1_REL, 1)),
    buildSensorSlot("B4", "B", "petal", rot90(B2_REL, 1)),
    buildSensorSlot("B5", "B", "petal", rot90(B1_REL, 2)),
    buildSensorSlot("B6", "B", "petal", rot90(B2_REL, 2)),
    buildSensorSlot("B7", "B", "petal", rot90(B1_REL, 3)),
    buildSensorSlot("B8", "B", "petal", rot90(B2_REL, 3)),
    // Ring 2: E 4-corners (clockwise squares)
    buildSensorSlot("E2", "E", "square", E2_REL),
    buildSensorSlot("E4", "E", "square", rot90(E2_REL, 1)),
    buildSensorSlot("E6", "E", "square", rot90(E2_REL, 2)),
    buildSensorSlot("E8", "E", "square", rot90(E2_REL, 3)),
    // Ring 3: E 4-edges (clockwise diamonds)
    buildSensorSlot("E1", "E", "diamond", E1_REL),
    buildSensorSlot("E3", "E", "diamond", rot90(E1_REL, 1)),
    buildSensorSlot("E5", "E", "diamond", rot90(E1_REL, 2)),
    buildSensorSlot("E7", "E", "diamond", rot90(E1_REL, 3)),
  ];

  // Ring-by-ring progressive backdrop count:
  //   0..7 apps  -> 8  (Full B1..B8 ring)
  //   8..11 apps -> 12 (Full B ring + Full E 4-corner ring E2/E4/E6/E8)
  //   12+ apps   -> 16 (Full B ring + E 4-corners + Full E 4-edge ring E1/E3/E5/E7)
  function getVisibleSlotCount(appCount) {
    if (appCount < 8) return 8;
    if (appCount < 12) return 12;
    return 16;
  }

  // Inset a convex polygon uniformly inward by `d` px along edge normals for crisp double-rims
  function insetPolygon(pts, d) {
    if (!d) return pts;
    const n = pts.length;
    const lines = [];
    for (let i = 0; i < n; i++) {
      const [x1, y1] = pts[i];
      const [x2, y2] = pts[(i + 1) % n];
      const dx = x2 - x1, dy = y2 - y1;
      const len = Math.hypot(dx, dy) || 1;
      // Clockwise polygon in screen coords (y down): inward normal is (-dy/len, dx/len)
      const nx = -dy / len, ny = dx / len;
      lines.push([x1 + nx * d, y1 + ny * d, dx, dy]);
    }
    const out = [];
    for (let i = 0; i < n; i++) {
      const [ax, ay, adx, ady] = lines[(i - 1 + n) % n];
      const [bx, by, bdx, bdy] = lines[i];
      const det = adx * bdy - ady * bdx;
      if (Math.abs(det) < 1e-5) {
        out.push(pts[i]);
      } else {
        const t = ((bx - ax) * bdy - (by - ay) * bdx) / det;
        out.push([ax + t * adx, ay + t * ady]);
      }
    }
    return out;
  }

  // Convert any convex polygon into a smooth rounded-corner SVG path
  function roundedPolygonPath(pts, cornerR = 11) {
    const f = (n) => n.toFixed(1);
    const n = pts.length;
    const segs = [];
    for (let i = 0; i < n; i++) {
      const prev = pts[(i - 1 + n) % n];
      const cur = pts[i];
      const next = pts[(i + 1) % n];
      const d1x = prev[0] - cur[0], d1y = prev[1] - cur[1];
      const d2x = next[0] - cur[0], d2y = next[1] - cur[1];
      const l1 = Math.hypot(d1x, d1y) || 1;
      const l2 = Math.hypot(d2x, d2y) || 1;
      const r = Math.min(cornerR, l1 * 0.36, l2 * 0.36);
      const sx = cur[0] + (d1x / l1) * r;
      const sy = cur[1] + (d1y / l1) * r;
      const ex = cur[0] + (d2x / l2) * r;
      const ey = cur[1] + (d2y / l2) * r;
      segs.push(i === 0 ? `M ${f(sx)} ${f(sy)}` : `L ${f(sx)} ${f(sy)}`);
      segs.push(`Q ${f(cur[0])} ${f(cur[1])} ${f(ex)} ${f(ey)}`);
    }
    segs.push("Z");
    return segs.join(" ");
  }

  // Exact 34-zone coordinates in 1056x1056 inner-frame space for PRiSM touch ripple FX
  const TOUCH_ZONE_FX = {
    A1: [684, 148], A2: [908, 372], A3: [908, 684], A4: [684, 908],
    A5: [372, 908], A6: [148, 684], A7: [148, 372], A8: [372, 148],
    B1: [610, 321], B2: [735, 446], B3: [735, 610], B4: [610, 735],
    B5: [446, 735], B6: [321, 610], B7: [321, 446], B8: [446, 321],
    C1: [576, 528], C2: [480, 528],
    D1: [528, 100], D2: [830, 226], D3: [956, 528], D4: [830, 830],
    D5: [528, 956], D6: [226, 830], D7: [100, 528], D8: [226, 226],
    E1: [528, 222], E2: [745, 311], E3: [834, 528], E4: [745, 745],
    E5: [528, 834], E6: [311, 745], E7: [222, 528], E8: [311, 311],
  };

  // Home Page 2: 8 Curated Ring Quick Commands on B1..B8 (Center Game Hub stays fixed!)
  const QUICK_COMMANDS = [
    {
      id: "quit",
      name: "退出本软件",
      confirmLabel: "确认退出?",
      confirm: true,
      color: "linear-gradient(135deg,#ff6f91,#e53e63)",
      icon: `<svg viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>`,
    },
    {
      id: "gather",
      name: "窗口归位",
      confirm: false,
      color: "linear-gradient(135deg,#47c2ff,#2979ff)",
      icon: `<svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="3"/><rect x="7" y="7" width="10" height="10" rx="1.5"/></svg>`,
    },
    {
      id: "show_desktop",
      name: "显示桌面",
      confirm: false,
      color: "linear-gradient(135deg,#4be6c8,#1ca999)",
      icon: `<svg viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="13" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>`,
    },
    {
      id: "mute",
      name: "静音切换",
      confirm: false,
      color: "linear-gradient(135deg,#8d84ff,#5b54e8)",
      icon: `<svg viewBox="0 0 24 24"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>`,
    },
    {
      id: "recover",
      name: "紧急恢复",
      confirmLabel: "确认恢复?",
      confirm: true,
      color: "linear-gradient(135deg,#ffb84d,#f07a24)",
      icon: `<svg viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3 3 3 8 8 8"/></svg>`,
    },
    {
      id: "lock",
      name: "锁定屏幕",
      confirm: false,
      color: "linear-gradient(135deg,#66a6ff,#4368e8)",
      icon: `<svg viewBox="0 0 24 24"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>`,
    },
    {
      id: "restart",
      name: "重启电脑",
      confirmLabel: "确认重启?",
      confirm: true,
      color: "linear-gradient(135deg,#ff944d,#e8522e)",
      icon: `<svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>`,
    },
    {
      id: "shutdown",
      name: "关闭电脑",
      confirmLabel: "确认关机?",
      confirm: true,
      color: "linear-gradient(135deg,#ff5f6d,#c9243f)",
      icon: `<svg viewBox="0 0 24 24"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/></svg>`,
    },
  ];

  const HOME_ZONE_TO_SLOT = Object.fromEntries(HOME_TOUCH_SLOTS.map((s, idx) => [s.zone, idx]));

  const state = {
    page: "home",
    homeSubPage: 0, // 0 = Desktop Apps ring, 1 = Quick Commands ring
    homeFlipping: false,
    homeFlipGen: 0,
    homeFlipTimer: null,
    armedCmd: { id: null, armedAt: 0, expiresAt: 0, contextKey: "", timer: null },
    cmdExecuting: false,
    selectedCmdIdx: 0,
    practiceActive: false,
    practiceStep: 0,
    onboardingStep: 0,
    onboardingActive: false,
    onboardingBusy: false,
    shortcutsLoaded: false,
    launchingGame: false,
    desktopShortcuts: [],
    games: [],
    apps: [],
    homeItems: [],
    selectedHomeIdx: 0,
    selectedIndex: 0,
    lastWallpaperKey: "",
    lastLogoKey: "",
    coverVersion: Date.now(),
    iconVersion: Date.now(),
    toastTimer: null,
    touchStartX: null,
    swipePointerId: null,
    didSwipe: false,
    suppressCarouselClickUntil: 0,
    lastActionByKey: {},
    lastTouchActionTs: 0,
    lastTouchZoneTs: {},
    lastPageChangeTs: 0,
    lastCenterTouch: null,
    carouselSig: "",
    homeGridSig: "",
    ws: null,
    wsOpen: false,
    wsTimer: null,
    wsGen: 0,
    wsRetry: 0,
  };

  // Build exact official maimai DX rounded-corner curved trapezoid annular-sector path!
  // Smooth quadratic fillets on both inner corners matching official 返回 / 下一步 shape.
  function roundedSectorPath(cx, cy, rInner, rOuter, degStart, degEnd, cornerPx = 22) {
    const rad = (d) => (d * Math.PI) / 180;
    const pt = (r, d) => [cx + r * Math.cos(rad(d)), cy + r * Math.sin(rad(d))];
    const f = (n) => n.toFixed(1);
    const dAng = (cornerPx / rInner) * (180 / Math.PI);
    const rCorner = rInner + cornerPx;

    const [ox1, oy1] = pt(rOuter, degStart);
    const [ox2, oy2] = pt(rOuter, degEnd);
    // Right-side (degEnd) inner corner fillet
    const [re1x, re1y] = pt(rCorner, degEnd);
    const [ceX, ceY] = pt(rInner, degEnd);
    const [re2x, re2y] = pt(rInner, degEnd - dAng);
    // Left-side (degStart) inner corner fillet
    const [rs1x, rs1y] = pt(rInner, degStart + dAng);
    const [csX, csY] = pt(rInner, degStart);
    const [rs2x, rs2y] = pt(rCorner, degStart);

    return (
      `M ${f(ox1)} ${f(oy1)} ` +
      `A ${rOuter} ${rOuter} 0 0 1 ${f(ox2)} ${f(oy2)} ` +
      `L ${f(re1x)} ${f(re1y)} ` +
      `Q ${f(ceX)} ${f(ceY)} ${f(re2x)} ${f(re2y)} ` +
      `A ${rInner} ${rInner} 0 0 0 ${f(rs1x)} ${f(rs1y)} ` +
      `Q ${f(csX)} ${f(csY)} ${f(rs2x)} ${f(rs2y)} Z`
    );
  }

  function initArcButtonGeometry() {
    // Bottom outer keys: x (112.5 deg) & c (67.5 deg)
    const leftMain = roundedSectorPath(540, 540, 424, 548, 100.5, 124.5, 22);
    const leftGloss = roundedSectorPath(540, 540, 429, 464, 101.5, 123.5, 16);
    const rightMain = roundedSectorPath(540, 540, 424, 548, 55.5, 79.5, 22);
    const rightGloss = roundedSectorPath(540, 540, 429, 464, 56.5, 78.5, 16);

    // Top outer keys (Home page ONLY): q (247.5 deg = 11:15) & w (292.5 deg = 12:45)
    // Symmetrical inner-bevel gloss matching bottom buttons smoothly (no harsh outer rim band!)
    const topLeftMain = roundedSectorPath(540, 540, 424, 548, 235.5, 259.5, 22);
    const topLeftGloss = roundedSectorPath(540, 540, 429, 460, 236.5, 258.5, 16);
    const topRightMain = roundedSectorPath(540, 540, 424, 548, 280.5, 304.5, 22);
    const topRightGloss = roundedSectorPath(540, 540, 429, 460, 281.5, 303.5, 16);

    ["homeLeftArc", "selLeftArc", "obLeftArc"].forEach((id) => $(id)?.setAttribute("d", leftMain));
    ["homeLeftGloss", "selLeftGloss", "obLeftGloss"].forEach((id) => $(id)?.setAttribute("d", leftGloss));
    ["homeRightArc", "selRightArc", "obRightArc"].forEach((id) => $(id)?.setAttribute("d", rightMain));
    ["homeRightGloss", "selRightGloss", "obRightGloss"].forEach((id) => $(id)?.setAttribute("d", rightGloss));

    $("homeTopLeftArc").setAttribute("d", topLeftMain);
    $("homeTopLeftGloss").setAttribute("d", topLeftGloss);
    $("homeTopRightArc").setAttribute("d", topRightMain);
    $("homeTopRightGloss").setAttribute("d", topRightGloss);

    // Luminous octagonal C1+C2 center Game Hub shape + inner crystal rim
    const cOct = [
      [61, 4], [149, 4], [206, 61], [206, 149], [149, 206], [61, 206], [4, 149], [4, 61],
    ];
    const centerPath = $("centerHubPath");
    if (centerPath) {
      centerPath.setAttribute("d", roundedPolygonPath(cOct, 13));
    }
    const centerRim = $("centerHubRim");
    if (centerRim) {
      centerRim.setAttribute("d", roundedPolygonPath(insetPolygon(cOct, 6), 10));
    }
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
    const el = $("dxToast");
    el.textContent = msg;
    el.classList.remove("hidden");
    el.style.animation = "none";
    void el.offsetWidth;
    el.style.animation = "";
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 2500);
  }

  function triggerPrismWipe() {
    const ring = $("prismWipeRing");
    if (!ring) return;
    ring.classList.remove("fire");
    void ring.offsetWidth;
    ring.classList.add("fire");
  }

  function popBadge(id) {
    const el = $(id);
    if (!el) return;
    el.classList.remove("pop");
    void el.offsetWidth;
    el.classList.add("pop");
  }

  // Spawn a maimai-style crystal shockwave + 6 flying star sparks inside the circle viewport
  function spawnBurst(x, y, color = "#65f2df") {
    const layer = $("prismFxLayer");
    if (!layer) return;
    const ripple = document.createElement("div");
    ripple.className = "fx-ripple";
    ripple.style.left = `${x}px`;
    ripple.style.top = `${y}px`;
    ripple.style.setProperty("--fx-color", color);
    layer.appendChild(ripple);
    setTimeout(() => ripple.remove(), 560);

    const palette = [color, "#ffffff", "#eaabff", "#72bcfe", "#ffc5d5", "#fff29c"];
    for (let i = 0; i < 6; i++) {
      const ang = (Math.PI * 2 * i) / 6 + (Math.random() * 0.45 - 0.22);
      const dist = 62 + Math.random() * 44;
      const spark = document.createElement("div");
      spark.className = "fx-spark";
      spark.style.left = `${x}px`;
      spark.style.top = `${y}px`;
      spark.style.setProperty("--tx", `${Math.cos(ang) * dist}px`);
      spark.style.setProperty("--ty", `${Math.sin(ang) * dist}px`);
      spark.style.setProperty("--fx-color", palette[i % palette.length]);
      layer.appendChild(spark);
      setTimeout(() => spark.remove(), 600);
    }
  }

  const RING_FX_COORDS = {
    "#btnCarouselPrev": [127, 694, "#4ed0fc"],
    "#btnCarouselNext": [929, 694, "#4ed0fc"],
    "#btnHomePagePrev": [116, 684, "#4ed0fc"],
    "#btnHomePageNext": [940, 684, "#4ed0fc"],
    "#btnHomeMenu": [344, 972, "#4ed0fc"],
    "#btnBackHome": [344, 972, "#4ed0fc"],
    "#btnGoSelect": [712, 972, "#ff8b5c"],
    "#btnLaunchSelected": [712, 972, "#ff8b5c"],
    "#btnHomeCloseApp": [345, 84, "#ff6b8b"],
    "#btnHomeLaunchApp": [711, 84, "#3ee8be"],
    "#btnObBlue": [344, 972, "#4ed0fc"],
    "#btnObRed": [712, 972, "#ff8b5c"],
  };

  function flashButton(selector) {
    const el = document.querySelector(selector);
    if (!el) return;
    el.classList.add("pressed");
    setTimeout(() => el.classList.remove("pressed"), 180);
    const fx = RING_FX_COORDS[selector];
    if (fx) spawnBurst(fx[0], fx[1], fx[2]);
  }

  function setPage(page) {
    const target = page === "select" ? "select" : page === "onboard" ? "onboard" : "home";
    const changed = state.page !== target;
    if (changed) {
      resetArmedCmd();
      cancelPendingHomeFlip();
      state.lastPageChangeTs = performance.now();
    }
    state.page = target;
    // Clear any focused button so Enter/Space never accidentally re-triggers a previous button
    if (document.activeElement && typeof document.activeElement.blur === "function") {
      document.activeElement.blur();
    }
    $("viewHome").classList.toggle("active", state.page === "home");
    $("viewSelect").classList.toggle("active", state.page === "select");
    $("viewOnboard")?.classList.toggle("active", state.page === "onboard");
    if (changed) {
      triggerPrismWipe();
      if (state.page === "home") {
        // Replay crisp staggered tile entrance
        document.querySelectorAll("#homeAppGrid .mai-zone-tile").forEach((t) => {
          t.classList.remove("tile-enter");
          void t.offsetWidth;
          t.classList.add("tile-enter");
        });
      }
    }
    if (state.page === "select") renderCarousel();
    if (state.page === "onboard") renderOnboardingStep();
    if (state.practiceActive) {
      if (state.practiceStep === 2 && state.page === "select") {
        advancePracticeTour(3);
      } else if (state.practiceStep === 3 && state.page === "home") {
        completePracticeTour();
      } else {
        renderPracticeTour();
      }
    }
  }
  window.__setDesktopPage = setPage;

  // ===== Live Non-Blocking Post-Onboarding Interactive Practice Tour =====
  const PRACTICE_STEPS = [
    {
      badge: "实操引导 1/4",
      hint: "支持外键、内屏触控或点击 · 随时可点右侧跳过",
      text: "按 3 号键 / 6 号键（或轻触左右蓝箭头）翻到「快捷指令」页",
      targets: ["#btnHomePagePrev", "#btnHomePageNext"],
    },
    {
      badge: "实操引导 2/4",
      hint: "这里可以一键退出本软件、关机、重启或归位窗口",
      text: "已进入快捷指令页！再按一次 3 / 6 号键翻回「桌面软件」页",
      targets: ["#btnHomePagePrev", "#btnHomePageNext"],
    },
    {
      badge: "实操引导 3/4",
      hint: "中心游戏库在主页翻页时始终保持不动",
      text: "轻触正中「游戏库（C1·C2）」或按 4 号键（开始）进入选游戏页",
      targets: ["#maiCenterHub", "#btnGoSelect"],
    },
    {
      badge: "实操引导 4/4",
      hint: "选游戏页用 6/3 号键切换、4 号键启动",
      text: "按 5 号键（返回）回到主页即可完成引导，随时按 5 号键打开系统菜单",
      targets: ["#btnBackHome"],
    },
  ];

  function clearPracticeHighlights() {
    document.querySelectorAll(".practice-pulse").forEach((el) => el.classList.remove("practice-pulse"));
  }

  function renderPracticeTour() {
    const banner = $("practiceBanner");
    clearPracticeHighlights();
    const st = state.lastStatus;
    const blocked = !!(st && (st.panel_open || st.calibration_open || st.mode !== "debug"));
    if (!state.practiceActive || state.page === "onboard" || blocked) {
      banner?.classList.add("hidden");
      return;
    }
    // Keep practice step aligned if user navigated to another page out of order
    if ((state.practiceStep === 0 || state.practiceStep === 1) && state.page === "select") {
      state.practiceStep = 3;
    }
    const cfg = PRACTICE_STEPS[state.practiceStep];
    if (!cfg) {
      banner?.classList.add("hidden");
      return;
    }
    banner?.classList.remove("hidden");
    if ($("practiceStepBadge")) $("practiceStepBadge").textContent = cfg.badge;
    if ($("practiceSubHint")) $("practiceSubHint").textContent = cfg.hint;
    if ($("practiceText")) $("practiceText").textContent = cfg.text;
    cfg.targets.forEach((sel) => {
      document.querySelector(sel)?.classList.add("practice-pulse");
    });
  }

  function startPracticeTour() {
    state.practiceActive = true;
    state.practiceStep = 0;
    if (state.page !== "home") setPage("home");
    if (state.homeSubPage !== 0) {
      state.homeSubPage = 0;
      state.homeGridSig = "";
      renderHomeGrid();
    }
    renderPracticeTour();
  }

  function advancePracticeTour(nextStep) {
    state.practiceStep = nextStep;
    spawnBurst(528, 220, "#65f2df");
    renderPracticeTour();
  }

  function stopPracticeTour(skipped = false) {
    state.practiceActive = false;
    state.practiceStep = 0;
    clearPracticeHighlights();
    $("practiceBanner")?.classList.add("hidden");
    if (skipped) showToast("已跳过实操引导，随时可在「菜单 → 系统设置」重看");
  }

  function completePracticeTour() {
    state.practiceActive = false;
    state.practiceStep = 0;
    clearPracticeHighlights();
    $("practiceBanner")?.classList.add("hidden");
    spawnBurst(360, 360, "#65f2df");
    spawnBurst(696, 360, "#ff99c0");
    spawnBurst(528, 528, "#eaabff");
    showToast("✦ 实操引导完成！祝游玩愉快");
  }

  function renderOnboardingStep() {
    const step = state.onboardingStep;
    const dots = document.querySelectorAll("#obDots .ob-dot");
    dots.forEach((d, idx) => {
      d.classList.toggle("active", idx === step);
      d.classList.toggle("done", idx < step);
    });
    const title = $("obTitle");
    const desc = $("obDesc");
    const body = $("obBody");
    const hint = $("obHint");
    const blueTxt = $("obBlueText");
    const redTxt = $("obRedText");

    if (step === 0) {
      title.textContent = "欢迎使用 Maimai-Win-Launcher";
      desc.textContent = "外圈 1~8 号实体键与内圈 A1~A8 触摸分区完全同步，全程无需鼠标即可操作。";
      body.innerHTML = `
        <div class="ob-tips-grid">
          <div class="ob-tip-item"><span class="ob-key-cap pink">8号键 / A8</span><span class="ob-tip-text">关闭当前运行的软件或菜单</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap mint">1号键 / A1</span><span class="ob-tip-text">打开选中软件 / 执行快捷指令</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap">6·3号键 / A6·A3</span><span class="ob-tip-text">主页翻到快捷指令(退出/关机/重启) · 切游戏/菜单页</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap coral">4号键 / A4</span><span class="ob-tip-text">确认操作 / 启动选中的游戏</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap">5号键 / A5</span><span class="ob-tip-text">打开系统菜单 / 返回上一页</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap coral">C1·C2 中心</span><span class="ob-tip-text">轻触正中八边形直达游戏库（翻页不动）</span></div>
        </div>`;
      hint.textContent = "按蓝键（5号键 / A5）跳过，按橙红键（4号键 / A4）下一步";
      blueTxt.textContent = "跳过引导";
      redTxt.textContent = "下一步";
    } else if (step === 1) {
      const existingCount = (state.apps || []).length;
      title.textContent = existingCount > 0 ? "主页软件（已有配置保护）" : "初始化主页软件";
      desc.textContent = existingCount > 0
        ? `当前主页已配置 ${existingCount} 个软件。重看引导不会误删现有配置，你可以直接保留或追加桌面快捷方式。`
        : "要把 Windows 桌面上的快捷方式自动扫描导入主页，还是先全部留空自己添加？";
      const sc = state.desktopShortcuts || [];
      const tags = sc.length
        ? sc.slice(0, 8).map((s) => `<span class="ob-preview-tag">${escapeHtml(s.name)}</span>`).join("")
        : `<span class="ob-preview-tag">暂未发现桌面快捷方式</span>`;
      body.innerHTML = `
        <div class="ob-preview-box">
          <div class="ob-preview-head">当前检测到 ${sc.length} 个 Windows 桌面快捷方式：</div>
          <div class="ob-preview-tags">${tags}${sc.length > 8 ? `<span class="ob-preview-tag">+ 其余 ${sc.length - 8} 个</span>` : ""}</div>
        </div>`;
      if (existingCount > 0) {
        hint.textContent = "蓝键 = 保留现有软件 ｜ 橙红键 = 追加扫描桌面快捷方式";
        blueTxt.textContent = "保留现有";
        redTxt.textContent = "追加桌面";
      } else {
        hint.textContent = "蓝键 = 全部留空 ｜ 橙红键 = 扫描桌面并导入";
        blueTxt.textContent = "全部留空";
        redTxt.textContent = "扫描桌面";
      }
    } else if (step === 2) {
      const autoOn = !!state.lastStatus?.autostart_enabled;
      title.textContent = "是否开启开机自启动？";
      desc.textContent = autoOn
        ? "当前已开启开机自启动，机台通电进入 Windows 桌面时会自动静默启动本外壳。"
        : "开启后，机台通电进入 Windows 桌面时会自动静默启动本外壳，无需手动打开。";
      body.innerHTML = `
        <div class="ob-preview-box" style="text-align:center;align-items:center;">
          <div class="ob-preview-head">推荐机台环境开启 · 随时可在「菜单 → 系统设置」中调整</div>
          <div style="font-size:13.5px;font-weight:700;color:#536685;">启动游戏时会自动还原完整全屏并彻底释放触摸串口与 USB 句柄</div>
        </div>`;
      hint.textContent = autoOn
        ? "蓝键 = 保持当前设置 ｜ 橙红键 = 保持开启并继续"
        : "蓝键 = 暂不开启 ｜ 橙红键 = 开启开机自启";
      blueTxt.textContent = autoOn ? "保持不变" : "暂不自启";
      redTxt.textContent = autoOn ? "继续" : "开启自启";
    } else {
      title.textContent = "基础配置已完成";
      desc.textContent = "接下来可以花 15 秒亲手试一遍主页翻页（快捷指令）和进游戏库，也可以直接跳过进入桌面。";
      const ts = state.lastStatus?.touch_sensor || {};
      const touchDesc = ts.connected ? `${ts.port} 已连接` : `${ts.port || "COM3"} 待机`;
      body.innerHTML = `
        <div class="ob-tips-grid">
          <div class="ob-tip-item"><span class="ob-key-cap mint">快捷指令</span><span class="ob-tip-text">主页 6/3 号键翻转直达退出/关机/重启</span></div>
          <div class="ob-tip-item"><span class="ob-key-cap">触屏</span><span class="ob-tip-text">${escapeHtml(touchDesc)} · 游戏前自动释放</span></div>
        </div>`;
      hint.textContent = "蓝键 = 跳过实操直接进入 ｜ 橙红键 = 开始 15 秒实操体验";
      blueTxt.textContent = "直接进入";
      redTxt.textContent = "实操体验";
    }
  }

  async function finishOnboarding(startPractice = false) {
    if (state.onboardingBusy) return;
    state.onboardingBusy = true;
    try {
      await api("/api/config", "PUT", { onboarding_completed: true });
      state.onboardingActive = false;
      setPage("home");
      if (startPractice) {
        startPracticeTour();
      }
    } catch (e) {
      showToast(e.message || "保存引导完成状态失败，请重试");
    } finally {
      state.onboardingBusy = false;
    }
  }

  async function handleOnboardingChoice(choice) {
    // choice: "blue" (left 5号键 / A5) or "red" (right 4号键 / A4)
    if (state.onboardingBusy) return;
    const step = state.onboardingStep;
    if (step === 0) {
      if (choice === "blue") {
        await finishOnboarding(false);
        return;
      }
      state.onboardingBusy = true;
      try {
        if (!state.shortcutsLoaded) {
          const res = await api("/api/desktop-shortcuts");
          state.desktopShortcuts = res.shortcuts || [];
          state.shortcutsLoaded = true;
        }
        state.onboardingStep = 1;
        renderOnboardingStep();
      } catch (e) {
        state.onboardingStep = 1;
        renderOnboardingStep();
        showToast("扫描桌面快捷方式失败，仍可选择留空或重试");
      } finally {
        state.onboardingBusy = false;
      }
      return;
    }
    if (step === 1) {
      state.onboardingBusy = true;
      try {
        const hasExisting = (state.apps || []).length > 0;
        if (choice === "blue") {
          if (hasExisting) {
            showToast(`已保留现有 ${state.apps.length} 个主页软件`);
          } else {
            await api("/api/config", "PUT", { desktop_apps: [] });
            showToast("已留空主页，随时可点 + 添加");
          }
        } else {
          const res = await api("/api/desktop-apps/import-desktop", "POST", { replace: !hasExisting });
          state.iconVersion = Date.now();
          showToast(hasExisting
            ? `已追加桌面快捷方式（当前共 ${(res.apps || []).length} 个）`
            : `已导入 ${(res.apps || []).length} 个桌面软件`);
        }
        state.onboardingStep = 2;
        renderOnboardingStep();
      } catch (e) {
        showToast(e.message || "应用软件设置失败，请重试");
      } finally {
        state.onboardingBusy = false;
      }
      return;
    }
    if (step === 2) {
      state.onboardingBusy = true;
      try {
        const autoOn = !!state.lastStatus?.autostart_enabled;
        if (choice === "red" && !autoOn) {
          await api("/api/autostart", "POST", { enabled: true });
          showToast("已开启开机自启动");
        } else if (choice === "blue" && !autoOn) {
          showToast("已跳过开机自启动");
        } else {
          showToast("已保持当前开机自启设置");
        }
        state.onboardingStep = 3;
        renderOnboardingStep();
      } catch (e) {
        showToast(e.message || "设置开机自启动失败，可重试或选暂不开启");
      } finally {
        state.onboardingBusy = false;
      }
      return;
    }
    await finishOnboarding(choice === "red");
  }

  function updateClock() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const dateStr = `${now.getMonth() + 1}月${now.getDate()}日 · ${WEEKDAYS[now.getDay()]}`;
    $("bigTime").innerHTML = `${hh}<span class="clock-colon">:</span>${mm}`;
    $("bigDate").textContent = dateStr;
    if ($("secBigTime")) $("secBigTime").textContent = `${hh}:${mm}`;
    if ($("secBigDate")) $("secBigDate").textContent = dateStr;
  }

  function fitLogicalStage(logicalScreen, isDual = false, primarySide = "left") {
    const singleW = logicalScreen?.width || 1080;
    const sh = logicalScreen?.height || 1920;
    const sw = isDual ? singleW * 2 : singleW;
    const vw = window.innerWidth || sw;
    const vh = window.innerHeight || sh;
    const scale = Math.min(vw / sw, vh / sh);
    const ox = Math.floor((vw - sw * scale) / 2);
    const oy = Math.floor((vh - sh * scale) / 2);
    const stage = $("logicalStage");
    stage.style.width = `${sw}px`;
    stage.style.height = `${sh}px`;
    stage.style.transform = `translate(${ox}px, ${oy}px) scale(${scale})`;

    const pHalf = $("primaryHalf");
    const sHalf = $("secondaryHalf");
    if (pHalf) {
      pHalf.style.width = `${singleW}px`;
      pHalf.style.height = `${sh}px`;
      pHalf.style.left = (isDual && primarySide === "right") ? `${singleW}px` : "0px";
    }
    if (sHalf) {
      sHalf.classList.toggle("hidden", !isDual);
      sHalf.style.width = `${singleW}px`;
      sHalf.style.height = `${sh}px`;
      sHalf.style.left = (isDual && primarySide === "right") ? "0px" : `${singleW}px`;
    }
  }

  function applyGeometry(cfg, st = null) {
    if (!cfg) return;
    const isDual = !!(st?.is_dual_screen || st?.zones?.is_dual_screen);
    const primarySide = st?.dual_primary_side || st?.zones?.primary_side || cfg.dual_primary_side || "left";
    state.isDualScreen = isDual;
    state.primarySide = primarySide;
    fitLogicalStage(cfg.screen, isDual, primarySide);
    const tf = cfg.top_zone;
    const bc = cfg.bottom_circle;
    const dockH = cfg.dock_bar?.height || 56;
    if (tf) {
      const topEl = $("topScreen");
      topEl.style.left = `${tf.x}px`;
      topEl.style.top = `${tf.y}px`;
      topEl.style.width = `${tf.width}px`;
      topEl.style.height = `${tf.height}px`;
      topEl.style.paddingTop = `${dockH + 14}px`;
      const secTop = $("secTopScreen");
      if (secTop) {
        secTop.style.left = `${tf.x}px`;
        secTop.style.top = `${tf.y}px`;
        secTop.style.width = `${tf.width}px`;
        secTop.style.height = `${tf.height}px`;
        secTop.style.paddingTop = `18px`;
      }
    }
    if (bc) {
      const d = bc.radius * 2;
      [$("circleScreen"), $("secCircleScreen")].forEach((cEl) => {
        if (!cEl) return;
        cEl.style.left = `${bc.cx - bc.radius}px`;
        cEl.style.top = `${bc.cy - bc.radius}px`;
        cEl.style.width = `${d}px`;
        cEl.style.height = `${d}px`;
      });
    }
  }

  function formatUptime(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return h > 0 ? `${h}h ${m}m` : `${m}m`;
  }

  function renderSystemMetrics(m, st) {
    if (!m || typeof m !== "object") return;
    const cpu = Number(m.cpu_percent ?? 0);
    const mem = Number(m.memory_percent ?? 0);
    const netText = m.network_online ? (m.network_type || "在线") : "离线";
    if ($("chipCpu")) $("chipCpu").textContent = `${Math.round(cpu)}%`;
    if ($("chipMem")) $("chipMem").textContent = `${Math.round(mem)}%`;
    if ($("chipNet")) $("chipNet").textContent = netText;

    if ($("secCpuVal")) $("secCpuVal").textContent = `${cpu.toFixed(1)}%`;
    if ($("secMemVal")) $("secMemVal").textContent = `${mem.toFixed(1)}%`;
    if ($("secMemDetail")) $("secMemDetail").textContent = `${m.memory_used_gb ?? "--"} / ${m.memory_total_gb ?? "--"} GB`;
    if ($("secNetVal")) $("secNetVal").textContent = netText;
    if ($("secNetSub")) $("secNetSub").textContent = m.network_online ? "连接正常" : "未联网";
    if ($("secUptimeVal")) $("secUptimeVal").textContent = formatUptime(m.uptime_seconds);
    if ($("secCpuBar")) $("secCpuBar").style.width = `${Math.min(100, Math.max(0, cpu))}%`;
    if ($("secMemBar")) $("secMemBar").style.width = `${Math.min(100, Math.max(0, mem))}%`;
    if ($("secCpuPct")) $("secCpuPct").textContent = `${Math.round(cpu)}%`;
    if ($("secMemPct")) $("secMemPct").textContent = `${Math.round(mem)}%`;

    if ($("secDeviceSummary") && st) {
      const devs = (st.hid_input?.connected_devices || []).map((d) => d.name || d.profile);
      const ts = st.touch_sensor || {};
      if (ts.connected) devs.unshift(`串口 ${ts.port}`);
      $("secDeviceSummary").textContent = devs.length ? devs.slice(0, 2).join(" · ") : "标准手台待机";
    }
  }

  function applyAppearance(appearance) {
    const ap = appearance || {};
    document.documentElement.setAttribute("data-theme", ap.theme || "sky_light");
    $("topClockBlock").classList.toggle("hidden", ap.show_top_clock === false);

    const wpPath = ap.wallpaper_path || "";
    const op = typeof ap.wallpaper_opacity === "number" ? ap.wallpaper_opacity : 0.4;
    const key = `${wpPath}|${op}`;
    if (key !== state.lastWallpaperKey) {
      state.lastWallpaperKey = key;
      if (!wpPath) {
        [$("wpTop"), $("wpCircle"), $("wpSecTop"), $("wpSecCircle")].filter(Boolean).forEach((el) => {
          el.style.backgroundImage = "none";
          el.style.opacity = "0";
        });
      } else {
        const wpUrl = `/api/wallpaper?t=${Date.now()}`;
        const probe = new Image();
        probe.onload = () => {
          if (state.lastWallpaperKey !== key) return;
          [$("wpTop"), $("wpCircle"), $("wpSecTop"), $("wpSecCircle")].filter(Boolean).forEach((el) => {
            el.style.backgroundImage = `url("${wpUrl}")`;
            el.style.opacity = String(op);
          });
        };
        probe.onerror = () => {
          if (state.lastWallpaperKey !== key) return;
          state.lastWallpaperKey = "";
          [$("wpTop"), $("wpCircle"), $("wpSecTop"), $("wpSecCircle")].filter(Boolean).forEach((el) => {
            el.style.backgroundImage = "none";
            el.style.opacity = "0";
          });
          showToast("自定义壁纸校验失败或无法读取，已回退默认背景");
        };
        probe.src = wpUrl;
      }
    }

    const logoVal = (ap.center_logo || "prism_star").trim() || "prism_star";
    if (logoVal !== state.lastLogoKey) {
      state.lastLogoKey = logoVal;
      const img = $("hubLogoImg");
      if (img) {
        if (BUILTIN_LOGOS[logoVal]) {
          img.src = BUILTIN_LOGOS[logoVal];
        } else {
          img.src = `/api/center-logo?t=${Date.now()}`;
          img.onerror = () => {
            img.onerror = null;
            img.src = BUILTIN_LOGOS.prism_star;
          };
        }
      }
    }
  }

  function resolveAppIconUrl(app) {
    const raw = (app.icon_path || "").trim();
    if (raw.startsWith("preset:")) {
      const key = raw.slice("preset:".length);
      if (BUILTIN_LOGOS[key]) return BUILTIN_LOGOS[key];
    }
    return `/api/desktop-apps/${encodeURIComponent(app.id)}/icon?v=${state.iconVersion}`;
  }

  function updateCenterHub() {
    const games = state.games || [];
    const titleEl = $("hubTitle");
    const hintEl = $("hubHint");
    if (titleEl) titleEl.textContent = "游戏库";
    if (hintEl) {
      hintEl.textContent = games.length ? `点击选游戏 · ${games.length} 款` : "点击添加游戏";
    }
  }

  function selectHomeSlot(idx, withBurst = false) {
    if (idx < 0 || idx >= state.homeItems.length) return;
    state.selectedHomeIdx = idx;
    document.querySelectorAll("#homeAppGrid .mai-zone-tile[data-slot-idx]").forEach((el) => {
      el.classList.toggle("selected", Number(el.dataset.slotIdx) === idx);
    });
    if (withBurst) {
      const slot = HOME_TOUCH_SLOTS[idx];
      if (slot) spawnBurst(slot.cx, slot.cy, "#65f2df");
    }
  }

  async function launchHomeItem(item) {
    if (!item) {
      showToast("请先轻触选择一个软件");
      return;
    }
    try {
      await api(`/api/desktop-apps/${encodeURIComponent(item.id)}/launch`, "POST");
      showToast(`已打开 ${item.name}`);
    } catch (e) {
      showToast(e.message);
    }
  }

  async function closeCurrentHomeApp() {
    try {
      const res = await api("/api/windows");
      const wins = (res.windows || []).filter((w) => !w.is_minimized || w.is_foreground);
      const allWins = wins.length ? wins : (res.windows || []);
      if (!allWins.length) {
        showToast("当前没有可关闭的运行窗口");
        return;
      }
      // Prefer closing a window matching the selected .exe software; otherwise only close the active foreground window (never an arbitrary background window!)
      const sel = state.homeItems[state.selectedHomeIdx];
      let target = null;
      if (sel && sel.path) {
        const exe = sel.path.split(/[\\/]/).pop().toLowerCase();
        if (exe.endsWith(".exe")) {
          target = allWins.find((w) => (w.process_name || "").toLowerCase() === exe);
        }
      }
      if (!target) {
        target = allWins.find((w) => w.is_foreground) || null;
      }
      if (!target) {
        showToast(sel ? `未找到「${sel.name}」的运行窗口` : "当前没有前台窗口可关闭");
        return;
      }
      const closeRes = await api(`/api/windows/${target.hwnd}/close`, "POST");
      if (closeRes && closeRes.ok === false) {
        showToast(`未能关闭 ${target.title || target.process_name || "窗口"}`);
        return;
      }
      showToast(`已关闭 ${target.title || target.process_name || "当前软件"}`);
    } catch (e) {
      showToast(e.message || "关闭窗口失败");
    }
  }

  function currentHomeContextKey() {
    return `${state.page}:${state.homeSubPage}:${state.homeFlipGen}`;
  }

  function cancelPendingHomeFlip() {
    clearTimeout(state.homeFlipTimer);
    state.homeFlipTimer = null;
    state.homeFlipGen++;
    state.homeFlipping = false;
  }

  function resetArmedCmd() {
    clearTimeout(state.armedCmd.timer);
    state.armedCmd.id = null;
    state.armedCmd.armedAt = 0;
    state.armedCmd.expiresAt = 0;
    state.armedCmd.contextKey = "";
    state.armedCmd.timer = null;
    document.querySelectorAll("#homeAppGrid .mai-zone-tile.is-cmd.armed").forEach((el) => {
      el.classList.remove("armed");
      const cmd = QUICK_COMMANDS.find((c) => c.id === el.dataset.cmdId);
      const nameEl = el.querySelector(".dx-tile-name");
      if (cmd && nameEl) nameEl.textContent = cmd.name;
    });
  }

  function selectCmdSlot(idx, withBurst = false) {
    if (idx < 0 || idx >= QUICK_COMMANDS.length) return;
    if (state.selectedCmdIdx !== idx) resetArmedCmd();
    state.selectedCmdIdx = idx;
    document.querySelectorAll("#homeAppGrid .mai-zone-tile[data-cmd-idx]").forEach((el) => {
      el.classList.toggle("selected", Number(el.dataset.cmdIdx) === idx);
    });
    if (withBurst) {
      const slot = HOME_TOUCH_SLOTS[idx];
      if (slot) spawnBurst(slot.cx, slot.cy, "#ff99c0");
    }
  }

  async function executeQuickCommand(cmd, idx = null) {
    if (!cmd || state.homeFlipping || state.page !== "home" || state.homeSubPage !== 1 || state.cmdExecuting) return;
    if (state.practiceActive && cmd.confirm) {
      showToast("实操引导中已临时锁定危险指令，点击「跳过引导」即可退出引导");
      return;
    }
    const prevArmedId = state.armedCmd.id;
    const prevArmedAt = state.armedCmd.armedAt;
    const prevExpiresAt = state.armedCmd.expiresAt;
    const prevCtx = state.armedCmd.contextKey;
    const ctxKey = currentHomeContextKey();
    const now = performance.now();

    if (idx !== null && state.selectedCmdIdx !== idx) {
      selectCmdSlot(idx, false);
    }

    if (cmd.confirm) {
      const isValidArmed = (prevArmedId === cmd.id && prevCtx === ctxKey && now <= prevExpiresAt);
      if (!isValidArmed) {
        resetArmedCmd();
        state.armedCmd.id = cmd.id;
        state.armedCmd.armedAt = now;
        state.armedCmd.expiresAt = now + 4000;
        state.armedCmd.contextKey = ctxKey;
        const tile = document.querySelector(`#homeAppGrid .mai-zone-tile[data-cmd-id="${cmd.id}"]`);
        if (tile) {
          tile.classList.add("armed");
          const nameEl = tile.querySelector(".dx-tile-name");
          if (nameEl) nameEl.textContent = cmd.confirmLabel || "确认执行?";
        }
        showToast(`再次点击「${cmd.name}」或按 1 号键确认执行`);
        state.armedCmd.timer = setTimeout(resetArmedCmd, 4000);
        return;
      }
      // Enforce 450ms minimum human separation between arm and confirm so dual-channel echoes can NEVER penetrate!
      if (now - prevArmedAt < 450) {
        return;
      }
    }

    resetArmedCmd();
    state.cmdExecuting = true;
    const slot = HOME_TOUCH_SLOTS[idx ?? QUICK_COMMANDS.findIndex((c) => c.id === cmd.id)];
    if (slot) spawnBurst(slot.cx, slot.cy, "#ff99c0");
    try {
      if (cmd.id === "quit") {
        showToast("正在安全还原桌面并退出本软件...");
        await api("/api/app/quit", "POST");
      } else if (cmd.id === "gather") {
        const z = state.lastStatus?.work_area_zone || "circle_4_3";
        await api("/api/actions/gather", "POST", { zone: z === "top" ? "circle_4_3" : z, tile: false, only_occluded: false });
        showToast("已将所有窗口归位到圆屏安全区");
      } else if (cmd.id === "show_desktop") {
        await api("/api/actions/show-desktop", "POST");
        showToast("已最小化全部窗口并显示桌面");
      } else if (cmd.id === "mute") {
        await api("/api/system/volume", "POST", { action: "mute" });
        showToast("已切换系统静音状态");
      } else if (cmd.id === "recover") {
        await api("/api/actions/emergency-recover", "POST");
        showToast("已恢复 Windows 原生任务栏与工作区");
      } else if (cmd.id === "lock") {
        await api("/api/system/power", "POST", { action: "lock", confirm: true });
      } else if (cmd.id === "restart") {
        showToast("正在重启电脑...");
        await api("/api/system/power", "POST", { action: "restart", confirm: true });
      } else if (cmd.id === "shutdown") {
        showToast("正在关闭电脑...");
        await api("/api/system/power", "POST", { action: "shutdown", confirm: true });
      }
    } catch (e) {
      showToast(e.message || `${cmd.name} 执行失败`);
    } finally {
      setTimeout(() => { state.cmdExecuting = false; }, 220);
    }
  }

  function updateHomeSubPageChrome() {
    const isCmd = state.homeSubPage === 1;
    const pill = $("homePagePill");
    if (pill) pill.classList.toggle("is-cmd", isCmd);
    $("homeDot0")?.classList.toggle("active", !isCmd);
    $("homeDot1")?.classList.toggle("active", isCmd);
    if ($("homePageLabel")) $("homePageLabel").textContent = isCmd ? "快捷指令" : "桌面软件";
    if ($("homeTopLeftText")) $("homeTopLeftText").textContent = isCmd ? "返回软件" : "关闭软件";
    if ($("homeTopRightText")) $("homeTopRightText").textContent = isCmd ? "执行指令" : "打开软件";
  }

  function flipHomeSubPage(dir = 1) {
    if (state.homeFlipping || state.page !== "home") return;
    state.homeFlipping = true;
    const gen = ++state.homeFlipGen;
    resetArmedCmd();
    const outCls = dir >= 0 ? "flip-out-next" : "flip-out-prev";
    const inCls = dir >= 0 ? "flip-in-next" : "flip-in-prev";

    // Center Game Hub stays 100% stationary, emitting only a subtle PRiSM axis glow!
    const hub = $("maiCenterHub");
    if (hub) {
      hub.classList.remove("hub-flip-pulse");
      void hub.offsetWidth;
      hub.classList.add("hub-flip-pulse");
    }

    const oldTiles = document.querySelectorAll("#homeAppGrid .mai-zone-tile");
    oldTiles.forEach((t) => {
      t.classList.remove("tile-enter", "flip-in-next", "flip-in-prev");
      t.classList.add(outCls);
    });

    clearTimeout(state.homeFlipTimer);
    state.homeFlipTimer = setTimeout(() => {
      try {
        if (gen !== state.homeFlipGen || state.page !== "home") return;
        state.homeSubPage = state.homeSubPage === 0 ? 1 : 0;
        state.homeGridSig = "";
        renderHomeGrid(inCls);
        if (state.practiceActive) {
          if (state.practiceStep === 0 && state.homeSubPage === 1) {
            advancePracticeTour(1);
          } else if (state.practiceStep === 1 && state.homeSubPage === 0) {
            advancePracticeTour(2);
          }
        }
      } finally {
        if (gen === state.homeFlipGen) {
          state.homeFlipping = false;
          state.homeFlipTimer = null;
        }
      }
    }, 190);
  }

  function renderHomeGrid(animClass = "tile-enter") {
    const grid = $("homeAppGrid");
    updateCenterHub();
    updateHomeSubPageChrome();

    if (state.homeSubPage === 1) {
      const sig = "cmd_ring";
      if (sig === state.homeGridSig && grid.querySelectorAll(".mai-zone-tile.is-cmd").length === QUICK_COMMANDS.length) {
        return;
      }
      state.homeGridSig = sig;
      grid.querySelectorAll(".mai-zone-tile").forEach((el) => el.remove());

      const tilesHtml = [];
      for (let i = 0; i < QUICK_COMMANDS.length; i++) {
        const slot = HOME_TOUCH_SLOTS[i]; // B1..B8 exact maimai lotus petals
        const cmd = QUICK_COMMANDS[i];
        const posStyle = `left:${slot.left}px;top:${slot.top}px;width:${slot.w}px;height:${slot.h}px;--i:${i};`;
        const contentPos = `left:${slot.localCx.toFixed(1)}px;top:${slot.localCy.toFixed(1)}px;`;
        const pathD = roundedPolygonPath(slot.localPts, 10);
        const rimD = roundedPolygonPath(insetPolygon(slot.localPts, 4.5), 7);
        const shapeSvg = `<svg class="mai-tile-shape" viewBox="0 0 ${slot.w} ${slot.h}" aria-hidden="true"><path class="tile-bg" d="${pathD}"/><path class="tile-rim" d="${rimD}"/></svg>`;
        const isSel = i === state.selectedCmdIdx ? " selected" : "";
        const isArmed = state.armedCmd.id === cmd.id ? " armed" : "";
        const label = isArmed ? (cmd.confirmLabel || "确认执行?") : cmd.name;
        tilesHtml.push(`
          <button class="mai-zone-tile is-cmd ${animClass}${isSel}${isArmed}" style="${posStyle}" data-cmd-idx="${i}" data-cmd-id="${cmd.id}" data-zone="${slot.zone}" title="${slot.zone} · ${cmd.name}">
            ${shapeSvg}
            <div class="mai-tile-content" style="${contentPos}">
              <div class="cmd-tile-icon" style="background:${cmd.color};">${cmd.icon}</div>
              <div class="dx-tile-name">${escapeHtml(label)}</div>
            </div>
          </button>`);
      }
      grid.insertAdjacentHTML("beforeend", tilesHtml.join(""));
      return;
    }

    // Page 0: Desktop Apps — B1..B8 first, then E1..E8 overflow; Center C (C1+C2) is dedicated to Games!
    const shown = (state.apps || []).slice(0, HOME_TOUCH_SLOTS.length).map((a) => ({
      kind: "app",
      id: a.id,
      name: a.name,
      path: a.path,
      icon_path: a.icon_path || "",
    }));
    state.homeItems = shown;
    if (state.selectedHomeIdx >= shown.length) state.selectedHomeIdx = Math.max(0, shown.length - 1);

    const sig = JSON.stringify(["app_ring", shown, state.iconVersion]);
    if (sig === state.homeGridSig && grid.querySelectorAll(".mai-zone-tile").length > 0) {
      return;
    }
    state.homeGridSig = sig;

    // Remove only dynamic B/E tiles while keeping permanent center C (#maiCenterHub) intact!
    grid.querySelectorAll(".mai-zone-tile").forEach((el) => el.remove());

    // Ring-by-ring progressive backdrop reveal: show one full symmetrical sensor ring at a time!
    const renderCount = getVisibleSlotCount(shown.length);

    const tilesHtml = [];
    for (let i = 0; i < renderCount; i++) {
      const slot = HOME_TOUCH_SLOTS[i];
      const posStyle = `left:${slot.left}px;top:${slot.top}px;width:${slot.w}px;height:${slot.h}px;--i:${i};`;
      const contentPos = `left:${slot.localCx.toFixed(1)}px;top:${slot.localCy.toFixed(1)}px;`;
      const cornerR = slot.kind === "square" ? 13 : slot.kind === "diamond" ? 12 : 10;
      const pathD = roundedPolygonPath(slot.localPts, cornerR);
      const rimD = roundedPolygonPath(insetPolygon(slot.localPts, 4.5), Math.max(6, cornerR - 3));
      const ringCls = (slot.ring === "E" ? " is-e" : "") + (slot.kind === "diamond" ? " is-diamond" : "");
      const shapeSvg = `<svg class="mai-tile-shape" viewBox="0 0 ${slot.w} ${slot.h}" aria-hidden="true"><path class="tile-bg" d="${pathD}"/><path class="tile-rim" d="${rimD}"/></svg>`;

      if (i < shown.length) {
        const item = shown[i];
        const isSel = i === state.selectedHomeIdx ? " selected" : "";
        const iconUrl = resolveAppIconUrl(item);
        const initial = escapeHtml((item.name || "A").slice(0, 1));
        tilesHtml.push(`
          <button class="mai-zone-tile${ringCls} ${animClass}${isSel}" style="${posStyle}" data-slot-idx="${i}" data-zone="${slot.zone}" data-id="${escapeHtml(item.id)}" title="${slot.zone} · ${escapeHtml(item.path)}">
            ${shapeSvg}
            <div class="mai-tile-content" style="${contentPos}">
              <div class="dx-tile-icon" data-fallback-letter="${initial}">
                <img class="dx-real-icon" src="${iconUrl}" alt="${escapeHtml(item.name)}" />
              </div>
              <div class="dx-tile-name">${escapeHtml(item.name)}</div>
            </div>
          </button>`);
      } else if (i === shown.length) {
        // Next available slot inside the active ring shows a crisp "+" add button on matching white backdrop
        tilesHtml.push(`
          <button class="mai-zone-tile${ringCls} add-tile ${animClass}" style="${posStyle}" id="btnHomeAddTile" data-zone="${slot.zone}" title="${slot.zone} · 添加软件">
            ${shapeSvg}
            <div class="mai-tile-content" style="${contentPos}">
              <div class="dx-tile-icon fallback-badge">+</div>
              <div class="dx-tile-name">添加软件</div>
            </div>
          </button>`);
      } else {
        // Remaining slots of the currently revealed ring render clean empty frosted white backdrops for full symmetry
        tilesHtml.push(`
          <button class="mai-zone-tile${ringCls} empty-backdrop ${animClass}" style="${posStyle}" data-add-slot="1" data-zone="${slot.zone}" title="${slot.zone} · 空槽位（点击添加软件）">
            <svg class="mai-tile-shape" viewBox="0 0 ${slot.w} ${slot.h}" aria-hidden="true"><path class="tile-bg" d="${pathD}"/></svg>
          </button>`);
      }
    }

    grid.insertAdjacentHTML("beforeend", tilesHtml.join(""));
    grid.querySelectorAll("img.dx-real-icon").forEach((img) => {
      img.addEventListener("error", () => {
        const box = img.parentElement;
        if (!box) return;
        box.classList.add("fallback-badge");
        box.textContent = box.dataset.fallbackLetter || "A";
      }, { once: true });
    });
  }

  function getCarouselItems() {
    const list = (state.games || []).map((g, idx) => ({
      ...g,
      _isAddPlaceholder: false,
      _fallbackColor: SOLID_COVERS[idx % SOLID_COVERS.length],
    }));
    if (list.length === 0) {
      list.push({
        id: "__add_game__",
        name: "添加新游戏",
        subtitle: "支持任意 .exe / .bat / .lnk",
        tag: "NEW",
        path: "",
        _isAddPlaceholder: true,
        _fallbackColor: "#2aa6f5",
      });
    }
    return list;
  }

  function computeSlotOffset(idx, selected, total) {
    if (total <= 1) return 0;
    let diff = idx - selected;
    if (total >= 5) {
      if (diff > total / 2) diff -= total;
      if (diff < -total / 2) diff += total;
    }
    if (diff < -2 || diff > 2) return "hidden";
    return String(diff);
  }

  function renderCarousel(animateBadge = false) {
    const stage = $("carouselStage");
    const items = getCarouselItems();
    const total = items.length;
    if (state.selectedIndex >= total) state.selectedIndex = 0;
    if (state.selectedIndex < 0) state.selectedIndex = total - 1;

    $("selectIndexBadge").textContent = String(state.selectedIndex + 1).padStart(2, "0");
    if (animateBadge) popBadge("selectIndexBadge");

    const sig = JSON.stringify(items.map((g) => [g.id, g.name, g.subtitle, g.tag, g.path, g.cover_path, state.coverVersion]));
    if (sig !== state.carouselSig || stage.children.length !== total) {
      state.carouselSig = sig;
      stage.innerHTML = items
        .map((g, idx) => {
          const slot = computeSlotOffset(idx, state.selectedIndex, total);
          const exeName = g.path ? g.path.split(/[\\/]/).pop() : "尚未指定可执行文件";
          const coverUrl = g.cover_path
            ? `/api/games/${encodeURIComponent(g.id)}/cover?v=${state.coverVersion}`
            : "";
          const coverStyle = `background-color:${g._fallbackColor};`;
          const coverImg = coverUrl
            ? `<img class="game-cover-img" src="${coverUrl}" alt="" style="position:absolute;inset:0;width:100%;height:100%;object-fit:cover;" />`
            : "";
          const emblem = `<span class="game-cover-emblem">${escapeHtml(g._isAddPlaceholder ? "+" : (g.name || "G").slice(0, 1))}</span>`;

          return `
            <div class="game-card" data-idx="${idx}" data-slot="${slot}" data-game-id="${escapeHtml(g.id)}">
              <span class="game-dx-tab">${escapeHtml(g.tag || "DX")}</span>
              <div class="game-card-inner">
                <div class="game-cover-box" style="${coverStyle}">${emblem}${coverImg}</div>
                <div class="game-title-band">
                  <div class="game-title-text">${escapeHtml(g.name)}</div>
                  <div class="game-sub-text">${escapeHtml(g.subtitle || exeName)}</div>
                </div>
                <div class="game-foot-band">
                  <span class="game-exe-label" title="${escapeHtml(g.path)}">${escapeHtml(exeName)}</span>
                  ${g._isAddPlaceholder ? "" : `<button class="game-edit-btn" data-edit-game="${escapeHtml(g.id)}">配置</button>`}
                </div>
              </div>
            </div>`;
        })
        .join("");
      stage.querySelectorAll("img.game-cover-img").forEach((img) => {
        img.addEventListener("error", () => img.remove(), { once: true });
      });
      return;
    }

    // Persistent DOM update -> silky 60fps 3D spring transitions without wrap-around cross-flight!
    const cards = stage.querySelectorAll(".game-card");
    cards.forEach((card, idx) => {
      card.classList.remove("launching");
      const prevSlot = card.dataset.slot;
      const nextSlot = computeSlotOffset(idx, state.selectedIndex, total);
      if (prevSlot === nextSlot) return;
      const pNum = prevSlot === "hidden" ? null : Number(prevSlot);
      const nNum = nextSlot === "hidden" ? null : Number(nextSlot);
      const isWrap = pNum !== null && nNum !== null && Math.abs(pNum - nNum) > 2;
      if (isWrap) {
        // Teleport off-edge wrap card cleanly so it never flies across the center!
        card.classList.add("no-trans");
        card.dataset.slot = nextSlot;
        void card.offsetWidth;
        card.classList.remove("no-trans");
      } else {
        card.dataset.slot = nextSlot;
      }
    });
  }

  function stepCarousel(delta) {
    const items = getCarouselItems();
    if (items.length <= 1) return;
    state.selectedIndex = (state.selectedIndex + delta + items.length) % items.length;
    renderCarousel(true);
  }

  async function launchSelectedGame() {
    if (state.launchingGame) return;
    const items = getCarouselItems();
    const cur = items[state.selectedIndex];
    if (!cur || cur._isAddPlaceholder) {
      await api("/api/panel/open", "POST", { tab: "start" });
      return;
    }
    state.launchingGame = true;
    const centerCard = document.querySelector('#carouselStage .game-card[data-slot="0"]');
    if (centerCard) {
      centerCard.classList.remove("launching");
      void centerCard.offsetWidth;
      centerCard.classList.add("launching");
      setTimeout(() => centerCard.classList.remove("launching"), 480);
    }
    spawnBurst(528, 470, "#ff99c0");
    try {
      await api(`/api/games/${encodeURIComponent(cur.id)}/launch`, "POST");
      showToast(`✦ 正在启动 ${cur.name} ...`);
    } catch (e) {
      showToast(e.message || "启动游戏失败");
      await api("/api/panel/open", "POST", { tab: "start" }).catch(() => {});
    } finally {
      state.launchingGame = false;
    }
  }

  // Unified handler for BOTH backend WS cabinet_button events AND direct keyboard fallback
  function handleRingAction(action) {
    const now = performance.now();
    // Per-action dedupe (never swallow distinct fast sequential keys like confirm -> back!)
    if (now - (state.lastActionByKey[action] || 0) < 130) return;
    state.lastActionByKey[action] = now;

    if (state.page === "onboard") {
      if (action === "back") {
        flashButton("#btnObBlue");
        handleOnboardingChoice("blue");
      } else if (action === "confirm") {
        flashButton("#btnObRed");
        handleOnboardingChoice("red");
      }
      return;
    }

    if (state.page === "select") {
      if (action === "left") {
        flashButton("#btnCarouselPrev");
        stepCarousel(-1);
      } else if (action === "right") {
        flashButton("#btnCarouselNext");
        stepCarousel(1);
      } else if (action === "back") {
        flashButton("#btnBackHome");
        setPage("home");
      } else if (action === "confirm") {
        // Prevent residual confirm/A4 right after entering Select page from immediately launching a game!
        if (now - state.lastPageChangeTs < 350) return;
        flashButton("#btnLaunchSelected");
        launchSelectedGame();
      }
    } else {
      // Block stale-page commands while 3D ring flip transaction is mid-flight!
      if (state.homeFlipping) return;
      if (action === "confirm") {
        flashButton("#btnGoSelect");
        setPage("select");
      } else if (action === "back") {
        resetArmedCmd();
        flashButton("#btnHomeMenu");
        api("/api/panel/open", "POST", { tab: "start" });
      } else if (action === "left") {
        flashButton("#btnHomePagePrev");
        flipHomeSubPage(-1);
      } else if (action === "right") {
        flashButton("#btnHomePageNext");
        flipHomeSubPage(1);
      } else if (action === "upper_left") {
        if (state.homeSubPage === 1) {
          selectCmdSlot((state.selectedCmdIdx - 1 + QUICK_COMMANDS.length) % QUICK_COMMANDS.length, true);
        } else if (state.homeItems.length) {
          selectHomeSlot((state.selectedHomeIdx - 1 + state.homeItems.length) % state.homeItems.length, true);
        }
      } else if (action === "upper_right") {
        if (state.homeSubPage === 1) {
          selectCmdSlot((state.selectedCmdIdx + 1) % QUICK_COMMANDS.length, true);
        } else if (state.homeItems.length) {
          selectHomeSlot((state.selectedHomeIdx + 1) % state.homeItems.length, true);
        }
      } else if (action === "home_close" || action === "top_left") {
        flashButton("#btnHomeCloseApp");
        if (state.homeSubPage === 1) {
          flipHomeSubPage(-1);
        } else {
          closeCurrentHomeApp();
        }
      } else if (action === "home_open" || action === "top_right") {
        flashButton("#btnHomeLaunchApp");
        if (state.homeSubPage === 1) {
          executeQuickCommand(QUICK_COMMANDS[state.selectedCmdIdx], state.selectedCmdIdx);
        } else {
          launchHomeItem(state.homeItems[state.selectedHomeIdx]);
        }
      }
    }
  }

  // Handle HDX 34-zone serial/USB touch events pushed from backend over /ws/events
  function handleTouchEvent(msg) {
    const pressed = Array.isArray(msg.pressed) ? msg.pressed : [];
    if (!pressed.length) return;

    // 1. Always give immediate visual PRiSM ripple feedback at every touched sensor zone
    pressed.forEach((zone) => {
      const pt = TOUCH_ZONE_FX[zone];
      if (pt) spawnBurst(pt[0], pt[1], zone.startsWith("C") ? "#eaabff" : "#65f2df");
    });

    const now = performance.now();
    // Record per-zone touch timestamp so synthetic browser click on the same tile within 450ms is deduplicated!
    pressed.forEach((z) => { state.lastTouchZoneTs[z] = now; });

    // Multi-zone priority (P2-11): on Home, if BOTH a B/E selection zone AND an A1/A8 execution zone are pressed in the same packet,
    // prioritize selection only so we never accidentally launch the previously selected app!
    const hasHomeSlotPress = state.page === "home" && pressed.some((z) => z in HOME_ZONE_TO_SLOT);

    // 2. Exact parity between outer physical buttons (1~8号键) and adjacent inner A1..A8 touch zones!
    if (!hasHomeSlotPress) {
      for (const z of pressed) {
        if (z in TOUCH_A_TO_ACTION) {
          if (now - state.lastTouchActionTs >= 180) {
            state.lastTouchActionTs = now;
            handleRingAction(TOUCH_A_TO_ACTION[z]);
          }
          return;
        }
      }
    }

    if (state.page === "onboard") {
      // Allow center C1/C2 touch to advance onboarding as well
      if (now - state.lastTouchActionTs >= 240 && (pressed.includes("C1") || pressed.includes("C2"))) {
        state.lastTouchActionTs = now;
        flashButton("#btnObRed");
        handleOnboardingChoice("red");
      }
      return;
    }

    if (state.page === "home") {
      if (state.homeFlipping) return;
      if (state.homeSubPage === 1) {
        // Page 2 (Quick Commands): B1..B8 touch directly selects & triggers (with 450ms-guarded 2-tap confirm for dangerous cmds)
        for (const z of pressed) {
          if (z in HOME_ZONE_TO_SLOT) {
            const idx = HOME_ZONE_TO_SLOT[z];
            if (idx < QUICK_COMMANDS.length && now - state.lastTouchActionTs >= 200) {
              state.lastTouchActionTs = now;
              executeQuickCommand(QUICK_COMMANDS[idx], idx);
              return;
            }
          }
        }
        if (now - state.lastTouchActionTs < 240) return;
        if (pressed.includes("C1") || pressed.includes("C2")) {
          state.lastTouchActionTs = now;
          setPage("select");
        }
        return;
      }

      // Page 1 (Desktop Apps): Check mapped B1..B8, E-corners (E2/E4/E6/E8), and E-edges (E1/E3/E5/E7)
      const visibleCount = getVisibleSlotCount(state.homeItems.length);
      for (const z of pressed) {
        if (z in HOME_ZONE_TO_SLOT) {
          const idx = HOME_ZONE_TO_SLOT[z];
          if (idx < state.homeItems.length) {
            selectHomeSlot(idx, false);
            state.lastTouchActionTs = now;
            return;
          } else if (idx < visibleCount) {
            api("/api/panel/open", "POST", { tab: "start" }).catch(() => {});
            state.lastTouchActionTs = now;
            return;
          }
        }
      }
      if (now - state.lastTouchActionTs < 240) return;
      if (pressed.includes("C1") || pressed.includes("C2")) {
        state.lastTouchActionTs = now;
        setPage("select");
      }
      return;
    }

    // Select Game page: support side-zone taps + center C2<->C1 swipe
    const prevCenter = state.lastCenterTouch;
    if (pressed.includes("C1") || pressed.includes("C2")) {
      const curSide = pressed.includes("C1") ? "C1" : "C2";
      if (prevCenter && prevCenter.side !== curSide && now - prevCenter.ts < 420) {
        state.lastCenterTouch = null;
        state.lastTouchActionTs = now;
        handleRingAction(curSide === "C2" ? "right" : "left");
        return;
      }
      state.lastCenterTouch = { side: curSide, ts: now };
    }

    if (now - state.lastTouchActionTs < 200) return;
    if (pressed.some((z) => z === "E7" || z === "B6")) {
      state.lastTouchActionTs = now;
      handleRingAction("left");
    } else if (pressed.some((z) => z === "E3" || z === "B3")) {
      state.lastTouchActionTs = now;
      handleRingAction("right");
    }
  }

  function renderStatus(st) {
    if (!st) return;
    state.lastStatus = st;
    if (st.panel_open || st.calibration_open || st.mode !== "debug" || st.game_running) {
      resetArmedCmd();
    }
    if (state.practiceActive) renderPracticeTour();
    const cfg = st.config || {};
    state.lastConfig = cfg;
    applyGeometry(cfg, st);
    applyAppearance(cfg.appearance);
    renderSystemMetrics(st.system_metrics, st);

    // Trigger First-Run Onboarding Wizard automatically when onboarding_completed === false
    if (cfg.onboarding_completed === false && !state.onboardingActive) {
      state.onboardingActive = true;
      state.onboardingStep = 0;
      if (!state.shortcutsLoaded) {
        api("/api/desktop-shortcuts").then((r) => {
          state.desktopShortcuts = r.shortcuts || [];
          state.shortcutsLoaded = true;
          if (state.page === "onboard" && state.onboardingStep === 1) renderOnboardingStep();
        }).catch(() => {});
      }
      setPage("onboard");
    } else if (cfg.onboarding_completed === true && state.page === "onboard") {
      state.onboardingActive = false;
      setPage("home");
    }

    const prevGameSig = JSON.stringify(state.games);
    const nextGames = cfg.games || [];
    if (JSON.stringify(nextGames) !== prevGameSig) {
      state.coverVersion = Date.now();
    }
    const prevAppSig = JSON.stringify(state.apps);
    const nextApps = cfg.desktop_apps || [];
    if (JSON.stringify(nextApps) !== prevAppSig) {
      state.iconVersion = Date.now();
    }
    state.games = nextGames;
    state.apps = nextApps;

    renderHomeGrid();
    if (state.page === "select") renderCarousel();

    const zoneNames = {
      circle_4_3: "4:3",
      circle_square: "方屏",
      circle_wide: "16:9 宽屏",
      top: "上屏 12:5",
    };
    const wz = st.work_area_zone || cfg.work_area_zone || "circle_4_3";
    const r = st.zones?.relative?.[wz];
    $("chipZone").textContent = r ? `${zoneNames[wz] || wz} (${r.width}×${r.height})` : zoneNames[wz] || wz;
    $("chipGuard").textContent = st.auto_guard_enabled ? "已开启" : "已暂停";
    $("chipWins").textContent = String(st.window_count ?? 0);
    $("chipGames").textContent = String(state.games.length);

    const ts = st.touch_sensor || {};
    const chipTouch = $("chipTouch");
    if (chipTouch) {
      if (!ts.enabled) chipTouch.textContent = "已关闭";
      else if (ts.released) chipTouch.textContent = `${ts.port || "COM"} 已释放`;
      else if (ts.connected) chipTouch.textContent = `${ts.port} 已连接`;
      else chipTouch.textContent = `${ts.port || "COM3"} 待连接`;
    }

    const hi = st.hid_input || {};
    const chipHidWrap = $("chipHidWrap");
    const chipHid = $("chipHid");
    if (chipHidWrap && chipHid) {
      const devs = Array.isArray(hi.connected_devices) ? hi.connected_devices : [];
      if (hi.enabled && (hi.connected || hi.released)) {
        chipHidWrap.classList.remove("hidden");
        if (hi.released) chipHid.textContent = "已释放";
        else if (devs.length) chipHid.textContent = `${devs[0].name || devs[0].profile} 已连接`;
        else chipHid.textContent = "已连接";
      } else {
        chipHidWrap.classList.add("hidden");
      }
    }
  }

  function connectWS() {
    clearTimeout(state.wsTimer);
    const gen = ++state.wsGen;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/events`);
    state.ws = ws;
    ws.onopen = () => {
      if (gen !== state.wsGen) return;
      state.wsOpen = true;
      state.wsRetry = 0;
    };
    ws.onmessage = (ev) => {
      if (gen !== state.wsGen) return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "cabinet_button" && msg.action) {
          handleRingAction(msg.action);
          return;
        }
        if (msg.type === "touch_event") {
          handleTouchEvent(msg);
          return;
        }
        if (msg.type === "start_practice_tour") {
          startPracticeTour();
          return;
        }
        if (msg.status) renderStatus(msg.status);
      } catch (e) {}
    };
    ws.onclose = (ev) => {
      if (gen !== state.wsGen) return;
      state.wsOpen = false;
      if (ev.code === 1008) return; // Origin policy violation: do not tight-loop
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
    $("cardGoGames").addEventListener("click", () => setPage(state.page === "select" ? "home" : "select"));
    $("cardOpenWindows").addEventListener("click", () => api("/api/panel/open", "POST", { tab: "windows" }));
    $("cardOpenTheme").addEventListener("click", () => api("/api/panel/open", "POST", { tab: "appearance" }));
    $("cardOpenCalib").addEventListener("click", () => api("/api/calibration/open", "POST"));

    $("btnHomeCloseApp").addEventListener("click", () => {
      flashButton("#btnHomeCloseApp");
      if (state.homeSubPage === 1) flipHomeSubPage(-1);
      else closeCurrentHomeApp();
    });
    $("btnHomeLaunchApp").addEventListener("click", () => {
      flashButton("#btnHomeLaunchApp");
      if (state.homeSubPage === 1) executeQuickCommand(QUICK_COMMANDS[state.selectedCmdIdx], state.selectedCmdIdx);
      else launchHomeItem(state.homeItems[state.selectedHomeIdx]);
    });
    $("btnHomePagePrev")?.addEventListener("click", () => {
      flashButton("#btnHomePagePrev");
      flipHomeSubPage(-1);
    });
    $("btnHomePageNext")?.addEventListener("click", () => {
      flashButton("#btnHomePageNext");
      flipHomeSubPage(1);
    });
    $("homePagePill")?.addEventListener("click", () => flipHomeSubPage(1));
    $("btnSkipPractice")?.addEventListener("click", () => stopPracticeTour(true));
    $("btnHomeMenu").addEventListener("click", () => {
      flashButton("#btnHomeMenu");
      api("/api/panel/open", "POST", { tab: "start" });
    });
    $("btnGoSelect").addEventListener("click", () => {
      flashButton("#btnGoSelect");
      setPage("select");
    });
    $("maiCenterHub").addEventListener("click", () => {
      spawnBurst(528, 528, "#eaabff");
      setPage("select");
    });

    $("homeAppGrid").addEventListener("click", async (ev) => {
      if (state.homeFlipping) return;
      const anyTile = ev.target.closest("button[data-zone]");
      if (anyTile) {
        const z = anyTile.dataset.zone;
        // Deduplicate synthetic click arriving right after a native serial/USB touch_event on the same zone!
        if (z && performance.now() - (state.lastTouchZoneTs[z] || 0) < 450) {
          return;
        }
      }
      const cmdTile = ev.target.closest("button[data-cmd-idx]");
      if (cmdTile) {
        const idx = Number(cmdTile.dataset.cmdIdx);
        await executeQuickCommand(QUICK_COMMANDS[idx], idx);
        return;
      }
      if (ev.target.closest("#btnHomeAddTile") || ev.target.closest("[data-add-slot]")) {
        await api("/api/panel/open", "POST", { tab: "start" });
        return;
      }
      const tile = ev.target.closest("button[data-slot-idx]");
      if (!tile) return;
      const idx = Number(tile.dataset.slotIdx);
      selectHomeSlot(idx, true);
    });

    $("homeAppGrid").addEventListener("dblclick", async (ev) => {
      const tile = ev.target.closest("button[data-slot-idx]");
      if (!tile) return;
      const idx = Number(tile.dataset.slotIdx);
      selectHomeSlot(idx, false);
      await launchHomeItem(state.homeItems[idx]);
    });

    $("btnBackHome").addEventListener("click", () => {
      flashButton("#btnBackHome");
      setPage("home");
    });
    $("btnLaunchSelected").addEventListener("click", () => {
      flashButton("#btnLaunchSelected");
      launchSelectedGame();
    });
    $("btnCarouselPrev").addEventListener("click", () => {
      flashButton("#btnCarouselPrev");
      stepCarousel(-1);
    });
    $("btnCarouselNext").addEventListener("click", () => {
      flashButton("#btnCarouselNext");
      stepCarousel(1);
    });

    $("carouselStage").addEventListener("click", async (ev) => {
      if (performance.now() < state.suppressCarouselClickUntil) {
        ev.preventDefault();
        ev.stopPropagation();
        return;
      }
      const editBtn = ev.target.closest("[data-edit-game]");
      if (editBtn) {
        ev.stopPropagation();
        await api("/api/panel/open", "POST", { tab: "start" });
        return;
      }
      const card = ev.target.closest(".game-card");
      if (!card) return;
      const idx = Number(card.dataset.idx);
      if (idx === state.selectedIndex) {
        await launchSelectedGame();
      } else {
        state.selectedIndex = idx;
        renderCarousel(true);
      }
    });

    const stage = $("carouselStage");
    const resetSwipe = () => {
      state.swipePointerId = null;
      state.touchStartX = null;
      state.didSwipe = false;
    };
    stage.addEventListener("pointerdown", (ev) => {
      if (state.swipePointerId !== null) return;
      state.swipePointerId = ev.pointerId;
      state.touchStartX = ev.clientX;
      state.didSwipe = false;
    });
    stage.addEventListener("pointermove", (ev) => {
      if (ev.pointerId !== state.swipePointerId || state.touchStartX === null) return;
      if (Math.abs(ev.clientX - state.touchStartX) > 16) state.didSwipe = true;
    });
    stage.addEventListener("pointerup", (ev) => {
      if (ev.pointerId !== state.swipePointerId || state.touchStartX === null) return;
      const dx = ev.clientX - state.touchStartX;
      const wasSwipe = state.didSwipe || Math.abs(dx) > 48;
      resetSwipe();
      if (Math.abs(dx) > 48) {
        state.suppressCarouselClickUntil = performance.now() + 320;
        stepCarousel(dx < 0 ? 1 : -1);
      } else if (wasSwipe) {
        state.suppressCarouselClickUntil = performance.now() + 200;
      }
    });
    stage.addEventListener("pointercancel", resetSwipe);
    stage.addEventListener("lostpointercapture", resetSwipe);

    $("btnObBlue")?.addEventListener("click", () => {
      flashButton("#btnObBlue");
      handleOnboardingChoice("blue");
    });
    $("btnObRed")?.addEventListener("click", () => {
      flashButton("#btnObRed");
      handleOnboardingChoice("red");
    });

    // Direct keyboard fallback when desktop window has focus; honors backend cabinet_buttons config & mode!
    // Note: intentionally NOT binding Enter/Space to confirm so cabinet combos or focused buttons never accidentally launch games!
    const DEFAULT_LOCAL_KEY_MAP = {
      q: "home_close",
      w: "home_open",
      a: "upper_left",
      e: "upper_right",
      z: "left",
      d: "right",
      x: "back",
      c: "confirm",
    };
    const NAV_KEY_MAP = {
      arrowleft: "left",
      arrowright: "right",
      escape: "back",
    };
    window.addEventListener("blur", resetArmedCmd);
    window.addEventListener("keydown", (ev) => {
      if (ev.ctrlKey || ev.altKey || ev.metaKey || ev.shiftKey || ev.repeat || ev.isComposing) return;
      const key = ev.key.toLowerCase();
      if (key === "escape" && state.practiceActive) {
        stopPracticeTour(true);
        return;
      }
      // Strictly obey backend authoritative input ownership (blocks pause, play, handoff, calibration, emergency yield)
      const st = state.lastStatus;
      if (st && (st.input_capture_allowed === false || st.panel_open || st.calibration_open || st.mode !== "debug")) return;
      if (NAV_KEY_MAP[key]) {
        handleRingAction(NAV_KEY_MAP[key]);
        return;
      }
      const cb = state.lastConfig?.cabinet_buttons;
      if (cb && cb.enabled === false) return;
      // When WebSocket is connected and backend cabinet key capture is active, let backend be the single source of truth (zero double-trigger!)
      if (state.wsOpen && st && st.input_capture_allowed === true) return;
      const bindings = (cb && cb.bindings && typeof cb.bindings === "object") ? cb.bindings : DEFAULT_LOCAL_KEY_MAP;
      const act = bindings[key];
      if (act) handleRingAction(act);
    });
  }

  async function init() {
    initArcButtonGeometry();
    fitLogicalStage({ width: 1080, height: 1920 });
    window.addEventListener("resize", () => fitLogicalStage(state.lastConfig?.screen, state.isDualScreen, state.primarySide));
    updateClock();
    setInterval(updateClock, 5000);
    bind();
    const params = new URLSearchParams(location.search);
    if (params.get("view") === "select") setPage("select");
    else if (params.get("view") === "onboard") {
      state.onboardingActive = true;
      state.onboardingStep = Number(params.get("step") || 0);
      setPage("onboard");
    }
    try {
      const st = await api("/api/status");
      renderStatus(st);
    } catch (e) {}
    connectWS();
  }

  init();
})();
