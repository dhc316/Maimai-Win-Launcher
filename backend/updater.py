"""GitHub Releases updater: pinned repository, validated redirects and staged replacement."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

APP_VERSION = "1.3.0"
GITHUB_REPO = "dhc316/Maimai-Win-Launcher"
ASSET = "Maimai-Win-Launcher.exe"
API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ASSET_HOSTS = {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}
MAX_SIZE = 200 * 1024 * 1024
MAX_METADATA = 2 * 1024 * 1024


def semver(tag):
    """Comparison key: numeric prerelease identifiers sort before text, releases last."""
    num = r"(0|[1-9][0-9]*)"
    ids = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
    match = re.fullmatch(rf"[vV]?{num}\.{num}\.{num}(?:-({ids}))?(?:\+{ids})?", tag)
    if not match:
        raise ValueError("Invalid release version")
    pre = match[4]
    parts = []
    for item in pre.split(".") if pre else ():
        if item.isdigit():
            if item != "0" and item.startswith("0"):
                raise ValueError("Invalid prerelease identifier")
            parts.append((0, int(item)))
        else:
            parts.append((1, item))
    return (*map(int, match.groups()[:3]), pre is None, tuple(parts))


def _allowed(url, hosts):
    if not isinstance(url, str) or "\\" in url or any(ord(c) <= 32 for c in url):
        return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.netloc.lower() in hosts
                and not parsed.fragment and bool(parsed.path))
    except ValueError:
        return False


class _Redirects(HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl, self.hosts):
            raise ValueError("Unsafe GitHub redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, *, timeout):
    hosts = {"api.github.com"} if url == API_URL else ASSET_HOSTS
    if not _allowed(url, hosts):
        raise ValueError("Unsafe GitHub URL")
    request = Request(url, headers={"User-Agent": f"Maimai-Win-Launcher/{APP_VERSION}"})
    return build_opener(_Redirects(hosts)).open(request, timeout=timeout)


def _checksum(notes):
    # A checksum list may contain separate zip / exe entries. Never guess between hashes.
    hashes = set()
    named = set()
    for line in notes.splitlines():
        matches = re.findall(r"(?<![a-zA-Z0-9])[0-9a-fA-F]{64}(?![a-zA-Z0-9])", line)
        hashes.update(value.lower() for value in matches)
        if ASSET.lower() in line.lower():
            named.update(value.lower() for value in matches)
    values = named or hashes
    return next(iter(values)) if len(values) == 1 else ""


# Keep executable paths out of PowerShell syntax. The inline script cannot be
# swapped on disk and retries File.Replace while the one-file parent exits.
_RESTART = r"""
$ErrorActionPreference = 'Stop'
$exe = $env:MWL_TARGET
$new = $exe + '.new'
$bak = $exe + '.' + [Guid]::NewGuid().ToString('N') + '.bak'
$installed = $false
try {
    $old = Get-Process -Id ([int]$env:MWL_PID) -ErrorAction SilentlyContinue
    if ($old -and !$old.WaitForExit(60000)) { throw 'Launcher shutdown timed out' }
    if ((Get-FileHash -LiteralPath $new -Algorithm SHA256).Hash -ne $env:MWL_SHA) {
        throw 'Invalid staged update'
    }
    for ($i = 0; $i -lt 100; $i++) {
        try {
            [IO.File]::Replace($new, $exe, $bak)
            $installed = $true
            break
        } catch [IO.IOException] { Start-Sleep -Milliseconds 200 }
    }
    if (!$installed) { throw 'Unable to replace launcher' }
    $file = [IO.File]::OpenRead($exe)
    try {
        if ((Get-FileHash -InputStream $file -Algorithm SHA256).Hash -ne $env:MWL_SHA) {
            throw 'Invalid installed update'
        }
        $start = New-Object System.Diagnostics.ProcessStartInfo
        $start.FileName = $exe
        $start.Arguments = $env:MWL_ARGS
        $start.WorkingDirectory = $env:MWL_CWD
        $start.UseShellExecute = $false
        [void][Diagnostics.Process]::Start($start)
    } finally { $file.Dispose() }
} catch {
    if ($installed) {
        [IO.File]::Replace($bak, $exe, $new)
        [IO.File]::Delete($new)
    }
    throw
} finally {
    if (!$installed) { [IO.File]::Delete($new) }
}
"""


def schedule_restart(executable, sha256, *, spawn=subprocess.Popen):
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = base64.b64encode(_RESTART.encode("utf-16le")).decode("ascii")
    env = dict(os.environ, MWL_TARGET=str(executable), MWL_PID=str(os.getpid()),
               MWL_ARGS=subprocess.list2cmdline(sys.argv[1:]), MWL_CWD=os.getcwd(),
               MWL_SHA=sha256, PYINSTALLER_RESET_ENVIRONMENT="1")
    spawn([str(shell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
          creationflags=0x08000000, env=env, cwd=str(shell.parent), close_fds=True)


class Updater:
    def __init__(self, *, opener=_open, frozen=None, executable=None, restart=schedule_restart):
        self._open = opener
        self._frozen = getattr(sys, "frozen", False) if frozen is None else frozen
        self._exe = Path(executable or sys.executable).absolute()
        self._restart = restart
        self._lock = threading.Lock()
        self._pending = False

    def _request(self, url):
        response = self._open(url, timeout=10)
        hosts = {"api.github.com"} if url == API_URL else ASSET_HOSTS
        if not _allowed(getattr(response, "url", url), hosts) or getattr(response, "status", 200) != 200:
            response.close()
            raise ValueError("Unexpected GitHub response")
        return response

    def _release(self):
        with self._request(API_URL) as response:
            data = response.read(MAX_METADATA + 1)
        if len(data) > MAX_METADATA:
            raise ValueError("GitHub release metadata too large")
        release = json.loads(data)
        if not isinstance(release, dict) or not isinstance(release.get("tag_name"), str):
            raise ValueError("Invalid GitHub release")
        tag = release["tag_name"]
        newer = semver(tag) > semver(APP_VERSION)
        notes = release.get("body") or ""
        assets = release.get("assets") or []
        if not isinstance(notes, str) or not isinstance(assets, list):
            raise ValueError("Invalid GitHub release metadata")
        digest = _checksum(notes)
        url, size = "", 0
        for asset in assets:
            if not isinstance(asset, dict) or asset.get("name") != ASSET:
                continue
            candidate, length = asset.get("browser_download_url"), asset.get("size")
            if _allowed(candidate, ASSET_HOSTS) and type(length) is int and 0 < length <= MAX_SIZE:
                url, size = candidate, length
                break
        page = release.get("html_url")
        if not _allowed(page, {"github.com"}):
            page = f"https://github.com/{GITHUB_REPO}/releases/latest"
        return dict(current_version=APP_VERSION, latest_version=tag.lstrip("vV"), has_update=newer,
                    release_url=page, asset_name=ASSET if url else "", asset_size=size,
                    sha256=digest, notes=notes,
                    can_self_update=bool(self._frozen and newer and url and digest)), url

    def check(self):
        return self._release()[0]

    def apply(self, confirm):
        if confirm is not True or not self._frozen:
            raise ValueError("Self-update requires a frozen launcher and confirm=true")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Update in progress")
        try:
            if self._pending:
                raise RuntimeError("Restart pending")
            info, url = self._release()
            if not info["can_self_update"]:
                raise ValueError("No eligible release with a verified asset and SHA256")
            staged = self._exe.with_name(self._exe.name + ".new")
            digest, size = hashlib.sha256(), 0
            # Exclusive creation: never truncate or remove an existing file or link.
            stream = staged.open("xb")
            try:
                with stream, self._request(url) as response:
                    while chunk := response.read(128 * 1024):
                        size += len(chunk)
                        if size > min(info["asset_size"], MAX_SIZE):
                            raise ValueError("Update exceeds declared size or 200 MiB")
                        digest.update(chunk)
                        stream.write(chunk)
                    if size != info["asset_size"] or digest.hexdigest() != info["sha256"]:
                        raise ValueError("Update size or SHA256 mismatch")
                    stream.flush()
                    os.fsync(stream.fileno())
                self._restart(self._exe, info["sha256"])
            except BaseException:
                staged.unlink(missing_ok=True)
                raise
            self._pending = True
            return {"ok": True, "restarting": True}
        finally:
            self._lock.release()
