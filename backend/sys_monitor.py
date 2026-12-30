"""Local system counters. No network requests or process enumeration."""

import ctypes as ct
import sys
from threading import Event, Lock, Thread
from time import monotonic, sleep


_DWORD = ct.c_uint32
_QWORD = ct.c_uint64
_GIB = 1024 ** 3
_TTL = 2.0
_MAX_ADAPTER_BUFFER = 256 * 1024


class _MemoryStatus(ct.Structure):
    _fields_ = [
        ("length", _DWORD), ("load", _DWORD),
        ("total_phys", _QWORD), ("avail_phys", _QWORD),
        ("total_page", _QWORD), ("avail_page", _QWORD),
        ("total_virtual", _QWORD), ("avail_virtual", _QWORD),
        ("avail_extended", _QWORD),
    ]


class _Adapter(ct.Structure):
    """Prefix of IP_ADAPTER_ADDRESSES, through OperStatus."""


_Adapter._fields_ = [
    ("length", _DWORD), ("index", _DWORD), ("next", ct.POINTER(_Adapter)),
    ("name", ct.c_void_p), ("unicast", ct.c_void_p), ("anycast", ct.c_void_p),
    ("multicast", ct.c_void_p), ("dns", ct.c_void_p), ("suffix", ct.c_void_p),
    ("description", ct.c_void_p), ("friendly_name", ct.c_void_p),
    ("address", ct.c_ubyte * 8), ("address_length", _DWORD),
    ("flags", _DWORD), ("mtu", _DWORD), ("kind", _DWORD), ("status", _DWORD),
]


def _network_type(connected, flags, interface):
    # WinINet's LAN flag also covers Wi-Fi. Prefer the active adapter type.
    if connected is False or flags & 0x20:  # INTERNET_CONNECTION_OFFLINE
        return "Offline"
    if interface:
        return interface
    if connected:
        return "LAN" if flags & 0x02 else "Online"
    return "Offline"


class _WindowsSampler:
    def __init__(self):
        kernel = ct.WinDLL("kernel32.dll")
        self._times = kernel.GetSystemTimes
        self._times.argtypes = [ct.POINTER(_QWORD)] * 3
        self._times.restype = ct.c_int
        self._memory = kernel.GlobalMemoryStatusEx
        self._memory.argtypes = [ct.POINTER(_MemoryStatus)]
        self._memory.restype = ct.c_int
        self._ticks = kernel.GetTickCount64
        self._ticks.argtypes = []
        self._ticks.restype = _QWORD
        try:
            self._connected = ct.WinDLL("wininet.dll").InternetGetConnectedState
            self._connected.argtypes = [ct.POINTER(_DWORD), _DWORD]
            self._connected.restype = ct.c_int
        except (OSError, AttributeError):
            self._connected = None
        try:
            self._adapters = ct.WinDLL("iphlpapi.dll").GetAdaptersAddresses
            self._adapters.argtypes = [_DWORD, _DWORD, ct.c_void_p, ct.c_void_p, ct.POINTER(_DWORD)]
            self._adapters.restype = _DWORD
        except (OSError, AttributeError):
            self._adapters = None
        # WinINet and IP Helper can take tens of milliseconds even with no
        # remote I/O. Prime once before the guard starts, never on a push.
        try:
            self._kind = self._read_network()
        except Exception:
            self._kind = "Offline"
        self._requested = Event()
        Thread(target=self._poll_network, name="NetworkStatus", daemon=True).start()

    def _poll_network(self):
        # One process-wide worker. Sleep indefinitely when nobody reads
        # metrics, and coalesce requests from concurrent REST/WS consumers.
        while True:
            try:
                if not self._requested.wait():
                    return
                # Prefetch for the next snapshot, leaving time for the OS call.
                sleep(_TTL - 0.1)
                self._requested.clear()
                self._kind = self._read_network()
            except Exception:
                # Retain the last good reading and service the next request.
                sleep(2.0)

    def network_type(self):
        self._requested.set()
        return self._kind

    def cpu_times(self):
        # FILETIME is two consecutive DWORDs, little-endian on Windows.
        idle, kernel, user = _QWORD(), _QWORD(), _QWORD()
        if not self._times(ct.byref(idle), ct.byref(kernel), ct.byref(user)):
            raise OSError("GetSystemTimes failed")
        return idle.value, kernel.value, user.value

    def memory(self):
        data = _MemoryStatus(length=ct.sizeof(_MemoryStatus))
        if not self._memory(ct.byref(data)):
            raise OSError("GlobalMemoryStatusEx failed")
        return data.total_phys, data.avail_phys

    def uptime_seconds(self):
        return self._ticks() // 1000

    def _interface(self):
        if not self._adapters:
            return None
        size = _DWORD(15 * 1024)
        # AF_UNSPEC; skip anycast, multicast, DNS and friendly names.
        for _ in range(4):  # Initial allocation plus at most three resizes.
            if not ct.sizeof(_Adapter) <= size.value <= _MAX_ADAPTER_BUFFER:
                return None
            buf = ct.create_string_buffer(size.value)
            result = self._adapters(0, 0x2E, None, buf, ct.byref(size))
            if result == 111:  # ERROR_BUFFER_OVERFLOW
                continue
            if result:
                return None
            ptr = ct.cast(buf, ct.POINTER(_Adapter))
            fallback = None
            while ptr:
                adapter = ptr.contents
                if (adapter.status == 1 and adapter.unicast and adapter.kind not in (24, 131)
                        and adapter.address_length and any(adapter.address[:adapter.address_length])):
                    if adapter.kind == 71:  # IF_TYPE_IEEE80211
                        return "WLAN"
                    if adapter.kind == 6:  # IF_TYPE_ETHERNET_CSMACD
                        return "LAN"
                    fallback = "Online"
                ptr = adapter.next
            return fallback

    def _read_network(self):
        flags = _DWORD()
        connected = None
        if self._connected:
            try:
                connected = bool(self._connected(ct.byref(flags), 0))
            except OSError:
                pass
        interface = None
        if connected is not False:
            try:
                interface = self._interface()
            except OSError:
                pass
        return _network_type(connected, flags.value, interface)


