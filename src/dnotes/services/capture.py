"""Select a region on frozen Windows screens and return its original pixels."""

from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QRegion, QScreen
from PySide6.QtWidgets import QApplication, QWidget

from dnotes.platform.windows_capture import (
    ScreenFrame, WindowTarget, freeze_screen, physical_cursor_position, window_capture_bounds,
)


@dataclass(frozen=True)
class CaptureResult:
    bounds: QRect
    image: QImage


def crop_region(frames: Iterable[ScreenFrame], selection: QRect) -> CaptureResult:
    parts = [(frame, selection.intersected(frame.bounds)) for frame in frames]
    parts = [(frame, area) for frame, area in parts if not area.isEmpty()]
    bounds = QRect()
    for _, area in parts:
        bounds = bounds.united(area)
    if bounds.isEmpty():
        raise ValueError("选区未覆盖任何显示器。")
    if bounds.width() * bounds.height() > 64 * 1024 * 1024:
        raise ValueError("选区过大，请缩小范围后重试。")
    image = QImage(bounds.size(), QImage.Format.Format_ARGB32)
    if image.isNull():
        raise ValueError("无法分配截图所需内存。")
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        for frame, area in parts:
            source = area.translated(-frame.bounds.topLeft())
            target = area.translated(-bounds.topLeft())
            painter.drawImage(target, frame.image, source)
    finally:
        painter.end()
    return CaptureResult(bounds, image)


class RegionOverlay(QWidget):
    pressed = Signal()
    moved = Signal()
    released = Signal()
    canceled = Signal()

    def __init__(self, screen: QScreen, frame: ScreenFrame) -> None:
        super().__init__(
            None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.frame = frame
        self.selection = QRect()
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.create()
        self.windowHandle().setScreen(screen)
        self.setGeometry(screen.geometry())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            painter.drawImage(self.rect(), self.frame.image)
            selected = self.selection.intersected(self.frame.bounds)
            dimmed = QRegion(self.rect())
            if not selected.isEmpty():
                local = selected.translated(-self.frame.bounds.topLeft())
                x_scale = self.width() / self.frame.bounds.width()
                y_scale = self.height() / self.frame.bounds.height()
                outline = QRectF(
                    local.x() * x_scale, local.y() * y_scale,
                    local.width() * x_scale, local.height() * y_scale,
                ).toAlignedRect()
                dimmed = dimmed.subtracted(QRegion(outline))
                painter.setPen(QColor("#60a5fa"))
                painter.drawRect(outline.adjusted(0, 0, -1, -1))
            painter.setClipRegion(dimmed)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 110))
        finally:
            painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed.emit()
        elif event.button() == Qt.MouseButton.RightButton:
            self.canceled.emit()

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.moved.emit()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.released.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.canceled.emit()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self.canceled.emit()
        event.accept()


