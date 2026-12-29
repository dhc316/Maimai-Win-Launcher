# Maimai-Win-Launcher v4 — 8-Button Cabinet Ring Key Input (`q w e d c x z a`) & Aligned DX UI Contract

Extends v3 cleanly (100% backward-compatible with all 70 existing tests and endpoints).

## 1. Physical 8-Button Ring Mapping (`config.json -> cabinet_buttons`)
Clockwise around the 1080×1080 circle starting from top-left (11:15 / -22.5° from 12 o'clock):
- `q` (11:15, -22.5°) -> `top_left`
- `w` (12:45, +22.5°) -> `top_right`
- `e` (2:15, +67.5°) -> `upper_right`
- `d` (3:45, +112.5°) -> `right` (Next game `▶` / right blue circle button)
- `c` (5:15, +157.5°) -> `confirm` (Bottom-right red-orange arc button「开始」)
- `x` (6:45, +202.5°) -> `back` (Bottom-left blue arc button「返回 / 菜单」)
- `z` (8:15, +247.5°) -> `left` (Prev game `◀` / left blue circle button)
- `a` (9:45, +292.5°) -> `upper_left`

Config block in `DEFAULT_CONFIG`:
```json
"cabinet_buttons": {
  "enabled": true,
  "bindings": {
    "q": "top_left",
    "w": "top_right",
    "e": "upper_right",
    "d": "right",
    "c": "confirm",
    "x": "back",
    "z": "left",
    "a": "upper_left"
  }
}
```

## 2. Backend Module `backend/cabinet_keys.py`
- Pure `ctypes` Windows key edge-detector polling `GetAsyncKeyState(vk)` at ~30ms intervals in a daemon thread (non-blocking, does NOT install a blocking keyboard hook and never swallows keys from any application!).
- `CabinetKeyListener(poll_interval=0.03, is_key_down=None)`:
  - `start(bindings: dict[str, str], should_capture: Callable[[], bool], on_press: Callable[[str, str], None])`
  - `reload(bindings: dict[str, str])`
  - `stop()`
  - Edge-detection: fires `on_press(key, action)` ONLY on transition `up -> down` while `should_capture()` is True AND no Ctrl/Alt/Win modifier is held (so `Ctrl+C`, `Ctrl+Alt+D`, etc. never trigger!).
  - When `should_capture()` is False, silently syncs pressed state without emitting events so pressing keys in other apps never leaks stale triggers when returning to desktop.

## 3. Safe Capture Gating in `backend/window_guard.py`
`should_capture_cabinet_keys()` returns True ONLY when ALL of the following hold:
1. `config["cabinet_buttons"]["enabled"]` is True.
2. `self.mode == "debug"` (NEVER in `"play"` or `"paused"` mode, so games have 100% raw input!).
3. `not self.panel_open` and `not self.calibration_open`.
4. The current Windows foreground window (`win32_ops.get_foreground_window_owner()` -> `{"hwnd", "pid", "class_name"}`) is either:
   - `hwnd == 0`
   - `pid == os.getpid()` (our own Desktop / Taskbar window)
   - `class_name in {"Progman", "WorkerW", "Shell_TrayWnd"}` (Windows Desktop shell).
   - NEVER captures when a user app like Notepad, PowerShell, Chrome, or Explorer is focused!

## 4. Event Delivery (`/ws/events`)
When a ring button press is captured:
- Broadcasts an immediate WebSocket event to all connected clients:
  ```json
  {
    "type": "cabinet_button",
    "key": "c",
    "action": "confirm",
    "ts": 1735300000.123
  }
  ```
- In `backend/server.py`, `/ws/events` MUST deliver `type == "cabinet_button"` events immediately without dropping or coalescing them into `state_update`!