_native_lock = Lock()
_native = None


def _native_sampler():
    global _native
    # Concurrent first users must not start duplicate polling threads.
    with _native_lock:
        if _native is None:
            _native = _WindowsSampler()
        return _native


def _cpu_percent(previous, current):
    if previous is None:
        return 0.0
    idle, kernel, user = (now - old for now, old in zip(current, previous))
    total = kernel + user  # GetSystemTimes includes idle time in kernel.
    if min(idle, kernel, user) < 0 or total <= 0:
        return 0.0
    return round(100.0 * max(0, total - idle) / total, 1)


class SystemMonitor:
    """Inject a sampler with cpu_times, memory (total/available bytes),
    network_type and uptime_seconds methods for deterministic offline tests.
    """

    def __init__(self, sampler=None, *, clock=monotonic):
        if sampler is None and sys.platform == "win32":
            try:
                sampler = _native_sampler()
            except (AttributeError, OSError):
                pass
        self._sampler = sampler
        self._clock = clock
        self._lock = Lock()
        self._expires = float("-inf")
        self._previous = None
        self._cache = dict(cpu_percent=0.0, memory_percent=0.0, memory_used_gb=0.0,
                           memory_total_gb=0.0, network_online=False,
                           network_type="Offline", uptime_seconds=0)

    def _sample(self):
        # Preserve the last good reading per counter on transient OS failures.
        data = self._cache.copy()
        try:
            times = tuple(self._sampler.cpu_times())
            if len(times) == 3 and min(times) >= 0:
                data["cpu_percent"] = _cpu_percent(self._previous, times)
                self._previous = times
        except Exception:
            data["cpu_percent"] = 0.0
        try:
            total, available = self._sampler.memory()
            if total > 0:
                used = max(0, min(total, total - available))
                data.update(memory_percent=round(100.0 * used / total, 1),
                            memory_used_gb=round(used / _GIB, 1),
                            memory_total_gb=round(total / _GIB, 1))
        except Exception:
            pass
        try:
            kind = self._sampler.network_type()
            if kind in ("LAN", "WLAN", "Online", "Offline"):
                data.update(network_online=kind != "Offline", network_type=kind)
        except Exception:
            pass
        try:
            data["uptime_seconds"] = max(0, int(self._sampler.uptime_seconds()))
        except Exception:
            pass
        return data

    def snapshot(self) -> dict:
        if self._sampler is not None and self._clock() >= self._expires:
            # Another reader refreshing the counters must never stall a push.
            if self._lock.acquire(blocking=False):
                try:
                    if self._clock() >= self._expires:
                        self._cache = self._sample()
                        self._expires = self._clock() + _TTL
                finally:
                    self._lock.release()
        return self._cache.copy()
