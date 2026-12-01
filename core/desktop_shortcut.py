import ctypes
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID


SHORTCUT_NAME = "微信学习资料智能归档管理器.lnk"
DESKTOP_FOLDER_ID = UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")

# Interfaces used by the Windows Shell Link COM object.
SHELL_LINK_CLASS = UUID("00021401-0000-0000-C000-000000000046")
SHELL_LINK_W = UUID("000214F9-0000-0000-C000-000000000046")
PERSIST_FILE = UUID("0000010B-0000-0000-C000-000000000046")


def _com_method(interface, slot, result_type, *arg_types):
    table = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *arg_types)(table[slot])


def _check_hresult(result, operation):
    if result < 0:
        raise OSError(f"Windows 无法保存快捷方式（{operation}，0x{result & 0xFFFFFFFF:08X}）。")


def _save_shell_link(prepared, target, description, icon):
    # IShellLinkW and IPersistFile keep the full paths in Unicode on any Windows locale.
    ole = ctypes.windll.ole32
    pointer = ctypes.c_void_p
    hresult = ctypes.c_long
    ole.CoInitializeEx.argtypes = [pointer, ctypes.c_ulong]
    ole.CoInitializeEx.restype = hresult
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    ole.CoCreateInstance.argtypes = [pointer, pointer, ctypes.c_ulong, pointer, ctypes.POINTER(pointer)]
    ole.CoCreateInstance.restype = hresult
    initialized = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if initialized & 0xFFFFFFFF != 0x80010106:  # RPC_E_CHANGED_MODE
        _check_hresult(initialized, "CoInitializeEx")
    link, persist = pointer(), pointer()
    shell_class, shell_interface, file_interface = (
        (ctypes.c_byte * 16).from_buffer_copy(guid.bytes_le)
        for guid in (SHELL_LINK_CLASS, SHELL_LINK_W, PERSIST_FILE)
    )
    wide = ctypes.c_wchar_p
    try:
        _check_hresult(
            ole.CoCreateInstance(shell_class, None, 1, shell_interface, ctypes.byref(link)),
            "CoCreateInstance",
        )
        for slot, operation, value in (
            (20, "SetPath", str(target)),
            (9, "SetWorkingDirectory", str(target.parent)),
            (7, "SetDescription", description),
        ):
            _check_hresult(_com_method(link, slot, hresult, wide)(link, value), operation)
        if icon is not None:
            set_icon = _com_method(link, 17, hresult, wide, ctypes.c_int)  # SetIconLocation
            _check_hresult(set_icon(link, str(icon), 0), "SetIconLocation")
        query = _com_method(link, 0, hresult, pointer, ctypes.POINTER(pointer))  # QueryInterface
        _check_hresult(query(link, file_interface, ctypes.byref(persist)), "QueryInterface")
        save = _com_method(persist, 6, hresult, wide, ctypes.c_int)  # IPersistFile::Save
        _check_hresult(save(persist, str(prepared), True), "IPersistFile::Save")
    finally:
        for interface in (persist, link):
            if interface:
                _com_method(interface, 2, ctypes.c_ulong)(interface)  # Release
        if initialized >= 0:
            ole.CoUninitialize()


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

    icon = icon.resolve() if icon is not None and icon.is_file() else None
    # Keep the final pathname untouched until Windows has written a complete shortcut.
    with TemporaryDirectory(prefix=".wsm-shortcut-", dir=directory) as folder:
        prepared = Path(folder) / SHORTCUT_NAME
        _save_shell_link(prepared, target, link.stem, icon)
        try:
            prepared.rename(link)
        except FileExistsError:
            if link.is_file() or link.is_symlink():
                return link, False
            raise
    return link, True


