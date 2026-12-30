/**
 * Zero-dependency frontend JS state-machine regression suite (Node >= 20 built-in `node:test`).
 * Executes real `frontend/desktop.js`, `frontend/panel.js`, and `frontend/calibration.js`
 * against a deterministic in-memory DOM, virtual clock, mock fetch, and mock WebSocket.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND = path.resolve(__dirname, "..", "frontend");

class FakeClassList {
  constructor(el) {
    this._el = el;
    this._set = new Set();
  }
  add(...names) { names.forEach((n) => n && this._set.add(n)); }
  remove(...names) { names.forEach((n) => this._set.delete(n)); }
  contains(n) { return this._set.has(n); }
  toggle(n, force) {
    if (force === undefined) {
      if (this._set.has(n)) { this._set.delete(n); return false; }
      this._set.add(n); return true;
    }
    if (force) { this._set.add(n); return true; }
    this._set.delete(n); return false;
  }
  setFromString(s) {
    this._set = new Set(String(s || "").trim().split(/\s+/).filter(Boolean));
  }
}

class FakeElement {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.classList = new FakeClassList(this);
    this.dataset = {};
    this.style = { setProperty() {} };
    this.attributes = {};
    this.listeners = new Map();
    this.children = [];
    this.parentElement = null;
    this.textContent = "";
    this.value = "";
    this.checked = false;
    this.disabled = false;
    this.scrollTop = 0;
    this._innerHTML = "";
    this._scrollCalls = [];
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(val) {
    this._innerHTML = String(val ?? "");
    this.children = [];
    this._parseButtons(this._innerHTML);
  }
  insertAdjacentHTML(_pos, html) {
    this._innerHTML += String(html ?? "");
    this._parseButtons(String(html ?? ""));
  }
  _parseButtons(html) {
    // Parse generated <button ...> tiles so querySelectorAll & closest() work accurately in replay tests
    const re = /<button\b([^>]*)>([\s\S]*?)<\/button>/gi;
    let m;
    while ((m = re.exec(html)) !== null) {
      const attrs = m[1];
      const inner = m[2];
      const btn = new FakeElement("button");
      const clsMatch = /class="([^"]*)"/.exec(attrs);
      if (clsMatch) btn.classList.setFromString(clsMatch[1]);
      const idMatch = /id="([^"]*)"/.exec(attrs);
      if (idMatch) btn.id = idMatch[1];
      const dataRe = /data-([a-z0-9-]+)="([^"]*)"/gi;
      let dm;
      while ((dm = dataRe.exec(attrs)) !== null) {
        const camel = dm[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        btn.dataset[camel] = dm[2];
      }
      const nameMatch = /class="dx-tile-name"[^>]*>([^<]*)</.exec(inner);
      if (nameMatch) {
        const nameEl = new FakeElement("div");
        nameEl.classList.add("dx-tile-name");
        nameEl.textContent = nameMatch[1];
        btn.appendChild(nameEl);
      }
      this.appendChild(btn);
    }
  }
  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  remove() {
    if (this.parentElement) {
      const idx = this.parentElement.children.indexOf(this);
      if (idx >= 0) this.parentElement.children.splice(idx, 1);
      this.parentElement = null;
    }
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatch(type, ev = {}) {
    const event = {
      target: ev.target || this,
      preventDefault() {},
      stopPropagation() {},
      ...ev,
    };
    for (const fn of this.listeners.get(type) || []) fn(event);
  }
  click() { this.dispatch("click", { target: this }); }
  blur() {}
  scrollBy(opts) {
    const dy = typeof opts === "object" ? (opts.top || 0) : Number(opts || 0);
    this.scrollTop += dy;
    this._scrollCalls.push(dy);
  }
  get offsetWidth() { return 100; }
  matches(sel) {
    for (const part of sel.split(",").map((s) => s.trim())) {
      if (this._matchesSingle(part)) return true;
    }
    return false;
  }
  _matchesSingle(sel) {
    if (!sel) return false;
    if (sel.startsWith("#")) return this.id === sel.slice(1);
    let rest = sel;
    const tagMatch = /^([a-z]+)/i.exec(rest);
    if (tagMatch) {
      if (this.tagName !== tagMatch[1].toUpperCase()) return false;
      rest = rest.slice(tagMatch[0].length);
    }
    const clsRe = /\.([a-zA-Z0-9_-]+)/g;
    let cm;
    while ((cm = clsRe.exec(rest)) !== null) {
      if (!this.classList.contains(cm[1])) return false;
    }
    const attrRe = /\[data-([a-z0-9-]+)(?:="([^"]*)")?\]/g;
    let am;
    while ((am = attrRe.exec(rest)) !== null) {
      const camel = am[1].replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      if (!(camel in this.dataset)) return false;
      if (am[2] !== undefined && this.dataset[camel] !== am[2]) return false;
    }
    return true;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (cur.matches(sel)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (ch.matches(sel)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
}

function createHarness(scriptFile, { ids = [], extraElements = [], fetchHandler, search = "" } = {}) {
  let now = 1000;
  let nextTimerId = 1;
  const timers = new Map();
  const byId = new Map();
  const root = new FakeElement("body");
  const windowListeners = new Map();
  const sockets = [];
  const fetchLog = [];

  function ensureEl(id, tag = "div") {
    if (!byId.has(id)) {
      const el = new FakeElement(tag, id);
      byId.set(id, el);
      root.appendChild(el);
    }
    return byId.get(id);
  }
  ids.forEach((id) => ensureEl(id));
  extraElements.forEach((el) => {
    if (el.id) byId.set(el.id, el);
    root.appendChild(el);
  });

  function makeTimer(fn, delay = 0, repeat = false) {
    const id = nextTimerId++;
    timers.set(id, { id, fn, at: now + Math.max(0, Number(delay) || 0), delay: Math.max(1, Number(delay) || 1), repeat });
    return id;
  }
  function advance(ms) {
    const target = now + ms;
    while (true) {
      let earliest = null;
      for (const t of timers.values()) {
        if (t.at <= target && (!earliest || t.at < earliest.at)) earliest = t;
      }
      if (!earliest) break;
      now = earliest.at;
      if (earliest.repeat) {
        earliest.at = now + earliest.delay;
      } else {
        timers.delete(earliest.id);
      }
      earliest.fn();
    }
    now = target;
  }

  class FakeWebSocket {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      sockets.push(this);
      queueMicrotask(() => this.onopen && this.onopen({}));
    }
    sendMessage(obj) {
      if (this.onmessage) this.onmessage({ data: JSON.stringify(obj) });
    }
    close() { this.readyState = 3; }
  }

  const doc = {
    documentElement: new FakeElement("html"),
    body: root,
    activeElement: null,
    getElementById(id) { return byId.get(id) || null; },
    createElement(tag) { return new FakeElement(tag); },
    createElementNS(_ns, tag) { return new FakeElement(tag); },
    querySelectorAll(sel) {
      if (sel.startsWith("#")) {
        const parts = sel.split(/\s+/);
        const base = byId.get(parts[0].slice(1));
        if (!base) return [];
        if (parts.length === 1) return [base];
        return base.querySelectorAll(parts.slice(1).join(" "));
      }
      return root.querySelectorAll(sel);
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };

  const win = {
    innerWidth: 1080,
    innerHeight: 1920,
    location: { protocol: "http:", host: "127.0.0.1:18990", search },
    document: doc,
    performance: { now: () => now },
    WebSocket: FakeWebSocket,
    URLSearchParams,
    Image: class { set src(_v) {} },
    setTimeout: (fn, d) => makeTimer(fn, d, false),
    clearTimeout: (id) => timers.delete(id),
    setInterval: (fn, d) => makeTimer(fn, d, true),
    clearInterval: (id) => timers.delete(id),
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    dispatchWindow(type, ev = {}) {
      for (const fn of windowListeners.get(type) || []) fn(ev);
    },
    fetch: async (url, opts = {}) => {
      const method = opts.method || "GET";
      const body = opts.body ? JSON.parse(opts.body) : null;
      fetchLog.push({ url, method, body });
      const res = fetchHandler ? await fetchHandler(url, method, body) : { ok: true, status: 200, json: {} };
      return {
        ok: res.ok !== false,
        status: res.status ?? (res.ok === false ? 400 : 200),
        json: async () => res.json ?? {},
      };
    },
    console,
  };
  win.window = win;
  win.globalThis = win;

  const code = fs.readFileSync(path.join(FRONTEND, scriptFile), "utf-8");
  vm.runInNewContext(code, win, { filename: scriptFile });

  return { win, doc, byId, sockets, fetchLog, advance, getNow: () => now };
}

const DESKTOP_IDS = [
  "logicalStage", "primaryHalf", "secondaryHalf", "topScreen", "secTopScreen",
  "circleScreen", "secCircleScreen", "topClockBlock", "bigTime", "bigDate",
  "secBigTime", "secBigDate", "wpTop", "wpCircle", "wpSecTop", "wpSecCircle",
  "chipZone", "chipGuard", "chipWins", "chipGames", "chipTouch", "chipHidWrap",
  "chipHid", "chipCpu", "chipMem", "chipNet", "prismFxLayer", "prismWipeRing",
  "viewHome", "viewSelect", "viewOnboard", "homeAppGrid", "maiCenterHub",
  "centerHubPath", "centerHubRim", "hubLogoImg", "hubTitle", "hubHint",
  "homeLeftArc", "homeLeftGloss", "homeRightArc", "homeRightGloss",
  "selLeftArc", "selLeftGloss", "selRightArc", "selRightGloss",
  "obLeftArc", "obLeftGloss", "obRightArc", "obRightGloss",
  "homeTopLeftArc", "homeTopLeftGloss", "homeTopRightArc", "homeTopRightGloss",
  "homeTopLeftText", "homeTopRightText", "btnHomeCloseApp", "btnHomeLaunchApp",
  "btnHomeMenu", "btnGoSelect", "btnHomePagePrev", "btnHomePageNext",
  "homePagePill", "homeDot0", "homeDot1", "homePageLabel",
  "carouselStage", "btnCarouselPrev", "btnCarouselNext", "selectIndexBadge",
  "btnBackHome", "btnLaunchSelected", "btnObBlue", "btnObRed", "obTitle",
  "obDesc", "obBody", "obHint", "obBlueText", "obRedText", "practiceBanner",
  "practiceStepBadge", "practiceSubHint", "practiceText", "btnSkipPractice",
  "dxToast", "cardGoGames", "cardOpenWindows", "cardOpenTheme", "cardOpenCalib",
];

function makeDesktopStatus(overrides = {}) {
  return {
    version: "2.0.0",
    mode: "debug",
    panel_open: false,
    calibration_open: false,
    game_running: false,
    input_capture_allowed: true,
    is_dual_screen: false,
    auto_guard_enabled: true,
    autostart_enabled: false,
    window_count: 0,
    work_area_zone: "circle_4_3",
    zones: { relative: { circle_4_3: { width: 838, height: 628 } } },
    touch_sensor: { enabled: true, port: "COM3", connected: true, released: false },
    hid_input: { enabled: true, connected: false, released: false, connected_devices: [] },
    system_metrics: { cpu_percent: 12, memory_percent: 40, network_online: true, network_type: "LAN", uptime_seconds: 120 },
    config: {
      onboarding_completed: true,
      screen: { width: 1080, height: 1920 },
      top_zone: { x: 0, y: 0, width: 1080, height: 450 },
      bottom_circle: { cx: 540, cy: 1380, radius: 540 },
      dock_bar: { height: 56 },
      appearance: { theme: "sky_light", show_top_clock: true, wallpaper_path: "", wallpaper_opacity: 0.4, center_logo: "prism_star" },
      cabinet_buttons: { enabled: true, swallow_keys: true },
      games: [{ id: "g1", name: "舞萌 DX", tag: "DX", path: "C:\\Games\\Sinmai.exe" }],
      desktop_apps: [
        { id: "a1", name: "此电脑", path: "explorer.exe" },
        { id: "a2", name: "终端", path: "powershell.exe" },
      ],
    },
    ...overrides,
  };
}

async function flushMicrotasks() {
  for (let i = 0; i < 6; i++) await Promise.resolve();
}

test("P0-01: B8 touch + synthetic click 8ms later ONLY arms shutdown, never executes", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  // Flip to Quick Commands page (Page 1)
  ws.sendMessage({ type: "cabinet_button", action: "right", key: "d" });
  h.advance(250);

  // Touch B8 (关闭电脑) then receive synthetic browser click 8ms later
  ws.sendMessage({ type: "touch_event", pressed: ["B8"], active: ["B8"] });
  h.advance(8);
  const b8Tile = h.byId.get("homeAppGrid").querySelector('button[data-cmd-id="shutdown"]');
  assert.ok(b8Tile, "B8 shutdown tile should exist on Quick Commands page");
  assert.equal(b8Tile.classList.contains("armed"), true, "B8 should be armed after first touch");

  h.byId.get("homeAppGrid").dispatch("click", { target: b8Tile });
  await flushMicrotasks();

  const powerCalls = h.fetchLog.filter((r) => r.url === "/api/system/power");
  assert.equal(powerCalls.length, 0, "Synthetic click within 450ms of touch MUST NOT penetrate shutdown confirm");
});

test("P0-01: B8 arm + 1号键 within 200ms is blocked, while >= 450ms confirms shutdown", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  ws.sendMessage({ type: "cabinet_button", action: "right", key: "d" });
  h.advance(250);

  ws.sendMessage({ type: "touch_event", pressed: ["B8"], active: ["B8"] });
  h.advance(200);
  ws.sendMessage({ type: "cabinet_button", action: "top_right", key: "w" });
  await flushMicrotasks();
  assert.equal(h.fetchLog.filter((r) => r.url === "/api/system/power").length, 0, "Confirm < 450ms must be rejected");

  h.advance(300); // total 500ms after arm
  ws.sendMessage({ type: "cabinet_button", action: "top_right", key: "w" });
  await flushMicrotasks();
  const powerCalls = h.fetchLog.filter((r) => r.url === "/api/system/power");
  assert.equal(powerCalls.length, 1);
  assert.deepEqual(powerCalls[0].body, { action: "shutdown", confirm: true });
});

test("P0-01: Home confirm -> Select page + residual A4 110ms later does NOT launch game", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  ws.sendMessage({ type: "cabinet_button", action: "confirm", key: "c" });
  assert.equal(h.byId.get("viewSelect").classList.contains("active"), true);

  h.advance(110);
  ws.sendMessage({ type: "touch_event", pressed: ["A4"], active: ["A4"] });
  await flushMicrotasks();
  assert.equal(h.fetchLog.filter((r) => r.url.includes("/launch")).length, 0, "Residual A4 within 350ms must not launch game");

  h.advance(300);
  ws.sendMessage({ type: "cabinet_button", action: "confirm", key: "c" });
  await flushMicrotasks();
  assert.equal(h.fetchLog.filter((r) => r.url.includes("/api/games/g1/launch")).length, 1);
});

test("P1-01: Armed shutdown is cleared when leaving Home and returning", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  ws.sendMessage({ type: "cabinet_button", action: "right", key: "d" });
  h.advance(250);
  ws.sendMessage({ type: "touch_event", pressed: ["B8"], active: ["B8"] });

  // Leave to Select then return to Home
  h.advance(200);
  ws.sendMessage({ type: "cabinet_button", action: "confirm", key: "c" });
  h.advance(200);
  ws.sendMessage({ type: "cabinet_button", action: "back", key: "x" });
  h.advance(500);

  // Press 1号键 -> must only re-arm, NOT execute shutdown!
  ws.sendMessage({ type: "cabinet_button", action: "top_right", key: "w" });
  await flushMicrotasks();
  assert.equal(h.fetchLog.filter((r) => r.url === "/api/system/power").length, 0);
});

test("P1-02: Mid-flip 1号键 at 100ms is ignored while Home 3D flip is in flight", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  // Go to Quick Commands first
  ws.sendMessage({ type: "cabinet_button", action: "right", key: "d" });
  h.advance(250);

  // Start flipping back to Desktop Apps; press 1号键 at 100ms (mid-190ms flip)
  ws.sendMessage({ type: "cabinet_button", action: "left", key: "z" });
  h.advance(100);
  ws.sendMessage({ type: "cabinet_button", action: "top_right", key: "w" });
  h.advance(150);
  await flushMicrotasks();

  assert.equal(h.fetchLog.filter((r) => r.url === "/api/app/quit").length, 0);
  assert.equal(h.fetchLog.filter((r) => r.url.includes("/launch")).length, 0);
});

test("P1-03 & P2-01: Local keydown obeys input_capture_allowed; fast confirm -> back 60ms works", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus({ input_capture_allowed: false }) } : { json: { ok: true } }),
  });
  await flushMicrotasks();

  // Blocked when input_capture_allowed === false
  h.win.dispatchWindow("keydown", { key: "c" });
  assert.equal(h.byId.get("viewSelect").classList.contains("active"), false);

  // Now allow input via WS status and test fast sequential confirm -> 60ms -> back
  const ws = h.sockets[0];
  ws.sendMessage({ status: makeDesktopStatus({ input_capture_allowed: true }) });
  ws.sendMessage({ type: "cabinet_button", action: "confirm", key: "c" });
  assert.equal(h.byId.get("viewSelect").classList.contains("active"), true);
  h.advance(60);
  ws.sendMessage({ type: "cabinet_button", action: "back", key: "x" });
  assert.equal(h.byId.get("viewHome").classList.contains("active"), true, "Distinct fast key (back 60ms after confirm) must NOT be swallowed");
});

test("P2-11: Multi-zone touch [B2, A1] on Home selects B2 without launching previous app", async () => {
  const h = createHarness("desktop.js", {
    ids: DESKTOP_IDS,
    fetchHandler: async (url) => (url === "/api/status" ? { json: makeDesktopStatus() } : { json: { ok: true } }),
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  ws.sendMessage({ type: "touch_event", pressed: ["B2", "A1"], active: ["B2", "A1"] });
  await flushMicrotasks();

  assert.equal(h.fetchLog.filter((r) => r.url.includes("/desktop-apps/") && r.url.includes("/launch")).length, 0);
  const b2 = h.byId.get("homeAppGrid").querySelector('button[data-zone="B2"]');
  assert.equal(b2?.classList.contains("selected"), true, "B2 should become selected");
});

test("P2-02/P2-03/P2-04 & P1-01 (panel.js): unified A3+key3 dedupe, E1->hwtest, A2 scroll, tab switch clears power confirm", async () => {
  const navPills = ["start", "windows", "appearance", "settings", "hwtest"].map((tab, i) => {
    const b = new FakeElement("button");
    b.classList.add("nav-pill");
    if (i === 0) b.classList.add("active");
    b.dataset.tab = tab;
    return b;
  });
  const views = ["start", "windows", "appearance", "settings", "hwtest"].map((tab, i) => {
    const s = new FakeElement("section", `view-${tab}`);
    s.classList.add("view");
    if (i === 0) s.classList.add("active");
    return s;
  });

  const panelIds = [
    "panelShell", "panelBody", "btnClosePanel", "btnPanelPrevTab", "btnPanelNextTab",
    "appSearch", "gamesList", "pinnedAppsList", "desktopShortcutsGrid", "winManagerList",
    "btnToggleAddGame", "addGameForm", "btnBrowseGameExe", "btnBrowseGameCover", "btnSaveGame",
    "btnImportDesktopApps", "btnToggleAddForm", "addAppForm", "btnBrowseApp", "btnBrowseAppIcon",
    "addLogoPreset", "btnConfirmAddApp", "btnReloadDesktopSc",
    "btnLock", "btnRestart", "btnShutdown", "btnQuit",
    "btnEmergency", "btnGatherCircle", "btnGatherSq", "btnGatherWide", "btnGatherTop",
    "btnTileTop", "btnGatherSecCircle", "btnGatherSecTop", "btnPanelShowDesktop", "btnRefreshWin",
    "btnPickCenterLogo", "btnPickWallpaper", "btnClearWallpaper", "rngWpOpacity", "lblWpOpacity",
    "chkShowTopClock", "btnStartPractice", "btnReplayOnboarding", "btnOpenCalib",
    "btnScrollUp", "btnScrollDown", "setAutostart", "btnRefreshPorts", "btnScanHid",
    "setLedBrightness", "lblLedBrightness", "btnCheckUpdate", "btnApplyUpdate",
    "btnHwTestToggle", "btnHwTestClear", "btnSaveAllSettings", "hwTestSvg",
    "hwTestCounter", "hwLastSource", "hwTestLog", "toast", "setMonitor",
    "setAutoGuard", "setWorkLock", "setHideNativeTb", "setAutoPlay", "setSwallowKeys",
    "setDisplayPreset", "setDualPrimarySide", "setWorkZone", "setWhitelist",
    "hk_toggle_mode", "hk_gather_all", "hk_move_active_top", "hk_move_active_circle",
    "hk_toggle_hud", "hk_emergency_recover",
  ];

  const h = createHarness("panel.js", {
    ids: panelIds,
    extraElements: [...navPills, ...views],
    fetchHandler: async (url) => {
      if (url === "/api/status") return { json: makeDesktopStatus({ panel_open: true, panel_tab: "start" }) };
      if (url === "/api/windows") return { json: { windows: [] } };
      if (url === "/api/monitors") return { json: { monitors: [], selected_index: 0 } };
      if (url === "/api/desktop-shortcuts") return { json: { shortcuts: [] } };
      if (url === "/api/serial-ports") return { json: { ports: ["COM3"] } };
      return { json: { ok: true } };
    },
  });
  await flushMicrotasks();
  const ws = h.sockets[0];

  // P2-02: A3 touch + key3 right 5ms apart -> ONLY flips 1 tab (start -> windows)
  ws.sendMessage({ type: "panel_touch", pressed: ["A3"] });
  h.advance(5);
  ws.sendMessage({ type: "panel_button", action: "right", key: "d", source: "keyboard" });
  assert.equal(h.byId.get("view-windows").classList.contains("active"), true);
  assert.equal(h.byId.get("view-appearance").classList.contains("active"), false);

  // P2-03: E1 touch jumps directly to hwtest
  h.advance(250);
  ws.sendMessage({ type: "panel_touch", pressed: ["E1"] });
  assert.equal(h.byId.get("view-hwtest").classList.contains("active"), true);

  // P2-04: A2 touch scrolls down symmetrically
  h.advance(250);
  const beforeScroll = h.byId.get("panelBody").scrollTop;
  ws.sendMessage({ type: "panel_touch", pressed: ["A2"] });
  assert.ok(h.byId.get("panelBody").scrollTop > beforeScroll, "A2 must scroll panel body down");

  // P1-01: Arm shutdown on start, switch tab away and back -> must NOT execute shutdown
  h.advance(250);
  ws.sendMessage({ type: "panel_touch", pressed: ["E8"] }); // back to start
  h.byId.get("btnShutdown").click();
  assert.equal(h.byId.get("btnShutdown").textContent, "确认关机?");
  h.advance(250);
  ws.sendMessage({ type: "panel_touch", pressed: ["B8"] }); // switch to windows -> resets power confirm!
  assert.equal(h.byId.get("btnShutdown").textContent, "关机");
  h.advance(250);
  ws.sendMessage({ type: "panel_touch", pressed: ["E8"] }); // back to start
  h.advance(500);
  h.byId.get("btnShutdown").click(); // should only re-arm, NOT call power API!
  await flushMicrotasks();
  assert.equal(h.fetchLog.filter((r) => r.url === "/api/system/power").length, 0);
});

test("P1-09 (calibration.js): HTTP 400 on save shows error and keeps calibration window open", async () => {
  const calibIds = [
    "calibLogical", "overlaySvg", "calibError", "btnToggleBg", "btnReset", "btnCancel", "btnSave",
    "val_top_h", "val_top_y", "val_dock_h", "val_cx", "val_cy", "val_r", "val_margin",
  ];
  const h = createHarness("calibration.js", {
    ids: calibIds,
    fetchHandler: async (url, method) => {
      if (url === "/api/config" && method === "GET") {
        return {
          json: {
            screen: { width: 1080, height: 1920 },
            top_zone: { x: 0, y: 0, width: 1080, height: 450 },
            dock_bar: { height: 56 },
            bottom_circle: { cx: 540, cy: 1380, radius: 540, margin: 16 },
          },
        };
      }
      if (url === "/api/config" && method === "PUT") {
        return { ok: false, status: 400, json: { detail: "Circle exceeds screen bounds" } };
      }
      return { ok: true, status: 200, json: { ok: true } };
    },
  });
  await flushMicrotasks();

  h.byId.get("btnSave").click();
  await flushMicrotasks();

  assert.equal(h.fetchLog.filter((r) => r.url === "/api/calibration/close").length, 0, "Must NOT close calibration window when PUT /api/config fails");
  assert.equal(h.byId.get("calibError").classList.contains("hidden"), false, "Error banner must be visible");
  assert.match(h.byId.get("calibError").textContent, /Circle exceeds screen bounds/);
});
