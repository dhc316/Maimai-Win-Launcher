"""Cabinet button LEDs. Only the worker owns the optional serial transport."""

import colorsys
import logging
import math
import threading
import time

from .config import DEFAULT_CONFIG
from .touch_serial import Win32SerialTransport

log = logging.getLogger(__name__)
_WORKER_ALIVE = "LED shutdown timed out"
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
GUIDE = {0: (64, 255, 184), 3: (255, 80, 36), 4: (70, 193, 255), 7: (255, 50, 139)}
TEST_MODES = {"guide": "prism_guide", "rainbow": "prism_rainbow", "flash": "flash", "off": "off"}


def packet(command, payload=b""):
    body = bytes((0x11, 0x01, 1 + len(payload), command)) + bytes(payload)
    raw = body + bytes((sum(body) & 255,))
    return b"\xe0" + raw.replace(b"\xd0", b"\xd0\xcf").replace(b"\xe0", b"\xd0\xdf")


def set_button(index, rgb):
    if not 0 <= index < 8:
        raise ValueError("Invalid LED index")
    return packet(0x31, (index, *rgb))


def set_all(rgb):
    return packet(0x32, (0, 32, 0, *rgb, 0))


def set_fet(value):
    return packet(0x39, (value, 0, 0))


def set_top(rgb):
    return packet(0x3A, rgb)


UPDATE = packet(0x3C)
KEEPALIVE = packet(0xF1)


def sega_frame(colors):
    if len(colors) != 8:
        raise ValueError("Expected eight buttons")
    if all(rgb == colors[0] for rgb in colors):
        data = set_all(colors[0])
        if colors[0] == BLACK:
            data += set_fet(0) + set_top(BLACK)
    else:
        data = b"".join(set_button(i, rgb) for i, rgb in enumerate(colors))
    return data + UPDATE


def maimoller_report(colors, brightness=BLACK, top=BLACK, indicators=0):
    if len(colors) != 8 or any(len(rgb) != 3 for rgb in (*colors, brightness, top)):
        raise ValueError("Expected eight RGB buttons and two triples")
    return (b"\x01" + b"".join(bytes(rgb) for rgb in colors)
            + bytes((*brightness, *top, indicators)) + bytes(32))


def button_colors(mode, brightness, now, flashes):
    if mode == "off":
        return (BLACK,) * 8
    colors = []
    for i in range(8):
        if mode == "flash" or flashes[i] > now:
            rgb = WHITE
        elif mode == "prism_rainbow":
            rgb = [255 * v for v in colorsys.hsv_to_rgb((i / 8 + now / 5) % 1, 0.85, 1)]
        elif i in GUIDE:
            rgb = GUIDE[i]
        else:
            glow = 150 + 55 * math.sin(now * 2 + i / 2)
            rgb = [glow * v for v in colorsys.hsv_to_rgb(i / 8, 0.35, 1)]
        colors.append(tuple(round(v * brightness) for v in rgb))
    return tuple(colors)


