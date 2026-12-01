import ctypes
import os
import subprocess
import sys
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


SHORTCUT_NAME = "微信学习资料智能归档管理器.lnk"
DESKTOP_FOLDER_ID = UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")

_SAVE_SHORTCUT = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new()
try {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($env:WSM_SHORTCUT_FILE)
    $link.TargetPath = $env:WSM_SHORTCUT_TARGET
    $link.WorkingDirectory = [IO.Path]::GetDirectoryName($env:WSM_SHORTCUT_TARGET)
    $link.Description = $env:WSM_SHORTCUT_DESCRIPTION
    if ($env:WSM_SHORTCUT_ICON) {
        $link.IconLocation = $env:WSM_SHORTCUT_ICON + ',0'
    }
    $link.Save()
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def windows_desktop_directory() -> Path:
    """Resolve the signed-in user's Desktop, including redirected folders."""
    if sys.platform != "win32":
        raise OSError("桌面快捷方式仅支持 Windows。")

    desktop_id = (ctypes.c_byte * 16).from_buffer_copy(DESKTOP_FOLDER_ID.bytes_le)
    path = ctypes.c_wchar_p()
    get_folder = ctypes.windll.shell32.SHGetKnownFolderPath
    get_folder.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p),
    ]
    get_folder.restype = ctypes.c_long
    free = ctypes.windll.ole32.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    result = get_folder(desktop_id, 0, None, ctypes.byref(path))
    try:
        if result != 0 or not path.value:
            raise OSError(f"无法获取当前用户的桌面目录（0x{result & 0xFFFFFFFF:08X}）。")
        return Path(path.value)
    finally:
        if path:
            free(path)


def create_desktop_shortcut(
    target: Path, *, desktop: Path | None = None, icon: Path | None = None,
) -> tuple[Path, bool]:
    """Create the shortcut after caller confirmation; return its path and creation status."""
    if sys.platform != "win32":
        raise OSError("桌面快捷方式仅支持 Windows。")

    target = target.resolve(strict=True)
    if not target.is_file() or target.suffix.lower() not in {".exe", ".cmd"}:
        raise ValueError("请指定可用的 Windows 程序或启动文件。")
    directory = windows_desktop_directory() if desktop is None else desktop
    link = directory / SHORTCUT_NAME
    if link.is_symlink() or link.is_file():
        return link, False

    powershell = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )

    # Keep the final pathname untouched until Windows has written a complete shortcut.
    with TemporaryDirectory(prefix=".wsm-shortcut-", dir=directory) as folder:
        prepared = Path(folder) / SHORTCUT_NAME
        env = {
            **os.environ,
            "WSM_SHORTCUT_FILE": str(prepared),
            "WSM_SHORTCUT_TARGET": str(target),
            "WSM_SHORTCUT_DESCRIPTION": link.stem,
            "WSM_SHORTCUT_ICON": str(icon.resolve()) if icon is not None and icon.is_file() else "",
        }
        command = b64encode(_SAVE_SHORTCUT.encode("utf-16-le")).decode("ascii")
        try:
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                env=env, capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as error:
            raise OSError("Windows 创建桌面快捷方式超时。") from error
        if result.returncode != 0 or not prepared.is_file():
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            message = f"Windows 无法保存快捷方式（退出代码 {result.returncode}）。"
            raise OSError(f"{message}\n{detail}" if detail else message)
        try:
            prepared.rename(link)
        except FileExistsError:
            if link.is_file() or link.is_symlink():
                return link, False
            raise
    return link, True


