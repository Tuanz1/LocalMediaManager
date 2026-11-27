"""Open the OS native folder picker from the local backend.

The browser sandbox cannot expose a local directory's absolute path, so the
local FastAPI process asks the desktop environment directly. When the server
runs headless (NAS/Docker) a clear error is returned and the UI falls back to
manual path entry.
"""
import platform
import shutil
import subprocess
from pathlib import Path


class PickerUnavailable(RuntimeError):
    pass


def _escape(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _macos(title):
    if not shutil.which("osascript"):
        raise PickerUnavailable("未找到 osascript，无法打开目录选择器")
    script = (
        'tell application "System Events" to activate\n'
        f'set chosenFolder to POSIX path of (choose folder with prompt "{_escape(title)}")\n'
        "return chosenFolder"
    )
    return ["osascript", "-e", script]


def _windows(title):
    exe = shutil.which("powershell") or shutil.which("powershell.exe")
    if not exe:
        raise PickerUnavailable("未找到 PowerShell，无法打开目录选择器")
    script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$d.Description = '{_escape(title)}'; "
        "$d.ShowNewFolderButton = $true; "
        "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
        "Write-Output $d.SelectedPath }"
    )
    return [exe, "-NoProfile", "-STA", "-Command", script]


def _linux(title):
    if shutil.which("zenity"):
        return ["zenity", "--file-selection", "--directory", "--title", title]
    if shutil.which("kdialog"):
        return ["kdialog", "--getexistingdirectory", "--title", title]
    raise PickerUnavailable("未安装 zenity 或 kdialog，无法打开目录选择器")


def pick_folder(title="选择音乐目录"):
    """Return the absolute folder path, or None when the user cancels."""
    system = platform.system()
    if system == "Darwin":
        command = _macos(title)
    elif system == "Windows":
        command = _windows(title)
    elif system == "Linux":
        command = _linux(title)
    else:
        raise PickerUnavailable(f"暂不支持的系统：{system}")

    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=300, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise PickerUnavailable("目录选择超时") from exc
    except OSError as exc:
        raise PickerUnavailable(f"启动目录选择器失败：{exc}") from exc

    stderr = (result.stderr or "").strip()
    if result.returncode != 0:
        if any(token in stderr for token in ("User canceled", "-128", "canceled", "cancelled")):
            return None
        raise PickerUnavailable(stderr or f"目录选择器退出码 {result.returncode}")

    raw = (result.stdout or "").strip().splitlines()
    path = raw[-1].strip().rstrip("/") if raw else ""
    if not path:
        return None
    return str(Path(path).expanduser().resolve())
