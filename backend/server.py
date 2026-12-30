"""Loopback API for Maimai-Win-Launcher. The launcher owns its lifecycle."""

import asyncio
from collections import deque
import logging
import re
import threading
import xml.etree.ElementTree as ET
from contextlib import suppress
from io import BytesIO
from pathlib import Path

from fastapi import BackgroundTasks, Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from PIL import Image

from .window_guard import DEFAULT_CIRCLE, LaunchConflictError, WindowGuardService
from .updater import APP_VERSION, Updater

log = logging.getLogger(__name__)

_FORMATS = {".png": ("PNG", "image/png"), ".bmp": ("BMP", "image/bmp"),
            ".jpg": ("JPEG", "image/jpeg"), ".jpeg": ("JPEG", "image/jpeg"),
            ".webp": ("WEBP", "image/webp"), ".ico": ("ICO", "image/x-icon")}
_EDGE_TYPES = {"cabinet_button", "touch_event", "panel_button", "panel_touch", "hw_test_event",
               "start_practice_tour"}
_MAX_EDGES = 256
_SEND_TIMEOUT = 5


def _image_response(path):
    # Validate and serve the same bytes; a second FileResponse open would
    # allow the file to change after validation. Never infer MIME from the OS.
    ext = path.suffix.lower()
    limit = (2 if ext == ".svg" else 32) * 1024**2
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        if ext == ".svg":
            xml = data.decode("utf-8-sig")
            if "<!DOCTYPE" in xml or "<?xml-stylesheet" in xml or "\0" in xml:
                raise ValueError
            root = ET.fromstring(xml)
            if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
                raise ValueError
            for node in root.iter():
                if node.tag.split("}")[-1].lower() in {"script", "foreignobject", "iframe", "object"}:
                    raise ValueError
                for key, value in node.attrib.items():
                    attr = key.split("}")[-1].lower()
                    if attr.startswith("on") or (attr == "href" and not value.startswith("#")):
                        raise ValueError
            mime = "image/svg+xml"
        else:
            fmt, mime = _FORMATS[ext]
            with Image.open(BytesIO(data), formats=[fmt]) as img:
                if img.width * img.height > 40_000_000:
                    raise ValueError
                img.verify()
    except (ValueError, OSError, SyntaxError, KeyError, ET.ParseError, Image.DecompressionBombError):
        raise HTTPException(404, "Image not found or invalid") from None
    return Response(data, media_type=mime, headers={
        "Cache-Control": "no-store",
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
    })


def _same_origin(conn):
    headers = conn.headers
    if any(len(headers.getlist(key)) > 1 for key in ("host", "origin", "sec-fetch-site", "referer")):
        return False
    host = headers.get("host", "").lower()
    server = conn.scope.get("server")
    if not (host == "testserver" and server and server[0] == "testserver"):
        match = re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::([1-9][0-9]{0,4}))?", host)
        if not match or int(match[1] or 80) > 65535:
            return False
        if server and server[0] == "127.0.0.1" and server[1] != int(match[1] or 80):
            return False
    expected = "http://" + host
    site = headers.get("sec-fetch-site")
    if site not in (None, "same-origin", "none"):
        return False
    if "referer" in headers and not headers["referer"].lower().startswith(expected + "/"):
        return False
    if "origin" in headers:
        return headers["origin"].lower() == expected
    # Preserve non-browser API clients without accepting originless browser
    # form submissions or cross-site WebSocket handshakes.
    if conn.scope.get("method") in ("GET", "HEAD"):
        return True
    return (site is None and "sec-fetch-mode" not in headers and "referer" not in headers
            and headers.get("content-type", "").split(";")[0].strip().lower()
            in ("", "application/json"))


class _Mailbox:
    """Fixed per-client memory, including wakeups queued across threads."""
    def __init__(self, loop):
        self.loop = loop
        self.ready = asyncio.Event()
        self.lock = threading.Lock()
        self.edges = deque()
        self.state = None
        self.overflow = self.closed = False

    def push(self, event):
        with self.lock:
            if self.closed or self.overflow:
                return
            wake = not self.edges and self.state is None
            if event.get("type") in _EDGE_TYPES:
                if len(self.edges) >= _MAX_EDGES:
                    self.overflow = True
                else:
                    self.edges.append(event)
            elif self.state is None or "toast" in event:
                self.state = event
            if wake:
                with suppress(RuntimeError):  # loop closed during shutdown
                    self.loop.call_soon_threadsafe(self.ready.set)

    def take(self):
        with self.lock:
            edge = self.edges.popleft() if self.edges else None
            state, self.state = self.state, None
            if not self.edges:
                self.ready.clear()
            return edge, state, self.overflow


