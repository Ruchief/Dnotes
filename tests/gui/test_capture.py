"""Region capture geometry, lifecycle, and the Windows capture backend."""

from ctypes import WinDLL
from ctypes.wintypes import BOOL, DWORD, HWND

import pytest
from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QInputDialog, QToolBar, QToolButton, QWidget

from dnotes.platform.windows_capture import (
    ScreenFrame, WindowTarget, freeze_screen, physical_cursor_position, window_capture_bounds, window_targets,
)
from dnotes.services import capture
from dnotes.ui.main_window import MainWindow


def solid_frame(bounds, color):
    image = QImage(bounds.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    return ScreenFrame(bounds, image)


def test_capture_stitches_native_pixels_across_negative_and_mixed_dpi_screens():
    class ScaledScreen:
        def geometry(self):
            return QRect(-1200, -150, 800, 600)

        def grabWindow(self, window_id):
            assert window_id == 0
            pixmap = QPixmap(1200, 900)
            pixmap.fill(QColor("#e02030"))
            pixmap.setDevicePixelRatio(1.5)
            return pixmap

    left = freeze_screen(ScaledScreen())
    assert left.bounds == QRect(-1200, -150, 1200, 900)
    left.image.setPixelColor(1199, 150, QColor("#12b456"))
    right = solid_frame(QRect(0, 0, 1920, 1080), "#2040e0")
    right.image.setPixelColor(0, 0, QColor("#123456"))

    result = capture.crop_region([left, right], QRect(-3, -1, 6, 3))

    assert result.bounds == QRect(-3, -1, 6, 3)
    assert result.image.size() == result.bounds.size()
    assert result.image.devicePixelRatio() == 1
    assert result.image.pixelColor(0, 1) == QColor("#e02030")
    assert result.image.pixelColor(2, 1) == QColor("#12b456")
    assert result.image.pixelColor(3, 1) == QColor("#123456")
    assert result.image.pixelColor(4, 1) == QColor("#2040e0")
    assert result.image.pixelColor(3, 0).alpha() == 0


def test_capture_rejects_empty_or_unreasonably_large_output():
    screen = solid_frame(QRect(0, 0, 8, 8), "red")
    with pytest.raises(ValueError, match="未覆盖"):
        capture.crop_region([screen], QRect(10, 10, 5, 5))

    distant_screen = solid_frame(QRect(10_000, 10_000, 8, 8), "red")
    with pytest.raises(ValueError, match="过大"):
        capture.crop_region([screen, distant_screen], QRect(0, 0, 10_008, 10_008))


@pytest.fixture
def capture_window(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
    window.setWindowOpacity(0.8)
    window.show()
    window.canvas.setFocus()
    # Keep the user's real clipboard untouched.
    copies = []

    class Clipboard:
        def setImage(self, image):
            copies.append(image)

    monkeypatch.setattr(QApplication, "clipboard", staticmethod(Clipboard))
    return window, window._capture, copies


def start_capture(window):
    action = next(
        action for toolbar in window.findChildren(QToolBar)
        for action in toolbar.actions() if action.text() == "区域截图"
    )
    action.trigger()


def test_capture_success_inserts_and_copies_pixels_after_restoring(qtbot, monkeypatch, capture_window):
    window, service, copies = capture_window
    screen = QGuiApplication.primaryScreen().geometry()
    origin = screen.topLeft()
    anchor = [origin + QPoint(30, 30)]
    monkeypatch.setattr(capture, "physical_cursor_position", lambda: anchor[0])
    monkeypatch.setattr(capture, "freeze_screen", lambda s: solid_frame(s.geometry(), "#556677"))

    start_capture(window)
    assert not window.isVisible()
    qtbot.waitUntil(lambda: bool(service._overlays))
    overlay = service._overlays[0]
    qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(30, 30))
    anchor[0] = origin + QPoint(49, 59)
    qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(49, 59))

    assert window.isVisible()
    assert window.focusWidget() is window.canvas
    assert window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert window.windowOpacity() == pytest.approx(0.8, abs=0.01)
    assert len(copies) == 1
    assert copies[0].size().width() == 20
    assert copies[0].size().height() == 30
    block = next(iter(window.canvas.controller.document.blocks.values()))
    assert QImage.fromData(block.image).pixelColor(0, 0) == QColor("#556677")


def test_capture_cancel_and_failure_restore_without_creating_an_image(
    qtbot, monkeypatch, capture_window,
):
    window, service, copies = capture_window
    monkeypatch.setattr(capture, "physical_cursor_position", lambda: QPoint(30, 30))
    monkeypatch.setattr("dnotes.ui.main_window.QMessageBox.warning", lambda *_: None)
    monkeypatch.setattr(capture, "freeze_screen", lambda s: solid_frame(s.geometry(), "red"))
    start_capture(window)
    qtbot.waitUntil(lambda: bool(service._overlays))
    qtbot.keyClick(service._overlays[0], Qt.Key.Key_Escape)
    assert window.isVisible()
    assert window.focusWidget() is window.canvas
    assert not window.canvas.controller.document.blocks
    assert not copies
    assert not service._overlays

    def fail(_screen):
        raise RuntimeError("模拟显示器读取失败")

    monkeypatch.setattr(capture, "freeze_screen", fail)
    with qtbot.waitSignal(service.failed, timeout=2000) as signal:
        start_capture(window)
    assert signal.args == ["模拟显示器读取失败"]
    assert window.isVisible()
    assert not window.canvas.controller.document.blocks
    assert not copies


