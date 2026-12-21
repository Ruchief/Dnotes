"""Smoke test the application entry point with a real Qt event loop."""

import ctypes
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QIcon, QImage
from PySide6.QtWidgets import QApplication

from dnotes import main


def test_main_opens_and_closes_window(monkeypatch, qapp, tmp_path):
    visible_titles = []
    window_icons = []
    native_icons = []
    send = ctypes.WinDLL("user32").SendMessageW
    send.restype = ctypes.c_void_p
    loop = QEventLoop()

    def close_window():
        for window in qapp.topLevelWidgets():
            if window.isVisible():
                visible_titles.append(window.windowTitle())
                window_icons.append(window.windowIcon())
                for kind in (0, 1):
                    handle = send(ctypes.c_void_p(window.winId()), 0x007F, kind, 0)  # WM_GETICON
                    native_icons.append(QImage.fromHICON(handle) if handle else None)
                window.close()
        loop.quit()

    def run_event_loop():
        QTimer.singleShot(0, close_window)
        return loop.exec()

    monkeypatch.setattr(QApplication, "exec", staticmethod(run_event_loop))
    monkeypatch.setattr(main, "QApplication", lambda argv: qapp)
    monkeypatch.setattr(main.sys, "argv", ["dnotes", "--data-dir", str(tmp_path)])
    quit_on_close = qapp.quitOnLastWindowClosed()
    qapp.setQuitOnLastWindowClosed(False)
    try:
        assert main.main() == 0
    finally:
        qapp.setQuitOnLastWindowClosed(quit_on_close)
    assert visible_titles == ["Dnotes"]
    expected = QIcon(str(Path(__file__).resolve().parents[2] / "docs" / "branding" / "Dnotes.ico"))
    icon, = window_icons
    assert {16, 32, 48, 256}.issubset(size.width() for size in icon.availableSizes())
    for size in expected.availableSizes():
        assert icon.pixmap(size).toImage() == expected.pixmap(size).toImage()
    app_id = ctypes.c_wchar_p()
    ctypes.OleDLL("shell32").GetCurrentProcessExplicitAppUserModelID(ctypes.byref(app_id))
    try:
        assert app_id.value == "Dnotes.Desktop"
    finally:
        ctypes.windll.ole32.CoTaskMemFree(app_id)
    for image in native_icons:
        assert image and not image.isNull()
        reference = expected.pixmap(image.size()).toImage().convertToFormat(image.format())
        # Win32 premultiplies translucent icon edges with integer rounding.
        assert max(abs(a - b) for a, b in zip(image.constBits(), reference.constBits(), strict=True)) <= 1
