"""Win32 cursor coordinates and frozen screen frames."""

from ctypes import POINTER, WINFUNCTYPE, WinDLL, WinError, byref, c_void_p, create_unicode_buffer, get_last_error, sizeof
from ctypes.wintypes import BOOL, DWORD, HWND, LPARAM, LPWSTR, LONG, POINT, RECT, UINT
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QImage, QScreen

_user32 = WinDLL("user32", use_last_error=True)
_dwmapi = WinDLL("dwmapi")
_get_physical_cursor = _user32.GetPhysicalCursorPos
_get_physical_cursor.argtypes = [POINTER(POINT)]
_get_physical_cursor.restype = BOOL

_enum_callback = WINFUNCTYPE(BOOL, HWND, LPARAM)
_user32.EnumWindows.argtypes = [_enum_callback, LPARAM]
_user32.EnumWindows.restype = BOOL
_user32.GetWindowTextLengthW.argtypes = [HWND]
_user32.GetWindowTextLengthW.restype = LONG
_user32.GetWindowTextW.argtypes = [HWND, LPWSTR, LONG]
_user32.GetWindowTextW.restype = LONG
_user32.GetWindowThreadProcessId.argtypes = [HWND, POINTER(DWORD)]
_user32.GetWindowThreadProcessId.restype = DWORD
_user32.IsWindowVisible.argtypes = [HWND]
_user32.IsWindowVisible.restype = BOOL
_user32.IsIconic.argtypes = [HWND]
_user32.IsIconic.restype = BOOL
_user32.GetWindow.argtypes = [HWND, UINT]
_user32.GetWindow.restype = HWND
_user32.GetWindowRect.argtypes = [HWND, POINTER(RECT)]
_user32.GetWindowRect.restype = BOOL
_user32.GetWindowDisplayAffinity.argtypes = [HWND, POINTER(DWORD)]
_user32.GetWindowDisplayAffinity.restype = BOOL
_dwmapi.DwmGetWindowAttribute.argtypes = [HWND, DWORD, c_void_p, DWORD]
_dwmapi.DwmGetWindowAttribute.restype = LONG

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
GW_HWNDPREV = 3


@dataclass(frozen=True)
class ScreenFrame:
    bounds: QRect
    image: QImage


@dataclass(frozen=True)
class WindowTarget:
    handle: int
    process_id: int
    title: str


def _process_id(handle: int) -> int:
    process_id = DWORD()
    _user32.GetWindowThreadProcessId(handle, byref(process_id))
    return process_id.value


def _visible_bounds(handle: int) -> QRect:
    if not _user32.IsWindowVisible(handle) or _user32.IsIconic(handle):
        return QRect()
    cloaked = DWORD()
    if _dwmapi.DwmGetWindowAttribute(handle, DWMWA_CLOAKED, byref(cloaked), sizeof(cloaked)) == 0 and cloaked.value:
        return QRect()
    frame = RECT()
    if _dwmapi.DwmGetWindowAttribute(handle, DWMWA_EXTENDED_FRAME_BOUNDS, byref(frame), sizeof(frame)) != 0:
        if not _user32.GetWindowRect(handle, byref(frame)):
            return QRect()
    return QRect(frame.left, frame.top, frame.right - frame.left, frame.bottom - frame.top)


def window_targets(excluded_process: int) -> tuple[WindowTarget, ...]:
    targets = []

    @_enum_callback
    def collect(handle, _):
        length = _user32.GetWindowTextLengthW(handle)
        if not length:
            return True
        process_id = _process_id(handle)
        if process_id and process_id != excluded_process and not _visible_bounds(handle).isEmpty():
            title = create_unicode_buffer(length + 1)
            if _user32.GetWindowTextW(handle, title, len(title)) and title.value.strip():
                targets.append(WindowTarget(handle, process_id, title.value.strip()))
        return True

    if not _user32.EnumWindows(collect, 0):
        raise WinError(get_last_error())
    return tuple(targets)


def window_capture_bounds(target: WindowTarget) -> QRect:
    if _process_id(target.handle) != target.process_id:
        raise RuntimeError("所选窗口已关闭。")
    bounds = _visible_bounds(target.handle)
    if bounds.isEmpty():
        raise RuntimeError("所选窗口已最小化或不可见。")
    affinity = DWORD()
    if _user32.GetWindowDisplayAffinity(target.handle, byref(affinity)) and affinity.value:
        raise RuntimeError("所选窗口受系统保护，无法截图。")

    seen = {target.handle}
    above = _user32.GetWindow(target.handle, GW_HWNDPREV)
    while above and above not in seen:
        seen.add(above)
        if bounds.intersects(_visible_bounds(above)):
            raise RuntimeError("所选窗口被遮挡，请将它移到前台后重试。")
        above = _user32.GetWindow(above, GW_HWNDPREV)
    return bounds


def physical_cursor_position() -> QPoint:
    point = POINT()
    if not _get_physical_cursor(byref(point)):
        raise WinError(get_last_error())
    return QPoint(point.x, point.y)


def freeze_screen(screen: QScreen) -> ScreenFrame:
    image = screen.grabWindow(0).toImage()
    if image.isNull():
        raise RuntimeError("无法读取显示器画面。")
    image.setDevicePixelRatio(1)
    # On Windows Qt preserves the monitor origin in physical desktop pixels.
    # Its reported logical size can be rounded at fractional scale factors.
    return ScreenFrame(QRect(screen.geometry().topLeft(), image.size()), image)