class CabinetLEDService:
    def __init__(self, hid_service, winusb_service, *, serial_factory=Win32SerialTransport,
                 clock=time.monotonic, config=None):
        self._hid = hid_service
        self._usb = winusb_service
        self._serial_factory = serial_factory
        self._clock = clock
        self._control = threading.RLock()
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread = None
        self._started = False
        self._config = dict(config or DEFAULT_CONFIG["led_output"])
        self._released = True
        self._reason = self._error = ""
        self._connected = []
        self._flashes = [0.0] * 8
        self._preview = None
        self._serial = None
        self._retry_at = self._heartbeat = 0
        self._serial_error = ""
        self._fatal = ""
        self._blackout_error = ""

    def get_status(self):
        with self._lock:
            cfg = self._config
            return dict(enabled=cfg["enabled"], mode=cfg["mode"], brightness=cfg["brightness"],
                        connected_backends=self._connected.copy(), released=self._released,
                        release_reason=self._reason, last_error=self._error,
                        blackout_error=self._blackout_error)

    def start(self, config, *, paused=False):
        with self._control:
            self._started = True
            self.reload(config)
            if paused:
                self.release_sync("startup_yield")
            else:
                self.resume()

    def reload(self, config):
        with self._control:
            if self._thread and not self.release_sync("config_change"):
                raise RuntimeError("LED release not confirmed")
            with self._lock:
                self._config = dict(config)

    def resume(self):
        with self._control:
            if self._fatal:
                return False
            if not self._started or not self._config["enabled"]:
                return True
            if self._thread:
                return not self._cancel.is_set() and self._thread.is_alive()
            self._cancel.clear()
            self._retry_at = self._heartbeat = 0
            self._serial_error = ""
            with self._lock:
                self._released = False
                self._reason = self._error = ""
                self._blackout_error = ""
            self._thread = threading.Thread(target=self._run, daemon=True, name="CabinetLED")
            self._thread.start()
            return True

    def release_sync(self, reason, timeout=1.5):
        with self._control:
            self._cancel.set()
            with self._lock:
                self._reason = reason
                self._preview = None
                self._flashes = [0.0] * 8
            if self._thread:
                self._thread.join(timeout)
                if self._thread.is_alive():
                    with self._lock:
                        self._fatal = self._fatal or _WORKER_ALIVE
                        self._error = self._fatal
                    return False
                self._thread = None
            with self._lock:
                if self._fatal == _WORKER_ALIVE:
                    self._fatal = ""
                self._released = not self._fatal
                self._error = self._fatal
                return self._released

    def flash_button(self, button):
        with self._lock:
            if 1 <= button <= 8 and not self._released and not self._cancel.is_set():
                self._flashes[button - 1] = self._clock() + 0.180

    def test(self, effect):
        if effect not in TEST_MODES:
            raise ValueError("Invalid LED effect")
        with self._lock:
            if not self._config["enabled"] or self._released or self._cancel.is_set():
                raise ValueError("LED output is disabled or released")
            self._preview = (TEST_MODES[effect], self._clock() + (0.18 if effect == "flash" else 3.0))

    def _colors(self, now):
        with self._lock:
            mode = self._config["mode"]
            if self._preview and now < self._preview[1]:
                mode = self._preview[0]
            return button_colors(mode, self._config["brightness"], now, self._flashes)

    def _close_serial(self):
        port, self._serial = self._serial, None
        if port is not None:
            try:
                if (port.close() is False or getattr(port, "is_open", False) is True
                        or getattr(port, "close_confirmed", None) is False):
                    raise OSError("LED serial close not confirmed")
            except Exception as exc:
                with self._lock:
                    self._fatal = f"LED serial close failed: {exc}"
                self._cancel.set()

    def _send(self, colors, now, *, final=False):
        connected, errors = [], []
        data = sega_frame(colors)
        for name, service, method, payload in (
            ("maimoller", self._hid, "send_maimoller_led", maimoller_report(colors)),
            ("npro_winusb", self._usb, "send_npro_led", data),
        ):
            send = getattr(service, method, None)
            if send is None:
                continue
            try:
                if name == "npro_winusb" and not final and now >= self._heartbeat:
                    if send(KEEPALIVE):
                        self._heartbeat = now + 1
                if send(payload):
                    connected.append(name)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        cfg = self._config
        try:
            if not final and cfg["serial_port"] and self._serial is None and now >= self._retry_at:
                self._serial = self._serial_factory(cfg["serial_port"], cfg["serial_baudrate"])
                self._serial.open()
            if self._serial is not None:
                # Drop unread board ACKs without flushing pending output.
                if not final and hasattr(self._serial, "discard_input"):
                    self._serial.discard_input()
                if self._serial.write(data) is False:
                    raise OSError("LED serial write failed")
                self._serial_error = ""
                connected.append("serial")
        except Exception as exc:
            self._serial_error = f"serial: {exc}"
            self._retry_at = now + 2
            self._close_serial()
            if final:
                errors.append(self._serial_error)
        if final:
            self._close_serial()
            if errors:
                log.warning("LED final blackout failed: %s", "; ".join(errors))
        with self._lock:
            self._connected = [] if final else connected
            if final:
                self._blackout_error = "; ".join(errors)
                self._error = self._fatal
            else:
                self._error = self._fatal or "; ".join(filter(None, (*errors, self._serial_error)))
        # Allow the serial UART to drain at low baud rates (8N1).
        return max(0.05, len(data) * 10 / cfg["serial_baudrate"]) if self._serial else 0.05

    def _run(self):
        try:
            while not self._cancel.is_set():
                now = self._clock()
                interval = self._send(self._colors(now), now)
                self._cancel.wait(max(0.001, now + interval - self._clock()))
        finally:
            self._send((BLACK,) * 8, self._clock(), final=True)
