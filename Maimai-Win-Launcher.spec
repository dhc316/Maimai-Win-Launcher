# Build with: python -m PyInstaller --clean --noconfirm --distpath dist/Maimai-Win-Launcher Maimai-Win-Launcher.spec
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

_WIN_WEBVIEW_SUBMODULES = [
    m for m in collect_submodules("webview")
    if not any(
        m.startswith(prefix)
        for prefix in (
            "webview.platforms.android",
            "webview.platforms.cef",
            "webview.platforms.cocoa",
            "webview.platforms.gtk",
            "webview.platforms.qt",
        )
    )
]

_UVICORN_SUBMODULES = [
    m for m in collect_submodules("uvicorn")
    if "watchfiles" not in m and "watchgod" not in m and "uvloop" not in m
]

_EXCLUDES = [
    # Heavy optional/dev packages never used by Maimai-Win-Launcher
    "numpy",
    "scipy",
    "pandas",
    "matplotlib",
    "lxml",
    "Cython",
    "cython",
    "cryptography",
    "pygments",
    "rich",
    "trio",
    "watchfiles",
    "watchgod",
    "uvloop",
    "tkinter",
    "_tkinter",
    "tcl",
    "tk",
    "pytest",
    "IPython",
    "jupyter",
    "setuptools",
    "pkg_resources",
    "pip",
    "wheel",
    "pydoc",
    "doctest",
    # Non-Windows pywebview backends
    "webview.platforms.android",
    "webview.platforms.cef",
    "webview.platforms.cocoa",
    "webview.platforms.gtk",
    "webview.platforms.qt",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "gi",
    "qtpy",
]

a = Analysis(
    ["app.py"],
    binaries=collect_dynamic_libs("pythonnet"),
    datas=[
        ("frontend", "frontend"),
        *collect_data_files("pythonnet"),
        *collect_data_files("webview", subdir="js"),
    ],
    hiddenimports=_WIN_WEBVIEW_SUBMODULES + _UVICORN_SUBMODULES,
    excludes=_EXCLUDES,
)
pyz = PYZ(a.pure)

# One-file mode extracts the managed assemblies locally at launch. Shipping
# loose DLLs lets Windows mark them as Internet-zone files during transfer,
# which prevents .NET Framework from loading them (0x80131515).
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Maimai-Win-Launcher",
    icon="frontend/assets/app_icon.ico",
    console=False,
    uac_admin=True,
    upx=False,
)