class CaptureService(QObject):
    captured = Signal(object)
    failed = Signal(str)

    def __init__(self, window: QWidget, other_windows=None) -> None:
        super().__init__(window)
        self._window = window
        self._other_windows = other_windows
        self._hidden_windows: list[QWidget] = []
        self._active = False
        self._focused: QWidget | None = None
        self._start: QPoint | None = None
        self._overlays: list[RegionOverlay] = []
        self._screens: list[QScreen] = []
        self._mode = "region"
        self._target: WindowTarget | QScreen | None = None
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.timeout.connect(self._freeze_desktop)

    def capture_region(self) -> None:
        self._begin_capture("region")

    def capture_screen(self, screen: QScreen | None, *, all_screens: bool = False) -> None:
        self._begin_capture("desktop" if all_screens else "screen", screen)

    def capture_window(self, target: WindowTarget) -> None:
        self._begin_capture("window", target)

    def _begin_capture(self, mode: str, target: WindowTarget | QScreen | None = None) -> None:
        if self._active or not self._window.isVisible():
            return
        self._active = True
        self._mode = mode
        self._target = target
        self._focused = self._window.focusWidget()
        if self._other_windows is not None:
            self._hidden_windows = [
                window for window in self._other_windows() if window is not self._window and window.isVisible()
            ]
        app = QApplication.instance()
        app.screenAdded.connect(self._display_changed)
        app.screenRemoved.connect(self._display_changed)
        self._screens = QGuiApplication.screens()
        for screen in self._screens:
            screen.geometryChanged.connect(self._display_changed)
        self._window.hide()
        for window in self._hidden_windows:
            window.hide()
        self._delay.start(150)

    def _freeze_desktop(self) -> None:
        try:
            if not self._screens:
                raise RuntimeError("没有可用的显示器。")
            cursor = physical_cursor_position()
            if self._mode != "region":
                self._capture_direct(cursor)
                return
            frames = [(screen, freeze_screen(screen)) for screen in self._screens]
            for screen, frame in frames:
                overlay = RegionOverlay(screen, frame)
                self._overlays.append(overlay)
                overlay.pressed.connect(self._begin_selection)
                overlay.moved.connect(self._update_selection)
                overlay.released.connect(self._commit_selection)
                overlay.canceled.connect(self._restore)
                overlay.showFullScreen()
            active = next(
                (overlay for overlay in self._overlays if overlay.frame.bounds.contains(cursor)),
                self._overlays[0],
            )
            active.activateWindow()
            active.setFocus()
        except (OSError, RuntimeError) as error:
            self._fail(str(error))

    def _capture_direct(self, cursor: QPoint) -> None:
        try:
            if self._mode == "screen":
                if self._target in self._screens:
                    frame = freeze_screen(self._target)
                else:
                    frames = [freeze_screen(screen) for screen in self._screens]
                    frame = next((item for item in frames if item.bounds.contains(cursor)), frames[0])
                result = CaptureResult(frame.bounds, frame.image)
            elif self._mode == "window":
                bounds = window_capture_bounds(self._target)
                frames = [freeze_screen(screen) for screen in self._screens]
                if window_capture_bounds(self._target) != bounds:
                    raise RuntimeError("截图期间窗口位置发生改变，请重试。")
                result = crop_region(frames, bounds)
            else:
                frames = [freeze_screen(screen) for screen in self._screens]
                bounds = QRect()
                for frame in frames:
                    bounds = bounds.united(frame.bounds)
                result = crop_region(frames, bounds)
        except (OSError, RuntimeError, ValueError) as error:
            self._fail(str(error))
            return
        self._restore()
        self.captured.emit(result)

    def _begin_selection(self) -> None:
        try:
            self._start = physical_cursor_position()
        except OSError as error:
            self._fail(str(error))

    def _update_selection(self) -> None:
        if self._start is None:
            return
        try:
            selection = QRect(self._start, physical_cursor_position()).normalized()
        except OSError as error:
            self._fail(str(error))
            return
        for overlay in self._overlays:
            overlay.selection = selection
            overlay.update()

    def _commit_selection(self) -> None:
        if not self._active or self._start is None:
            return
        try:
            end = physical_cursor_position()
            if end == self._start:
                self._restore()
                return
            result = crop_region(
                (overlay.frame for overlay in self._overlays), QRect(self._start, end).normalized(),
            )
        except (OSError, ValueError) as error:
            self._fail(str(error))
            return
        self._restore()
        self.captured.emit(result)

    def _display_changed(self, *_args) -> None:
        self._fail("显示器配置已变化，请重新截图。")

    def _fail(self, message: str) -> None:
        self._restore()
        self.failed.emit(message)

    def _restore(self) -> None:
        if not self._active:
            return
        self._active = False
        self._delay.stop()
        app = QApplication.instance()
        app.screenAdded.disconnect(self._display_changed)
        app.screenRemoved.disconnect(self._display_changed)
        for screen in self._screens:
            try:
                screen.geometryChanged.disconnect(self._display_changed)
            except RuntimeError:
                # Windows can invalidate the removed QScreen before cleanup.
                pass
        self._screens.clear()
        for overlay in self._overlays:
            overlay.hide()
            overlay.deleteLater()
        self._overlays.clear()
        self._start = None
        self._target = None
        for window in self._hidden_windows:
            window.show()
        self._hidden_windows.clear()
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()
        if self._focused is not None:
            self._focused.setFocus(Qt.FocusReason.OtherFocusReason)
            self._focused = None