def create_app(service: WindowGuardService, frontend_dir: Path | None = None, *, updater=None) -> FastAPI:
    app = FastAPI(title="Maimai-Win-Launcher", version=APP_VERSION)
    updater = updater if updater is not None else Updater()
    root = Path(frontend_dir) if frontend_dir is not None else Path(__file__).resolve().parents[1] / "frontend"

    @app.middleware("http")
    async def check_origin(request, call_next):
        if not _same_origin(request):
            return JSONResponse({"detail": "Invalid origin"}, status_code=403)
        try:
            response = await call_next(request)
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers.setdefault("Content-Security-Policy",
                                        "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
            return response
        except Exception:
            log.exception("Unhandled exception: %s %s", request.method, request.url.path)
            raise

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def bad_request(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(LookupError)
    @app.exception_handler(FileNotFoundError)
    async def missing(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(LaunchConflictError)
    async def launch_conflict(request, exc):
        return JSONResponse({"detail": exc.detail}, status_code=409)

    @app.exception_handler(RuntimeError)
    @app.exception_handler(OSError)
    async def system_error(request, exc):
        log.exception("HTTP 500: %s %s", getattr(request, "method", "WS"), request.url.path, exc_info=exc)
        return JSONResponse({"detail": str(exc)}, status_code=500)

    def page(name):
        path = root / name
        if not path.is_file():
            raise HTTPException(404, "Frontend not installed")
        return FileResponse(path)

    @app.get("/")
    @app.get("/taskbar")
    def index():
        return page("taskbar.html" if (root / "taskbar.html").is_file() else "index.html")

    @app.get("/desktop")
    def desktop():
        return page("desktop.html")

    @app.get("/panel")
    def panel():
        return page("panel.html")

    @app.get("/calibration")
    def calibration():
        return page("calibration.html")

    if root.is_dir():
        app.mount("/static", StaticFiles(directory=root), name="static")

    @app.get("/api/serial-ports")
    def serial_ports():
        return {"ports": service.list_serial_ports()}

    @app.get("/api/hid-devices", summary="List supported HID and WinUSB interfaces without opening them")
    def hid_devices():
        return {"devices": service.scan_hid_devices()}

    @app.get("/api/status")
    def status():
        return service.get_status()

    @app.post("/api/hardware-test/mode")
    def hardware_test(enabled: bool = Body(..., embed=True, strict=True)):
        return service.set_hardware_test_mode(enabled)

    @app.post("/api/led/test")
    def test_led(effect: str = Body(..., embed=True, strict=True)):
        return service.test_led(effect)

    @app.get("/api/update/check")
    def check_update():
        return updater.check()

    @app.post("/api/update/apply")
    def apply_update(tasks: BackgroundTasks, confirm: bool = Body(..., embed=True, strict=True)):
        if confirm is not True:
            raise ValueError("Update requires confirm=true")
        result = updater.apply(confirm)
        tasks.add_task(service.quit)
        return result

    @app.get("/api/config")
    def config():
        return service.get_config()

    @app.put("/api/config")
    def update_config(patch: dict):
        return service.update_config(patch)

    @app.post("/api/config/reset")
    def reset_config(keep_paths: bool = Body(True, embed=True, strict=True)):
        return service.reset_config(keep_paths)

    @app.get("/api/monitors")
    def monitors():
        return service.get_monitors()

    @app.get("/api/desktop-shortcuts")
    def desktop_shortcuts():
        return {"shortcuts": service.get_desktop_shortcuts()}

    @app.get("/api/games")
    def games():
        return {"games": service.get_games()}

    @app.post("/api/games")
    def add_game(data: dict):
        return {"games": service.add_game(data)}

    @app.put("/api/games/{game_id}")
    def update_game(game_id: str, patch: dict):
        return {"games": service.update_game(game_id, patch)}

    @app.delete("/api/games/{game_id}")
    def remove_game(game_id: str):
        return {"games": service.remove_game(game_id)}

    @app.post("/api/games/{game_id}/launch")
    def launch_game(game_id: str):
        return service.launch_game(game_id)

    @app.get("/api/games/{game_id}/cover")
    def game_cover(game_id: str):
        path = service.get_game_cover_path(game_id)
        if path is None:
            raise HTTPException(404, "Game cover not found")
        return _image_response(path)

    @app.get("/api/desktop-apps")
    def desktop_apps():
        return {"apps": service.get_desktop_apps()}

    @app.post("/api/desktop-apps/import-desktop")
    def import_desktop_apps(replace: bool = Body(False, embed=True, strict=True)):
        return {"apps": service.import_desktop_shortcuts(replace=replace)}

    @app.post("/api/desktop-apps")
    def add_desktop_app(data: dict):
        return {"apps": service.add_desktop_app(data)}

    @app.put("/api/desktop-apps/{app_id}")
    def update_desktop_app(app_id: str, patch: dict):
        return {"apps": service.update_desktop_app(app_id, patch)}

    @app.delete("/api/desktop-apps/{app_id}")
    def remove_desktop_app(app_id: str):
        return {"apps": service.remove_desktop_app(app_id)}

    @app.post("/api/desktop-apps/{app_id}/launch")
    def launch_desktop_app(app_id: str):
        return service.launch_desktop_app(app_id)

    @app.get("/api/desktop-apps/{app_id}/icon")
    def desktop_app_icon(app_id: str):
        path, png = service.get_desktop_app_icon(app_id)
        if path is not None:
            return _image_response(path)
        if png:
            return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})
        raise HTTPException(404, "App icon not found")

    @app.get("/api/center-logo")
    def center_logo():
        path = service.get_center_logo_path()
        if path is None:
            raise HTTPException(404, "Center logo not found")
        return _image_response(path)

    @app.get("/api/wallpaper")
    def wallpaper():
        path = service.get_wallpaper_path()
        if path is None:
            raise HTTPException(404, "Wallpaper not found")
        return _image_response(path)

    @app.get("/api/windows")
    def windows():
        return {"windows": service.get_windows()}

    @app.post("/api/windows/{hwnd}/move")
    def move(hwnd: int, zone: str = Body(...), activate: bool = Body(True, strict=True)):
        return service.move_window(hwnd, zone, activate)

    @app.post("/api/windows/{hwnd}/focus")
    def focus(hwnd: int):
        return {"ok": service.focus_window(hwnd)}

    @app.post("/api/windows/{hwnd}/minimize")
    def minimize(hwnd: int):
        return {"ok": service.minimize_window(hwnd)}

    @app.post("/api/windows/{hwnd}/close")
    def close(hwnd: int):
        return {"ok": service.close_window(hwnd)}

    @app.post("/api/actions/gather")
    def gather(zone: str = Body(DEFAULT_CIRCLE), tile: bool = Body(False, strict=True),
               only_occluded: bool = Body(False, strict=True)):
        return service.gather_all_windows(zone, tile, only_occluded)

    @app.post("/api/actions/show-desktop")
    def show_desktop():
        return service.show_desktop()

    @app.post("/api/actions/circle-preset")
    def circle_preset(zone: str = Body(...), apply_to_active: bool = Body(True, strict=True)):
        return service.apply_circle_preset(zone, apply_to_active)

    @app.post("/api/actions/mode")
    def mode(mode: str = Body(..., embed=True)):
        return service.set_mode(mode)

    @app.post("/api/actions/work-area")
    def work_area(locked: bool = Body(..., embed=True, strict=True)):
        return service.set_work_area_locked(locked)

    @app.post("/api/actions/emergency-recover")
    def recover():
        return service.emergency_recover()

    @app.post("/api/hud/expand")
    def expand(expanded: bool = Body(..., embed=True, strict=True)):
        return service.set_hud_expanded(expanded)

    @app.post("/api/hud/visibility")
    def visibility(visible: bool = Body(..., embed=True, strict=True)):
        return service.set_hud_visible(visible)

    @app.post("/api/panel/open")
    def open_panel(tab: str = Body("start", embed=True)):
        return service.open_panel(tab)

    @app.post("/api/panel/tab")
    def set_panel_tab(tab: str = Body(..., embed=True, strict=True)):
        return service.set_panel_tab(tab)

    @app.post("/api/panel/close")
    def close_panel():
        return service.close_panel()

    @app.post("/api/onboarding/practice")
    def start_practice_tour():
        return service.start_practice_tour()

    @app.post("/api/calibration/open")
    def open_calibration():
        return service.open_calibration()

    @app.post("/api/calibration/close")
    def close_calibration():
        return service.close_calibration()

    @app.post("/api/dialog/pick-file")
    def pick_file(title: str = Body("选择文件"), file_types: list[str] | None = Body(None)):
        return {"path": service.pick_file(title, file_types)}

    @app.post("/api/launch/sinmai")
    def launch_sinmai():
        return service.launch_sinmai()

    @app.post("/api/launch/shortcut")
    def launch_shortcut(shortcut_id: str | None = Body(None, alias="id"),
                        path: str | None = Body(None), args: str = Body(""),
                        working_dir: str = Body("")):
        return service.launch_shortcut(shortcut_id, path, args, working_dir)

    @app.post("/api/shortcuts")
    def add_shortcut(data: dict):
        return service.add_shortcut(data)

    @app.delete("/api/shortcuts/{shortcut_id}")
    def remove_shortcut(shortcut_id: str):
        return service.remove_shortcut(shortcut_id)

    @app.post("/api/system/tool")
    def tool(tool: str = Body(..., embed=True)):
        return {"ok": service.open_system_tool(tool)}

    @app.post("/api/system/volume")
    def volume(action: str = Body(..., embed=True)):
        return {"ok": service.volume_action(action)}

    @app.post("/api/system/power")
    def power(action: str = Body(...), confirm: bool = Body(False, strict=True)):
        if confirm is not True:
            raise ValueError("Power actions require confirm=true")
        return {"ok": service.power_action(action, confirm)}

    @app.get("/api/autostart")
    def autostart():
        return service.get_autostart()

    @app.post("/api/autostart")
    def set_autostart(enabled: bool = Body(..., embed=True, strict=True)):
        return service.set_autostart(enabled)

    @app.post("/api/app/quit")
    def quit_app(tasks: BackgroundTasks):
        tasks.add_task(service.quit)
        return {"ok": True}

    @app.websocket("/ws/events")
    async def events(ws: WebSocket):
        allowed = _same_origin(ws)
        try:
            if not allowed:
                await ws.close(code=1008)
                return
            await ws.accept()
        except (asyncio.CancelledError, WebSocketDisconnect, OSError, RuntimeError):
            return
        loop = asyncio.get_running_loop()
        mailbox = _Mailbox(loop)

        async def watch_disconnect():
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                while (await ws.receive())["type"] != "websocket.disconnect":
                    pass

        async def close_overloaded(timeout):
            with suppress(WebSocketDisconnect, OSError, RuntimeError, asyncio.TimeoutError):
                await asyncio.wait_for(ws.close(code=1013), timeout)

        async def publish():
            async def send(message):
                try:
                    await asyncio.wait_for(ws.send_json(message), timeout=_SEND_TIMEOUT)
                except asyncio.TimeoutError as exc:
                    await close_overloaded(1)
                    raise WebSocketDisconnect(code=1013) from exc
                except (RuntimeError, OSError) as exc:
                    # A close can race this write. Do not mask state_update errors.
                    raise WebSocketDisconnect(code=1006) from exc

            last = await run_in_threadpool(service.state_update)
            await send(last)
            refresh_at = loop.time() + 1.0
            while True:
                if not mailbox.ready.is_set() and loop.time() < refresh_at:
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(mailbox.ready.wait(), refresh_at - loop.time())
                edge, event, overflow = mailbox.take()
                if overflow:
                    await close_overloaded(_SEND_TIMEOUT)
                    return
                if edge:
                    await send(edge)
                if event is None and loop.time() < refresh_at:
                    continue
                current = await run_in_threadpool(service.state_update)
                refresh_at = loop.time() + 1.0
                # Plain invalidations can coalesce to the same cached state.
                # Toasts are events even when their accompanying state is equal.
                if current != last or (event and "toast" in event):
                    await send({**current, **(event or {})})
                    last = current

        listener = mailbox.push
        tasks = []
        service.subscribe(listener)
        try:
            tasks.append(asyncio.create_task(watch_disconnect()))
            tasks.append(asyncio.create_task(publish()))
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            pass
        finally:
            with mailbox.lock:
                mailbox.closed = True
            for task in tasks:
                task.cancel()
            service.unsubscribe(listener)
            # return_exceptions handles child cancellation, not cancellation of
            # gather itself. Keep draining the same children even if the ASGI
            # session is cancelled again while their finally blocks are running.
            drain = asyncio.gather(*tasks, return_exceptions=True)
            while not drain.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(drain)

        for result in drain.result():
            if isinstance(result, (asyncio.CancelledError, WebSocketDisconnect)):
                continue
            if isinstance(result, BaseException):
                raise result

    return app
