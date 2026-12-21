"""One always-reachable control for the native menu and both toolbars."""

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QLabel, QToolButton, QWidget


class TopBarToggle(QToolButton):
    def __init__(self, window, toolbars):
        super().__init__(window)
        self._bars = (window.menuBar(), *toolbars)
        self._sticky = False
        self._collapsed = False
        self._progress = 0.0
        self.setFixedSize(28, 28)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Leave the corner free for the button even when the menu overflows.
        spacer = QWidget()
        spacer.setFixedSize(34, 24)
        window.menuBar().setMinimumHeight(36)
        window.menuBar().setCornerWidget(spacer, Qt.Corner.TopRightCorner)

        self._clip = QLabel(window)
        self._clip.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._clip.hide()
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(160)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(self._frame)
        self._animation.finished.connect(self._finish)

    def set_state(self, collapsed: bool, sticky: bool, *, animate=False):
        self._collapsed = collapsed
        self._sticky = sticky
        label = "展开菜单栏和工具栏" if collapsed else "收起菜单栏和工具栏"
        self.setToolTip(label)
        self.setAccessibleName(label)
        if not animate or not self.isVisible():
            self._animation.stop()
            self._finish()
            return
        running = self._animation.state() == QAbstractAnimation.State.Running
        if not running:
            self._prepare_clip()
        self._animation.setDirection(QAbstractAnimation.Direction.Forward if collapsed
                                     else QAbstractAnimation.Direction.Backward)
        if not running:
            self._animation.start()

    def _prepare_clip(self):
        # Native bars switch to overflow mode when compressed. Clip a fresh rendering
        # at full size for the transition, leaving all actions on the live window.
        window = self.window()
        for bar in self._bars:
            bar.show()
        window.layout().activate()
        self._height = max(bar.geometry().bottom() + 1 for bar in self._bars)
        scale = window.devicePixelRatioF()
        snapshot = QPixmap(round(window.width() * scale), round(self._height * scale))
        snapshot.setDevicePixelRatio(scale)
        snapshot.fill(Qt.GlobalColor.white)
        painter = QPainter(snapshot)
        for bar in self._bars:
            painter.drawPixmap(bar.pos(), bar.grab())
        painter.end()
        self._clip.setPixmap(snapshot)
        for bar in self._bars:
            bar.hide()
        self._clip.show()
        self._clip.raise_()
        self.raise_()
        self._frame(self._progress)

    def _frame(self, progress):
        self._progress = progress
        height = round(self._height * (1 - progress))
        self._clip.setGeometry(0, 0, self.window().width(), height)
        self.window().workspace.layout().setContentsMargins(0, height, 0, 0)
        self.reposition()
        self.update()

    def _finish(self):
        self._progress = float(self._collapsed)
        self._clip.hide()
        self._clip.clear()
        self.window().workspace.layout().setContentsMargins(0, 0, 0, 0)
        for bar in self._bars:
            bar.setVisible(not self._collapsed)
        self.raise_()
        self.reposition()
        self.update()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
        else:
            super().keyPressEvent(event)

    def reposition(self):
        window = self.window()
        right = 9
        if self._sticky and window.canvas is not None:
            scrollbar = window.canvas.verticalScrollBar()
            if scrollbar.isVisible():
                right += round(scrollbar.width() * self._progress)
        top = round(4 + (2 if self._sticky else -2) * self._progress)
        self.move(window.width() - self.width() - right, top)
        if not self._clip.isHidden():
            self._clip.resize(window.width(), self._clip.height())

    def paintEvent(self, event):
        hover = self.underMouse() or self.hasFocus()
        floating = self._sticky and self._collapsed
        background = "#fffdf6" if floating else "#f1f3f3"
        if hover:
            background = "#e1f0ed"
        if self.isDown():
            background = "#cce6e2"
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        border = "#086564" if self.hasFocus() else "#e5dec6" if floating else background
        painter.setPen(QColor(border))
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 7, 7)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.rotate(self._progress * 180)
        painter.scale(0.75, 0.75)
        painter.setPen(QPen(QColor("#086564" if hover else "#343737"), 1.65,
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(QPointF(-8, -7), QPointF(8, -7))
        painter.drawPolyline(QPolygonF([QPointF(-6.5, 4), QPointF(0, -2.5), QPointF(6.5, 4)]))
        painter.end()
