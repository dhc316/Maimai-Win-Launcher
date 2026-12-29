"""Per-user startup registration. No registry access at import time."""
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.sax.saxutils import escape

if sys.platform == "win32":
    import winreg
else:
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "Maimai-Win-Launcher"
LEGACY_VALUE_NAME = "MaimaiCabDock"


def build_autostart_command(app_entry: Path | None = None,
                            config_path: Path | None = None) -> str:
    if getattr(sys, "frozen", False):
        entry = Path(sys.executable).resolve()
        command = f'"{sys.executable}"'
    else:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        entry = Path(app_entry or Path(__file__).resolve().parents[1] / "app.py").resolve()
        command = f'"{pythonw if pythonw.is_file() else sys.executable}" "{entry}"'
    if config_path is not None:
        config = Path(config_path).expanduser().resolve()
        if config != (entry.parent / "config.json").resolve():
            command += f' --config "{config}"'
    return command


def get_autostart_status(reg_path=RUN_KEY, value_name=VALUE_NAME, *, registry=None) -> dict:
    reg = winreg if registry is None else registry
    if reg is not None:
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, reg_path, 0, reg.KEY_READ) as key:
                command, _ = reg.QueryValueEx(key, value_name)
                if isinstance(command, str) and command.strip():
                    return {"enabled": True, "command": command}
        except FileNotFoundError:
            pass
    return {"enabled": False, "command": ""}


def _delete_run_value(reg, reg_path, value_name):
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, reg_path, 0, reg.KEY_SET_VALUE) as key:
            reg.DeleteValue(key, value_name)
    except FileNotFoundError:
        pass


def set_autostart(enabled: bool, command: str | None = None, reg_path=RUN_KEY,
                  value_name=VALUE_NAME, *, registry=None) -> dict:
    reg = winreg if registry is None else registry
    if reg is None:
        raise OSError("Windows registry unavailable")
    if enabled:
        command = build_autostart_command() if command is None else command
        if not command.strip() or "\0" in command:
            raise ValueError("Invalid startup command")
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, reg_path, 0, reg.KEY_SET_VALUE) as key:
            reg.SetValueEx(key, value_name, 0, reg.REG_SZ, command)
    else:
        _delete_run_value(reg, reg_path, value_name)
    status = get_autostart_status(reg_path, value_name, registry=reg)
    if reg_path == RUN_KEY and value_name == VALUE_NAME:
        if status["enabled"] != enabled or (enabled and status["command"] != command):
            raise OSError("Startup Run value verification failed")
        _delete_run_value(reg, reg_path, LEGACY_VALUE_NAME)
    return status


