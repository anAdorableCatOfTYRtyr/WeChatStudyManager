import ctypes
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QLockFile, QTimer


WINDOW_TITLE = "微信学习资料智能归档管理器"
QT_TRAY_NOTIFY = 0x8065  # Qt 6.12 Windows tray callback, WM_APP + 101.
WM_LBUTTONDBLCLK = 0x0203
WM_SYSCOMMAND = 0x0112
SC_RESTORE = 0xF120


def activation_listener(request, activate, parent):
    timer = QTimer(parent)
    timer.setInterval(200)

    def show_requested_window():
        try:
            request.unlink()
        except OSError:
            return
        activate()

    timer.timeout.connect(show_requested_window)
    timer.start()
    return timer


def acquire_or_activate(lock, request):
    if lock.tryLock(0):
        return True
    if lock.error() != QLockFile.LockError.LockFailedError:
        raise OSError("无法锁定本机应用数据目录，请检查写入权限。")
    owner = lock.getLockInfo()
    if os.name == "nt" and owner and owner[0] > 0:
        ctypes.windll.user32.AllowSetForegroundWindow(owner[0])
    try:
        request.touch(exist_ok=False)
    except FileExistsError:
        # Several shortcut clicks can be handled by the same activation.
        pass

    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if not request.exists():
            return False
        if lock.tryLock(0):
            request.unlink(missing_ok=True)
            return True
        time.sleep(0.05)
    owner = lock.getLockInfo()
    if owner and restore_legacy_window(owner[0]):
        request.unlink(missing_ok=True)
        return False
    if not request.exists():
        return False
    raise OSError("程序暂未响应，请稍后再次点击桌面快捷方式。")


def restore_legacy_window(pid):
    """Restore a running older Windows version identified by the profile lock."""
    if os.name != "nt" or pid <= 0:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    signatures = (
        ("EnumWindows", [callback, wintypes.LPARAM], wintypes.BOOL),
        ("GetWindowThreadProcessId", [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
        ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("SendMessageTimeoutW", [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        ], ctypes.c_ssize_t),
        ("SetForegroundWindow", [wintypes.HWND], wintypes.BOOL),
        ("GetLastActivePopup", [wintypes.HWND], wintypes.HWND),
        ("IsWindowVisible", [wintypes.HWND], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL),
    )
    for name, arguments, result in signatures:
        function = getattr(user32, name)
        function.argtypes = arguments
        function.restype = result
    main_window = tray_window = None

    @callback
    def find(window, _):
        nonlocal main_window, tray_window
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value == pid:
            title = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(window, title, len(title))
            if title.value == WINDOW_TITLE:
                main_window = window
            elif title.value == "QTrayIconMessageWindow":
                window_class = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(window, window_class, len(window_class))
                if window_class.value.endswith("TrayIconMessageWindowClass"):
                    tray_window = window
        return main_window is None or tray_window is None

    user32.EnumWindows(find, 0)
    if main_window is None:
        return False
    result = ctypes.c_size_t()
    if tray_window is not None:
        # Let the existing application's tray handler update Qt's visibility.
        if not user32.SendMessageTimeoutW(tray_window, QT_TRAY_NOTIFY, 0, WM_LBUTTONDBLCLK,
                                         3, 750, ctypes.byref(result)):
            return False
    elif user32.IsIconic(main_window):
        if not user32.SendMessageTimeoutW(main_window, WM_SYSCOMMAND, SC_RESTORE, 0,
                                         3, 750, ctypes.byref(result)):
            return False
    if not user32.IsWindowVisible(main_window):
        return False
    popup = user32.GetLastActivePopup(main_window)
    focus = popup if popup and user32.IsWindowVisible(popup) else main_window
    user32.SetForegroundWindow(focus)
    return True
