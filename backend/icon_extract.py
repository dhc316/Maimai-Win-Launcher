"""Read Windows application icons without launching the target."""

import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import shutil
import stat

from PIL import Image

from .win32_ops import local_asset_path


class _IconInfo(c.Structure):
    _fields_ = [("fIcon", w.BOOL), ("xHotspot", w.DWORD), ("yHotspot", w.DWORD),
                ("hbmMask", w.HBITMAP), ("hbmColor", w.HBITMAP)]


class _BitmapInfoHeader(c.Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
                ("biPlanes", w.WORD), ("biBitCount", w.WORD), ("biCompression", w.DWORD),
                ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG),
                ("biYPelsPerMeter", w.LONG), ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]


class _ShellFileInfo(c.Structure):
    _fields_ = [("hIcon", w.HICON), ("iIcon", c.c_int), ("dwAttributes", w.DWORD),
                ("szDisplayName", w.WCHAR * 260), ("szTypeName", w.WCHAR * 80)]


def _bind(fn, result, *args):
    fn.restype, fn.argtypes = result, args


if os.name == "nt":
    _user = c.WinDLL("user32")
    _gdi = c.WinDLL("gdi32")
    _shell = c.WinDLL("shell32")
    _ole = c.WinDLL("ole32")
    _private_extract = getattr(_user, "PrivateExtractIconsW", None)
    if _private_extract:
        _bind(_private_extract, w.UINT, w.LPCWSTR, c.c_int, c.c_int, c.c_int,
              c.POINTER(w.HICON), c.POINTER(w.UINT), w.UINT, w.UINT)
    _bind(_shell.SHGetFileInfoW, c.c_size_t, w.LPCWSTR, w.DWORD,
          c.POINTER(_ShellFileInfo), w.UINT, w.UINT)
    _bind(_ole.CoInitializeEx, w.LONG, c.c_void_p, w.DWORD)
    _bind(_ole.CoUninitialize, None)
    _bind(_user.GetIconInfo, w.BOOL, w.HICON, c.POINTER(_IconInfo))
    _bind(_user.DestroyIcon, w.BOOL, w.HICON)
    _bind(_user.GetDC, w.HDC, w.HWND)
    _bind(_user.ReleaseDC, c.c_int, w.HWND, w.HDC)
    _bind(_gdi.GetDIBits, c.c_int, w.HDC, w.HBITMAP, w.UINT, w.UINT,
          c.c_void_p, c.POINTER(_BitmapInfoHeader), w.UINT)
    _bind(_gdi.DeleteObject, w.BOOL, w.HANDLE)


def _load_icon(path: str, size: int):
    if _private_extract and path.lower().endswith((".exe", ".ico", ".dll")):
        handle = w.HICON()
        count = _private_extract(path, 0, size, size, c.byref(handle), None, 1, 0)
        if handle.value:
            if count == 1:
                return handle.value
            _user.DestroyIcon(handle)

    # Let the shell interpret shortcut icon locations. Worker threads may not
    # have a COM apartment yet; balance only our own successful initialization.
    hr = _ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    try:
        info = _ShellFileInfo()
        _shell.SHGetFileInfoW(path, 0, c.byref(info), c.sizeof(info), 0x100)  # ICON | LARGEICON
        return info.hIcon
    finally:
        if hr >= 0:
            _ole.CoUninitialize()


def _bitmap(dc, handle) -> Image.Image:
    # Query the actual dimensions first: the shell need not honor the requested size.
    header = _BitmapInfoHeader(biSize=c.sizeof(_BitmapInfoHeader))
    if not _gdi.GetDIBits(dc, handle, 0, 0, None, c.byref(header), 0):
        raise OSError("Cannot query icon bitmap")
    width, height = header.biWidth, abs(header.biHeight)
    if not (0 < width <= 4096 and 0 < height <= 8192):
        raise ValueError("Invalid icon bitmap size")
    # A negative height requests top-down rows; 32-bit BI_RGB needs no padding.
    header = _BitmapInfoHeader(biSize=c.sizeof(header), biWidth=width, biHeight=-height,
                               biPlanes=1, biBitCount=32)
    pixels = (c.c_ubyte * (width * height * 4))()
    if _gdi.GetDIBits(dc, handle, 0, height, pixels, c.byref(header), 0) != height:
        raise OSError("Cannot read icon bitmap")
    return Image.frombytes("RGBA", (width, height), bytes(pixels), "raw", "BGRA")


def _rgba(color: Image.Image | None, mask: Image.Image | None) -> Image.Image:
    if color is not None and color.getchannel("A").getbbox():
        return color
    if mask is None:
        if color is None:
            raise ValueError("Missing icon bitmaps")
        color.putalpha(255)
        return color
    if color is None:
        # Monochrome HICONs stack the AND and XOR planes in one bitmap.
        width, height = mask.width, mask.height // 2
        color = mask.crop((0, height, width, height * 2))
        mask = mask.crop((0, 0, width, height))
    # In an AND mask a set bit preserves the background, i.e. zero opacity.
    color.putalpha(mask.getchannel("R").point(lambda value: 255 - value))
    return color


def _read_icon(handle) -> Image.Image:
    info = _IconInfo()
    if not _user.GetIconInfo(handle, c.byref(info)):
        raise OSError("Cannot get icon info")
    try:
        dc = _user.GetDC(None)
        if not dc:
            raise OSError("Cannot get screen DC")
        try:
            color = _bitmap(dc, info.hbmColor) if info.hbmColor else None
            mask = _bitmap(dc, info.hbmMask) if info.hbmMask else None
            return _rgba(color, mask)
        finally:
            _user.ReleaseDC(None, dc)
    finally:
        for bitmap in (info.hbmColor, info.hbmMask):
            if bitmap:
                _gdi.DeleteObject(bitmap)


@lru_cache(maxsize=128)
def _extract(path: str, mtime_ns: int, size: int) -> bytes:
    """Cache immutable PNGs only, never native handles or transient failures."""
    # The shell can supply a generic file-type icon even for inaccessible files.
    with open(path, "rb"):
        pass
    handle = _load_icon(path, size)
    if not handle:
        raise OSError("No icon available")
    try:
        image = _read_icon(handle)
    finally:
        _user.DestroyIcon(handle)
    if image.size != (size, size):
        image = image.resize((size, size), Image.Resampling.LANCZOS)
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def extract_icon_png(path: str, size: int = 64) -> bytes | None:
    """Return a square RGBA PNG, or None for unavailable or unreadable targets."""
    if (os.name != "nt" or not isinstance(path, str)
            or type(size) is not int or not 1 <= size <= 4096):
        return None
    try:
        name = os.path.expandvars(path.strip().strip('"'))
        if not name or "\0" in name:
            return None
        if name.lower().startswith("ms-settings:"):
            target = Path(os.environ["SystemRoot"]) / "ImmersiveControlPanel" / "SystemSettings.exe"
        else:
            if Path(name).name == name:
                name = shutil.which(name) or name
            target = Path(name)
        target = local_asset_path(str(target))
        if target is None:
            return None
        info = target.stat()
        if not stat.S_ISREG(info.st_mode):
            return None
        return _extract(os.path.normcase(str(target)), info.st_mtime_ns, size)
    except (OSError, ValueError, RuntimeError, KeyError, OverflowError, c.ArgumentError):
        return None