class LogonTask:
    """Current user only. No stored credentials, service account or shell."""

    def __init__(self, *, runner=None, system_dir=None):
        self._run = runner or subprocess.run
        self._system = system_dir
        self._sid = None

    def _invoke(self, tool, *args, check=True):
        if self._system is None:
            from .win32_ops import _system_dir
            self._system = _system_dir()
        try:
            result = self._run([str(self._system / tool), *args], capture_output=True,
                               timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"{tool} timed out") from exc
        if check and result.returncode:
            raise OSError(f"{tool} {args[0]} failed ({result.returncode})")
        return result

    @property
    def name(self):
        return self._task_name(VALUE_NAME)

    def _task_name(self, prefix):
        if self._sid is None:
            output = self._invoke("whoami.exe", "/user", "/fo", "csv", "/nh").stdout
            match = re.search(rb'"(S-1-\d+(?:-\d+)+)"\s*$', output)
            if not match:
                raise OSError("Cannot identify current user SID")
            self._sid = match[1].decode("ascii")
        return f"{prefix}-{self._sid}"

    def _listed(self, name):
        tasks = self._invoke("schtasks.exe", "/Query", "/FO", "CSV", "/NH").stdout
        return (f'"\\{name}"').encode() in tasks

    def query(self):
        result = self._invoke("schtasks.exe", "/Query", "/TN", self.name, "/XML", check=False)
        if result.returncode:
            # Don't treat access denied / an unavailable scheduler as successful removal.
            if self._listed(self.name):
                raise OSError("Cannot read startup task")
            return {"enabled": False, "command": ""}
        data = result.stdout
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else (
            "utf-16-le" if b"\0" in data[:16] else "oem" if sys.platform == "win32" else "utf-8")
        try:
            root = ET.fromstring(data.decode(encoding).strip())
        except (ET.ParseError, UnicodeError) as exc:
            raise OSError("Invalid startup task XML") from exc
        exe = root.findtext("./{*}Actions/{*}Exec/{*}Command")
        args = root.findtext("./{*}Actions/{*}Exec/{*}Arguments", "")
        enabled = (bool(exe) and root.findtext("./{*}Settings/{*}Enabled") != "false"
                   and root.find("./{*}Triggers/{*}LogonTrigger") is not None
                   and root.findtext("./{*}Triggers/{*}LogonTrigger/{*}Enabled") != "false"
                   and root.findtext("./{*}Principals/{*}Principal/{*}RunLevel") == "HighestAvailable")
        return {"enabled": enabled, "command": f'"{exe}" {args}'.rstrip() if exe else ""}

    def register(self, command):
        match = re.fullmatch(r'"([^"\r\n\0]+)"(?: --config "([^"\r\n\0]+)")?', command)
        if not match or not Path(match[1]).is_absolute():
            raise ValueError("Invalid packaged startup command")
        name = self.name
        exe, config = match.groups()
        args = f'<Arguments>--config "{escape(config)}"</Arguments>' if config else ""
        # XML expresses /SC ONLOGON /RL HIGHEST /IT, but also scopes the
        # trigger to this SID and removes the default three-day execution limit.
        xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger><UserId>{self._sid}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="User"><UserId>{self._sid}</UserId>
    <LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel>
  </Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="User"><Exec><Command>{escape(exe)}</Command>{args}
    <WorkingDirectory>{escape(str(Path(exe).parent))}</WorkingDirectory></Exec></Actions>
</Task>"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "task.xml"
            path.write_text(xml, encoding="utf-16")
            self._invoke("schtasks.exe", "/Create", "/TN", name, "/XML", str(path), "/F")

    def _remove(self, name):
        result = self._invoke("schtasks.exe", "/Delete", "/TN", name, "/F", check=False)
        if result.returncode and self._listed(name):
            raise OSError("Cannot remove startup task")

    def remove(self):
        self._remove(self.name)

    def remove_legacy(self):
        self._remove(self._task_name(LEGACY_VALUE_NAME))


class ConfiguredAutostart:
    """Bind the launcher's configuration to this guard's startup registration."""

    def __init__(self, config_path: Path, *, task=None, registry=None):
        self.command = build_autostart_command(config_path=config_path)
        self._registry = {} if registry is None else {"registry": registry}
        self._task = task
        if task is None and getattr(sys, "frozen", False) and sys.platform == "win32":
            self._task = LogonTask()
        self._lock = threading.Lock()
        self._cached = None

    def snapshot(self):
        # Guard/WS snapshots must never start a subprocess or wait for an edit.
        if self._task is None:
            return self.get_autostart_status()
        return dict(self._cached or {"enabled": False, "command": ""})

    def get_autostart_status(self) -> dict:
        if self._task is None:
            return get_autostart_status(**self._registry)
        with self._lock:
            self._cached = self._task.query()
            return self._cached.copy()

    def set_autostart(self, enabled: bool) -> dict:
        with self._lock:
            if self._task is None:
                status = set_autostart(enabled, command=self.command, **self._registry)
                if sys.platform == "win32" and not self._registry:
                    task = LogonTask()
                    task.remove()
                    task.remove_legacy()
                return status
            if enabled:
                self._task.register(self.command)
            else:
                self._task.remove()
            self._cached = self._task.query()
            if (self._cached["enabled"] != enabled
                    or enabled and self._cached["command"] != self.command
                    or not enabled and self._cached["command"]):
                raise OSError("Startup task verification failed")
            set_autostart(False, **self._registry)
            self._task.remove_legacy()
            return self._cached.copy()
