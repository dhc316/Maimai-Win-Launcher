"""Native Windows operations for Maimai-Win-Launcher. Import has no OS side effects."""
import ctypes as c
from ctypes import wintypes as w
import logging
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import UUID

import psutil

log = logging.getLogger(__name__)
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = c.c_void_p(-4)
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 1, 2, 4, 16
HWND_BOTTOM = 1
GW_HWNDNEXT = 2
SW_HIDE, SW_SHOW = 0, 5
SW_MINIMIZE, SW_RESTORE, WM_CLOSE = 6, 9, 0x10
SPI_SETWORKAREA, SPI_GETWORKAREA = 47, 48
HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
FOLDERID_Desktop = UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
FOLDERID_PublicDesktop = UUID("C4AA340D-F20F-4863-AFEF-F87EF2E6BA25")
_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                  "Windows.UI.Core.CoreWindow"}


class MONITORINFOEXW(c.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT),
                ("dwFlags", w.DWORD), ("szDevice", w.WCHAR * 32)]


def _bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


_u = _dwm = _shell = _ole = None
if sys.platform == "win32":
    _u = c.WinDLL("user32", use_last_error=True)
    _kernel = c.WinDLL("kernel32")
    _shell = c.WinDLL("shell32")
    try:
        _dwm = c.WinDLL("dwmapi")
        _bind(_dwm, "DwmGetWindowAttribute", w.LONG, w.HWND, w.DWORD, c.c_void_p, w.DWORD)
    except (OSError, AttributeError):
        _dwm = None

    _monitor_cb = c.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, c.POINTER(w.RECT), w.LPARAM)
    _window_cb = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    _bind(_u, "EnumDisplayMonitors", w.BOOL, w.HDC, c.POINTER(w.RECT), _monitor_cb, w.LPARAM)
    _bind(_u, "GetMonitorInfoW", w.BOOL, w.HANDLE, c.POINTER(MONITORINFOEXW))
    _bind(_u, "SystemParametersInfoW", w.BOOL, w.UINT, w.UINT, c.c_void_p, w.UINT)
    _bind(_u, "SendNotifyMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    _bind(_u, "GetAsyncKeyState", w.SHORT, c.c_int)
    _bind(_u, "EnumWindows", w.BOOL, _window_cb, w.LPARAM)
    _bind(_u, "FindWindowW", w.HWND, w.LPCWSTR, w.LPCWSTR)
    _bind(_u, "FindWindowExW", w.HWND, w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR)
    _bind(_u, "GetForegroundWindow", w.HWND)
    _bind(_u, "GetWindow", w.HWND, w.HWND, w.UINT)
    for _name in ("IsWindow", "IsWindowVisible", "IsIconic", "IsZoomed",
                  "BringWindowToTop", "SetForegroundWindow"):
        _bind(_u, _name, w.BOOL, w.HWND)
    _bind(_u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
    _bind(_u, "GetWindowTextLengthW", c.c_int, w.HWND)
    for _name in ("GetWindowTextW", "GetClassNameW"):
        _bind(_u, _name, c.c_int, w.HWND, w.LPWSTR, c.c_int)
    _bind(_u, "GetWindowRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
    _bind(_u, "GetWindowLongW", w.LONG, w.HWND, c.c_int)
    _bind(_u, "SetWindowLongW", w.LONG, w.HWND, c.c_int, w.LONG)
    if c.sizeof(c.c_void_p) == 8:
        _bind(_u, "GetWindowLongPtrW", c.c_ssize_t, w.HWND, c.c_int)
        _bind(_u, "SetWindowLongPtrW", c.c_ssize_t, w.HWND, c.c_int, c.c_ssize_t)
    else:  # The Ptr names are macros on 32-bit Windows.
        _u.GetWindowLongPtrW = _u.GetWindowLongW
        _u.SetWindowLongPtrW = _u.SetWindowLongW
    _bind(_u, "ShowWindow", w.BOOL, w.HWND, c.c_int)
    _bind(_u, "SetWindowPos", w.BOOL, w.HWND, w.HWND, *([c.c_int] * 4), w.UINT)
    _bind(_u, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    _bind(_u, "keybd_event", None, c.c_ubyte, c.c_ubyte, w.DWORD, c.c_size_t)
    _bind(_u, "LockWorkStation", w.BOOL)
    _bind(_u, "SetProcessDPIAware", w.BOOL)
    _bind(_u, "IsProcessDPIAware", w.BOOL)
    if hasattr(_u, "SetProcessDpiAwarenessContext"):
        _bind(_u, "SetProcessDpiAwarenessContext", w.BOOL, c.c_void_p)
    _bind(_kernel, "GetSystemDirectoryW", w.UINT, w.LPWSTR, w.UINT)
    _bind(_shell, "ShellExecuteW", c.c_ssize_t, w.HWND, w.LPCWSTR, w.LPCWSTR,
          w.LPCWSTR, w.LPCWSTR, c.c_int)
    try:
        _bind(_shell, "SHGetKnownFolderPath", w.LONG, c.c_void_p, w.DWORD,
              w.HANDLE, c.POINTER(w.LPWSTR))
        _ole = c.WinDLL("ole32")
        _bind(_ole, "CoTaskMemFree", None, c.c_void_p)
        _bind(_ole, "CoInitializeEx", w.LONG, c.c_void_p, w.DWORD)
        _bind(_ole, "CoUninitialize", None)
        _bind(_ole, "CoCreateInstance", w.LONG, c.c_void_p, c.c_void_p, w.DWORD,
              c.c_void_p, c.POINTER(c.c_void_p))
    except (AttributeError, OSError):
        _ole = None


def enable_dpi_awareness() -> bool:
    """Call before creating any HWNDs."""
    if not _u:
        return False
    modern = getattr(_u, "SetProcessDpiAwarenessContext", None)
    if modern:
        c.set_last_error(0)
        if modern(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return True
        error = c.get_last_error()
        # ERROR_ACCESS_DENIED includes processes already configured by a manifest.
        if error == 5 and _u.IsProcessDPIAware():
            return True
        log.warning("SetProcessDpiAwarenessContext(PMv2) failed: GetLastError=%d", error)
    c.set_last_error(0)
    if _u.SetProcessDPIAware():
        return True
    error = c.get_last_error()
    if _u.IsProcessDPIAware():
        return True
    log.warning("SetProcessDPIAware failed: GetLastError=%d; desktop may be virtualized", error)
    return False


def _rect(r):
    return dict(x=r.left, y=r.top, width=r.right - r.left, height=r.bottom - r.top)


def _bounds(rect):
    if not isinstance(rect, dict):
        return None
    try:
        if "x" in rect:
            x, y, width, height = (rect[k] for k in ("x", "y", "width", "height"))
            right, bottom = x + width, y + height
        else:
            x, y, right, bottom = (rect[k] for k in ("left", "top", "right", "bottom"))
        if not all(type(n) is int and -2**31 <= n < 2**31 for n in (x, y, right, bottom)):
            return None
        if 0 < right - x < 2**31 and 0 < bottom - y < 2**31:
            return w.RECT(x, y, right, bottom)
    except (KeyError, TypeError):
        pass
    return None


def enumerate_monitors() -> list[dict]:
    monitors = []
    if not _u:
        return monitors

    @_monitor_cb
    def visit(handle, dc, clip, data):
        info = MONITORINFOEXW()
        info.cbSize = c.sizeof(info)
        if _u.GetMonitorInfoW(handle, c.byref(info)):
            r, work = info.rcMonitor, info.rcWork
            monitors.append(dict(name=info.szDevice, left=r.left, top=r.top,
                                 right=r.right, bottom=r.bottom, width=r.right-r.left,
                                 height=r.bottom-r.top, work_left=work.left, work_top=work.top,
                                 work_right=work.right, work_bottom=work.bottom,
                                 is_primary=bool(info.dwFlags & 1)))
        return True

    _u.EnumDisplayMonitors(None, None, visit, 0)
    monitors.sort(key=lambda m: not m["is_primary"])
    return [dict(index=i, **m) for i, m in enumerate(monitors)]


def get_primary_work_area() -> dict:
    r = w.RECT()
    if not _u:
        raise OSError("Windows work area unavailable")
    c.set_last_error(0)
    if not _u.SystemParametersInfoW(SPI_GETWORKAREA, 0, c.byref(r), 0):
        raise c.WinError(c.get_last_error())
    return _rect(r)


def set_work_area(rect: dict) -> bool:
    r = _bounds(rect)
    if not _u or r is None:
        log.error("SPI_SETWORKAREA not called: user32=%s rect=%r", bool(_u), rect)
        return False
    # SPIF_SENDCHANGE can time out waiting for unresponsive windows.
    # user32 uses use_last_error=True. Capture the thread-local copy before
    # logging, reading back rcWork, or making any other native call.
    c.set_last_error(0)
    if not _u.SystemParametersInfoW(SPI_SETWORKAREA, 0, c.byref(r), 0):
        error = c.get_last_error()
        log.error("SystemParametersInfoW(SPI_SETWORKAREA, flags=0) failed: "
                  "GetLastError=%d rect=%r frozen=%s bits=%d", error, rect,
                  getattr(sys, "frozen", False), c.sizeof(c.c_void_p) * 8)
        return False
    try:
        c.set_last_error(0)
        if not _u.SendNotifyMessageW(HWND_BROADCAST, WM_SETTINGCHANGE, SPI_SETWORKAREA, 0):
            log.warning("Work area applied but SendNotifyMessageW failed: GetLastError=%d",
                        c.get_last_error())
    except OSError:
        log.warning("Work area applied but notification failed", exc_info=True)
    return True


def is_left_mouse_down() -> bool:
    return bool(_u and _u.GetAsyncKeyState(1) & 0x8000)


def get_foreground_hwnd() -> int:
    return (_u.GetForegroundWindow() or 0) if _u else 0


def get_foreground_window_owner() -> dict:
    hwnd = get_foreground_hwnd()
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "class_name": ""}
    pid = w.DWORD()
    cls = c.create_unicode_buffer(256)
    _u.GetWindowThreadProcessId(hwnd, c.byref(pid))
    _u.GetClassNameW(hwnd, cls, len(cls))
    return {"hwnd": hwnd, "pid": pid.value, "class_name": cls.value}


def is_vk_down(vk: int) -> bool:
    return bool(_u and (_u.GetAsyncKeyState(vk) & 0x8000))


def set_native_taskbar_visible(visible: bool) -> bool:
    if not _u:
        return False
    primary = _u.FindWindowW("Shell_TrayWnd", None)
    taskbars = [primary] if primary else []
    previous = None
    while True:
        hwnd = _u.FindWindowExW(None, previous, "Shell_SecondaryTrayWnd", None)
        if not hwnd or hwnd in taskbars:
            break
        taskbars.append(hwnd)
        previous = hwnd
    success = bool(taskbars)
    for hwnd in taskbars:
        try:
            # ShowWindow returns previous visibility, not a success flag.
            _u.ShowWindow(hwnd, SW_SHOW if visible else SW_HIDE)
            matches = bool(_u.IsWindowVisible(hwnd)) == visible
        except OSError:
            matches = False
        success = success and matches
    return success


def find_hwnds_by_title_and_pid(title: str, pid: int | None = None) -> list[int]:
    """Include hidden and tool windows, unlike list_top_level_windows."""
    matches = []
    if not _u:
        return matches
    if pid is None:
        pid = os.getpid()
    # Allow one extra UTF-16 unit so a longer title cannot match by truncation.
    buf = c.create_unicode_buffer(len(title.encode("utf-16-le")) // 2 + 2)

    @_window_cb
    def visit(hwnd, data):
        owner = w.DWORD()
        if _u.GetWindowThreadProcessId(hwnd, c.byref(owner)) and owner.value == pid:
            c.set_last_error(0)
            length = _u.GetWindowTextW(hwnd, buf, len(buf))
            if (length or not c.get_last_error()) and buf.value == title:
                matches.append(hwnd)
        return True

    _u.EnumWindows(visit, 0)
    return matches


def _is_cloaked(hwnd: int) -> bool:
    cloaked = w.DWORD()
    return bool(_dwm and _dwm.DwmGetWindowAttribute(
        hwnd, 14, c.byref(cloaked), c.sizeof(cloaked)) == 0 and cloaked.value)


def _visible_app_pid(hwnd, exclude_pids, *, allow_app_tool=True):
    if not _u.IsWindowVisible(hwnd):
        return None
    style = _u.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if style & WS_EX_TOOLWINDOW and not (allow_app_tool and style & WS_EX_APPWINDOW):
        return None
    pid = w.DWORD()
    if not _u.GetWindowThreadProcessId(hwnd, c.byref(pid)) or pid.value in exclude_pids:
        return None
    cls = c.create_unicode_buffer(256)
    _u.GetClassNameW(hwnd, cls, len(cls))
    if cls.value in _SHELL_CLASSES or _is_cloaked(hwnd):
        return None
    return pid.value


def has_visible_app_below(hwnd: int, exclude_pids: set[int] | None = None) -> bool:
    if not _u or not hwnd:
        return False
    excluded = {os.getpid()} | (exclude_pids or set())
    # The Z order can change during traversal; never revisit an HWND.
    seen = {hwnd}
    cur = _u.GetWindow(hwnd, GW_HWNDNEXT)
    while cur and cur not in seen:
        seen.add(cur)
        if not _u.IsIconic(cur) and _visible_app_pid(cur, excluded, allow_app_tool=False):
            return True
        cur = _u.GetWindow(cur, GW_HWNDNEXT)
    return False


def rect_covers_monitor(rect: dict, monitor: dict, tolerance: int) -> bool:
    left, top = monitor["left"], monitor["top"]
    return (rect["x"] <= left + tolerance and rect["y"] <= top + tolerance
            and rect["x"] + rect["width"] >= left + monitor["width"] - tolerance
            and rect["y"] + rect["height"] >= top + monitor["height"] - tolerance)


def is_window_fullscreen_on_monitor(hwnd: int, rect: dict, monitor: dict) -> bool:
    return bool(_u and _u.IsWindowVisible(hwnd) and not _u.IsIconic(hwnd)
                and not _is_cloaked(hwnd) and rect_covers_monitor(rect, monitor, 4))


def list_top_level_windows(exclude_pids: set[int] | None = None,
                           exclude_hwnds: set[int] | None = None,
                           whitelist_processes: set[str] | None = None, *,
                           include_untitled: bool = False) -> list[dict]:
    windows = []
    if not _u:
        return windows
    ignored = {name.casefold() for name in whitelist_processes or ()}
    excluded = exclude_pids or set()
    foreground = get_foreground_hwnd()
    names = {}

    @_window_cb
    def visit(hwnd, data):
        if exclude_hwnds and hwnd in exclude_hwnds:
            return True
        pid = _visible_app_pid(hwnd, excluded)
        if pid is None:
            return True
        title = c.create_unicode_buffer(_u.GetWindowTextLengthW(hwnd) + 1)
        _u.GetWindowTextW(hwnd, title, len(title))
        if not include_untitled and not title.value.strip():
            return True
        if pid not in names:
            try:
                names[pid] = psutil.Process(pid).name()
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                names[pid] = ""
        name = names[pid]
        r = w.RECT()
        if name.casefold() not in ignored and _u.GetWindowRect(hwnd, c.byref(r)):
            windows.append(dict(hwnd=hwnd, title=title.value, process_name=name, pid=pid,
                                rect=_rect(r), is_minimized=bool(_u.IsIconic(hwnd)),
                                is_maximized=bool(_u.IsZoomed(hwnd)), is_foreground=hwnd == foreground))
        return True

    _u.EnumWindows(visit, 0)
    return windows


def move_window_to_rect(hwnd: int, rect: dict, unmaximize: bool = True,
                        activate: bool = False) -> bool:
    r = _bounds(rect)
    if not _u or r is None or not _u.IsWindow(hwnd):
        return False
    if _u.IsIconic(hwnd) or (unmaximize and _u.IsZoomed(hwnd)):
        _u.ShowWindow(hwnd, SW_RESTORE)
    flags = SWP_NOZORDER | (0 if activate else SWP_NOACTIVATE)
    moved = _u.SetWindowPos(hwnd, 0, r.left, r.top, r.right-r.left, r.bottom-r.top, flags)
    if moved and activate:
        focus_window(hwnd)  # A foreground lock does not invalidate a successful move.
    return bool(moved)


def focus_window(hwnd: int) -> bool:
    if not _u or not _u.IsWindow(hwnd):
        return False
    if _u.IsIconic(hwnd):
        _u.ShowWindow(hwnd, SW_RESTORE)
    _u.BringWindowToTop(hwnd)
    return bool(_u.SetForegroundWindow(hwnd) or get_foreground_hwnd() == hwnd)


def minimize_window(hwnd: int) -> bool:
    if not _u or not _u.IsWindow(hwnd):
        return False
    _u.ShowWindow(hwnd, SW_MINIMIZE)
    return bool(_u.IsIconic(hwnd))


def close_window(hwnd: int) -> bool:
    return bool(_u and _u.IsWindow(hwnd) and _u.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def set_hwnd_no_activate(hwnd: int, enabled: bool = True) -> bool:
    if not _u or not _u.IsWindow(hwnd):
        return False
    c.set_last_error(0)
    style = _u.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if not style and c.get_last_error():
        return False
    updated = style | WS_EX_NOACTIVATE if enabled else style & ~WS_EX_NOACTIVATE
    c.set_last_error(0)
    return bool(_u.SetWindowLongW(hwnd, GWL_EXSTYLE, updated) or not c.get_last_error())


def set_hwnd_topmost(hwnd: int, topmost: bool = True) -> bool:
    flags = SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    return bool(_u and _u.IsWindow(hwnd) and
                _u.SetWindowPos(hwnd, -1 if topmost else -2, 0, 0, 0, 0, flags))


def send_window_to_bottom(hwnd: int) -> bool:
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    return bool(_u and _u.IsWindow(hwnd) and
                _u.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, flags))


def set_hwnd_toolwindow(hwnd: int, enabled: bool = True) -> bool:
    if not _u or not _u.IsWindow(hwnd):
        return False
    c.set_last_error(0)
    style = _u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    if not style and c.get_last_error():
        return False
    if enabled:
        updated = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
    else:
        updated = (style | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW
    if updated == style:
        return True
    c.set_last_error(0)
    return bool(_u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, updated) or not c.get_last_error())


def find_running_processes(names: list[str]) -> list[dict]:
    targets = {n.casefold() for n in names}
    return [dict(pid=p.info["pid"], name=p.info["name"])
            for p in psutil.process_iter(["pid", "name"])
            if p.info["name"] and p.info["name"].casefold() in targets]


def send_volume_action(action: str) -> bool:
    vk = {"up": 0xAF, "down": 0xAE, "mute": 0xAD}.get(action)
    if not _u or not vk:
        return False
    _u.keybd_event(vk, 0, 0, 0)
    _u.keybd_event(vk, 0, 2, 0)
    return True


def _system_dir() -> Path:
    buf = c.create_unicode_buffer(32768)
    if not 0 < _kernel.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        raise OSError("Cannot locate Windows system directory")
    return Path(buf.value)


def open_system_tool(tool: str) -> bool:
    if not _u:
        return False
    try:
        system = _system_dir()
        target = {
            "taskmgr": system / "taskmgr.exe", "explorer": system.parent / "explorer.exe",
            "powershell": system / "WindowsPowerShell/v1.0/powershell.exe",
            "cmd": system / "cmd.exe", "osk": system / "osk.exe",
            "settings": "ms-settings:", "display": "ms-settings:display",
            "wifi": "ms-settings:network-wifi", "sound": "ms-settings:sound",
        }.get(tool)
        return bool(target and _shell.ShellExecuteW(None, "open", str(target), None, None, 1) > 32)
    except OSError:
        return False


def execute_power_action(action: str) -> bool:
    """Caller must check the API's explicit confirmation before invoking."""
    if not _u:
        return False
    if action == "lock":
        return bool(_u.LockWorkStation())
    switch = {"restart": "/r", "shutdown": "/s"}.get(action)
    if not switch:
        return False
    try:
        result = subprocess.run([str(_system_dir() / "shutdown.exe"), switch, "/t", "0"],
                                creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode == 0
    except OSError:
        return False


def _known_folder(folder_id: UUID) -> Path | None:
    if _ole is None:
        return None
    guid = (c.c_ubyte * 16).from_buffer_copy(folder_id.bytes_le)
    path = w.LPWSTR()
    try:
        if _shell.SHGetKnownFolderPath(guid, 0, None, c.byref(path)) == 0 and path.value:
            return Path(path.value)
    except OSError:
        pass
    finally:
        # The shell may allocate the buffer even on failure.
        if path:
            _ole.CoTaskMemFree(path)
    return None


def is_launcher_shortcut(value: str) -> bool:
    folded = value.casefold()
    return any(alias in folded for alias in ("maimai-win-launcher", "maimaiwinlauncher", "maimaicabdock"))


def scan_windows_desktop_shortcuts() -> list[dict]:
    """Merge desktop entries by filename, preferring the user's copy."""
    desktops = [("user", _known_folder(FOLDERID_Desktop) or Path.home() / "Desktop")]
    public = _known_folder(FOLDERID_PublicDesktop)
    if public is None and (root := os.environ.get("PUBLIC")):
        public = Path(root) / "Desktop"
    if public is not None:
        desktops.append(("public", public))
    shortcuts = {}
    for source, desktop in desktops:
        try:
            entries = list(desktop.iterdir())
        except OSError:
            continue
        for entry in entries:
            ext = entry.suffix.lower()
            name = entry.name.casefold()
            if (name.startswith(".") or name == "desktop.ini" or is_launcher_shortcut(name)
                    or ext not in {".lnk", ".url", ".exe", ".bat", ".cmd"}):
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            attributes = getattr(info, "st_file_attributes", 0)
            if (not stat.S_ISREG(info.st_mode) or not entry.stem.strip()
                    or attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM)):
                continue
            shortcuts.setdefault(name, dict(
                name=entry.stem, path=str(entry), ext=ext, source=source))
    return sorted(shortcuts.values(), key=lambda item: (item["name"].casefold(), item["ext"]))


def _child_environment() -> dict[str, str] | None:
    bundle = getattr(sys, "_MEIPASS", None)
    if not getattr(sys, "frozen", False) or not bundle:
        return None

    env = os.environ.copy()
    bundle_dir = Path(os.path.normpath(bundle))
    app_dir = Path(sys.executable).parent
    if "PATH" in env:
        keep = []
        for entry in env["PATH"].split(os.pathsep):
            folder = Path(os.path.normpath(os.path.expandvars(entry.strip().strip('"'))))
            if folder.is_absolute() and folder != app_dir and not folder.is_relative_to(bundle_dir):
                keep.append(entry)
        env["PATH"] = os.pathsep.join(keep)
    for name in ("TCL_LIBRARY", "TK_LIBRARY", "_MEIPASS2"):
        env.pop(name, None)
    for name in tuple(env):
        if name.startswith("_PYI_"):
            del env[name]
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _shell_execute(target: str, verb: str, args: str, cwd: str) -> None:
    result = _shell.ShellExecuteW(None, verb, target, args or None, cwd or None, 1)
    if result <= 32:
        raise OSError(result, f"ShellExecuteW({verb}) failed", target)


def _launch_target(target: str, args: str, cwd: str, *, use_shell: bool, run_as_admin: bool) -> int:
    if not _u:
        raise OSError("Windows launcher unavailable")
    if not run_as_admin:
        try:
            if use_shell:
                kwargs = {"cwd": cwd} if cwd else {}
                if args:
                    kwargs["arguments"] = args
                os.startfile(target, **kwargs)
                return 0
            command = f'"{target}"' + (" " + args if args else "")
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            return subprocess.Popen(command, executable=target, cwd=cwd, creationflags=flags,
                                    env=_child_environment()).pid
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (740, 5):
                raise
    # Ask Windows for consent once; cancellation must not trigger another prompt.
    _shell_execute(target, "runas", args, cwd)
    return 0


def local_asset_path(raw: str) -> Path | None:
    """Allow configured local files, not device names, streams or redirections."""
    value = os.path.expandvars(raw.strip())
    if not value or any(c in value for c in "\0\r\n"):
        return None
    path = Path(value).expanduser()
    if (path.drive.startswith("\\") or (path.drive and not path.is_absolute())
            or ":" in str(path)[len(path.drive):] or path.is_reserved()
            or ".." in path.parts or any(part.endswith((" ", ".")) for part in path.parts)):
        return None
    absolute = path.absolute()
    resolved = absolute.resolve(strict=True)
    if resolved.drive.startswith("\\"):
        return None
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in (absolute, *absolute.parents)):
        return None
    if resolved != absolute and not os.path.samefile(absolute, resolved):
        return None
    return absolute


def validate_launch(path, args, working_dir):
    if not all(isinstance(v, str) and not any(c in v for c in "\0\r\n")
               for v in (path, args, working_dir)):
        raise ValueError("Expected single-line launch arguments")
    if not path.strip() or '"' in path or '"' in working_dir:
        raise ValueError("Expected an unquoted executable or folder path")
    if path.lower().strip().startswith(("ms-settings:", "http://", "https://")):
        return
    for value in (path, working_dir):
        if not value:
            continue
        expanded = os.path.expandvars(value.strip())
        target = Path(expanded)
        if (not expanded or '"' in expanded or target.drive.startswith("\\")
                or expanded.replace("/", "\\").startswith("\\\\")
                or ":" in expanded[len(target.drive):] or target.is_reserved()
                or (target.drive and not target.is_absolute())):
            raise ValueError("Expected a local launch target")


def _local_launch_target(path: str) -> Path:
    target = Path(os.path.expandvars(path)).expanduser()
    if target.name == path:
        # Never resolve default system commands relative to the working directory.
        system = _system_dir()
        roots = [system, system.parent, system / "WindowsPowerShell/v1.0"]
        roots.extend(Path(p.strip('"')) for p in os.get_exec_path(_child_environment()))
        for folder in roots:
            if not folder.is_absolute():
                continue
            candidate = folder / target
            if candidate.is_file():
                target = candidate
                break
        else:
            raise FileNotFoundError(str(target))
    elif not target.exists():
        raise FileNotFoundError(str(target))
    return target.absolute()


def _com_method(obj, slot, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    return c.WINFUNCTYPE(w.LONG, c.c_void_p, *types)(table[slot])


def resolve_shortcut_target(path: str) -> str:
    """Read a local ShellLink without executing it or invoking Resolve (UI/search)."""
    if _ole is None or not isinstance(path, str):
        return ""
    link, persist = c.c_void_p(), c.c_void_p()
    initialized = False
    try:
        path = path.strip()
        if not os.path.expandvars(path).lower().endswith(".lnk"):
            return ""
        validate_launch(path, "", "")
        source = _local_launch_target(path)
        if not source.is_file():
            return ""
        hr = _ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        initialized = hr >= 0
        if not initialized and hr != -2147417850:  # RPC_E_CHANGED_MODE: already initialized
            return ""
        clsid = UUID("00021401-0000-0000-C000-000000000046").bytes_le
        shell_link_w = UUID("000214F9-0000-0000-C000-000000000046").bytes_le
        persist_file = UUID("0000010B-0000-0000-C000-000000000046").bytes_le
        if _ole.CoCreateInstance(clsid, None, 1, shell_link_w, c.byref(link)) < 0:
            return ""
        query = _com_method(link, 0, c.c_void_p, c.POINTER(c.c_void_p))
        if query(link, persist_file, c.byref(persist)) < 0:
            return ""
        load = _com_method(persist, 5, w.LPCWSTR, w.DWORD)
        if load(persist, str(source), 0) < 0:  # STGM_READ
            return ""
        target = c.create_unicode_buffer(32768)
        get_path = _com_method(link, 3, w.LPWSTR, c.c_int, c.c_void_p, w.DWORD)
        if get_path(link, target, len(target), None, 4) != 0:  # SLGP_RAWPATH
            return ""
        return os.path.expandvars(target.value)
    except (OSError, ValueError, RuntimeError, c.ArgumentError):
        return ""
    finally:
        for obj in (persist, link):
            if obj:
                _com_method(obj, 2)(obj)  # IUnknown::Release
        if initialized:
            _ole.CoUninitialize()


def launch_program(path: str, args: str = "", working_dir: str = "",
                   run_as_admin: bool = False) -> int:
    """Keep the caller's Windows argument quoting; never concatenate a shell command."""
    validate_launch(path, args, working_dir)
    if type(run_as_admin) is not bool:
        raise ValueError("Expected boolean run_as_admin")
    path = path.strip()
    if path.lower().startswith(("ms-settings:", "http://", "https://")):
        return _launch_target(path, "", "", use_shell=True, run_as_admin=False)
    cwd = Path(os.path.expandvars(working_dir)).expanduser().resolve() if working_dir else None
    if cwd and not cwd.is_dir():
        raise FileNotFoundError(str(cwd))
    target = _local_launch_target(path)
    ext = target.suffix.lower()
    use_shell = target.is_dir() or ext in {".bat", ".cmd", ".lnk", ".url"}
    # With no overrides, let the shortcut supply its own working directory.
    directory = "" if ext in {".lnk", ".url"} and not args and not cwd else str(cwd or target.parent)
    return _launch_target(str(target), args, directory, use_shell=use_shell, run_as_admin=run_as_admin)