def test_native_backend_reads_known_pixels_on_available_windows_screen(qtbot):
    try:
        physical_cursor_position()
    except PermissionError:
        pytest.skip("Windows session cannot access the interactive input desktop")
    color = QColor("#189653")
    marker = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    marker.setStyleSheet("background-color: #189653")
    qtbot.addWidget(marker)
    screen = QGuiApplication.primaryScreen()
    marker.setGeometry(QRect(screen.geometry().topLeft() + QPoint(80, 80), QSize(90, 80)))
    marker.show()

    def captured_marker():
        frame = freeze_screen(screen)
        local = marker.geometry().center() - screen.geometry().topLeft()
        point = QPoint(round(local.x() * screen.devicePixelRatio()),
                       round(local.y() * screen.devicePixelRatio()))
        return frame.image.pixelColor(point) == color

    qtbot.waitUntil(captured_marker, timeout=3000)


def test_full_screen_choices_capture_current_or_all_native_surfaces(qtbot, monkeypatch, capture_window):
    class Screen(QObject):
        geometryChanged = Signal(QRect)

        def __init__(self, bounds, color):
            super().__init__()
            self.frame = solid_frame(bounds, color)

    left = Screen(QRect(-120, -20, 120, 90), "red")
    right = Screen(QRect(0, 0, 160, 120), "blue")
    monkeypatch.setattr(QGuiApplication, "screens", staticmethod(lambda: [left, right]))
    monkeypatch.setattr(capture, "freeze_screen", lambda screen: screen.frame)
    monkeypatch.setattr(capture, "physical_cursor_position", lambda: QPoint(-10, 10))
    window, service, copies = capture_window
    monkeypatch.setattr(window, "screen", lambda: left)
    full = next(button for button in window.findChildren(QToolButton) if button.text() == "全屏截图")

    with qtbot.waitSignal(service.captured):
        full.click()
    assert copies[0].size() == QSize(120, 90)
    assert copies[0].pixelColor(119, 0) == QColor("red")
    assert window.isVisible()

    with qtbot.waitSignal(service.captured):
        full.menu().actions()[1].trigger()
    assert copies[1].size() == QSize(280, 140)
    assert copies[1].pixelColor(119, 20) == QColor("red")
    assert copies[1].pixelColor(120, 20) == QColor("blue")
    assert copies[1].pixelColor(120, 10).alpha() == 0
    assert window.isVisible()


def test_window_chooser_capture_and_protected_failure(qtbot, monkeypatch, capture_window):
    window, service, copies = capture_window
    target = WindowTarget(42, 15, "目标窗口")
    screen = QGuiApplication.primaryScreen()
    frame = solid_frame(screen.geometry(), "#2299ee")
    requested = QRect(frame.bounds.topLeft() + QPoint(30, 40), QSize(50, 60))
    monkeypatch.setattr("dnotes.ui.main_window.window_targets", lambda _: (target,))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_: (target.title, True))
    monkeypatch.setattr(capture, "physical_cursor_position", lambda: QPoint(0, 0))
    monkeypatch.setattr(capture, "freeze_screen", lambda _: frame)
    monkeypatch.setattr(capture, "window_capture_bounds", lambda selected: requested if selected == target else QRect())
    monkeypatch.setattr("dnotes.ui.main_window.QMessageBox.warning", lambda *_: None)

    with qtbot.waitSignal(service.captured):
        window._choose_capture_target()
    assert copies[0].size() == requested.size()
    assert window.isVisible()

    def protected(_target):
        raise RuntimeError("所选窗口受系统保护，无法截图。")

    monkeypatch.setattr(capture, "window_capture_bounds", protected)
    with qtbot.waitSignal(service.failed) as failure:
        window._choose_capture_target()
    assert "受系统保护" in failure.args[0]
    assert len(copies) == 1 and window.isVisible()


def test_native_window_target_uses_dwm_bounds_and_respects_protection(qtbot):
    try:
        physical_cursor_position()
    except PermissionError:
        pytest.skip("Windows session cannot access the interactive input desktop")
    color = QColor("#9b3a75")
    target = QWidget(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
    target.setWindowTitle("Dnotes 窗口截图测试目标")
    target.setStyleSheet("background-color: #9b3a75")
    qtbot.addWidget(target)
    target.setGeometry(170, 130, 160, 120)
    target.show()
    target.raise_()
    target.activateWindow()
    selected = next(item for item in window_targets(0) if item.handle == int(target.winId()))
    assert selected.title == target.windowTitle()
    assert all(item.handle != selected.handle for item in window_targets(selected.process_id))

    def target_pixels_ready():
        try:
            bounds = window_capture_bounds(selected)
        except RuntimeError:
            return False
        result = capture.crop_region([freeze_screen(target.screen())], bounds)
        return result.image.pixelColor(result.image.rect().center()) == color

    qtbot.waitUntil(target_pixels_ready, timeout=3000)
    set_affinity = WinDLL("user32").SetWindowDisplayAffinity
    set_affinity.argtypes = [HWND, DWORD]
    set_affinity.restype = BOOL
    assert set_affinity(selected.handle, 0x11)
    try:
        with pytest.raises(RuntimeError, match="受系统保护"):
            window_capture_bounds(selected)
    finally:
        set_affinity(selected.handle, 0)

    cover = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
    qtbot.addWidget(cover)
    cover.setGeometry(QRect(target.geometry().center(), QSize(45, 30)))
    cover.show()
    cover.raise_()
    with pytest.raises(RuntimeError, match="被遮挡"):
        window_capture_bounds(selected)
    cover.close()

    target.showMinimized()
    with pytest.raises(RuntimeError, match="已最小化"):
        window_capture_bounds(selected)
