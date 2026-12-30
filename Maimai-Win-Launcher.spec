# Build with: python -m PyInstaller --clean --distpath dist/Maimai-Win-Launcher Maimai-Win-Launcher.spec
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules


a = Analysis(
    ["app.py"],
    binaries=collect_dynamic_libs("pythonnet"),
    datas=[
        ("frontend", "frontend"),
        *collect_data_files("pythonnet"),
        *collect_data_files("webview", subdir="js"),
    ],
    hiddenimports=collect_submodules("webview") + collect_submodules("uvicorn"),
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
