"""User-editable command bindings and an opt-in Windows screenshot hotkey."""

from ctypes import WinDLL
from ctypes.wintypes import BOOL, HWND, MSG, UINT

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QKeySequenceEdit,
    QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from dnotes.domain.errors import DnotesError

CANVAS = {
    "canvas.undo": ("撤销", ("Ctrl+Z",)),
    "canvas.redo": ("重做", ("Ctrl+Y", "Ctrl+Shift+Z")),
    "canvas.delete": ("删除所选块", ("Delete",)),
    "canvas.copy": ("复制", ("Ctrl+C",)),
    "canvas.paste": ("粘贴", ("Ctrl+V",)),
    "canvas.pan": ("按住并拖动以平移", ("Space",)),
    "text.commit": ("提交文字编辑", ("Ctrl+Return", "Ctrl+Enter")),
}
GLOBAL = "capture.global"
GLOBAL_DEFAULT = ("Ctrl+Alt+Shift+R",)
PORTABLE = QKeySequence.SequenceFormat.PortableText


class _Hotkey(QAbstractNativeEventFilter):
    ID = 0x444E

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.sequence = ""
        self.installed = False
        user32 = WinDLL("user32")
        self.register = user32.RegisterHotKey
        self.register.argtypes = [HWND, UINT, UINT, UINT]
        self.register.restype = BOOL
        self.unregister = user32.UnregisterHotKey
        self.unregister.argtypes = [HWND, UINT]
        self.unregister.restype = BOOL

    @staticmethod
    def _native(sequence: str) -> tuple[int, int]:
        chord = QKeySequence.fromString(sequence, PORTABLE)[0]
        qt_modifiers = chord.keyboardModifiers()
        modifiers = sum(bit for flag, bit in (
            (Qt.KeyboardModifier.AltModifier, 1), (Qt.KeyboardModifier.ControlModifier, 2),
            (Qt.KeyboardModifier.ShiftModifier, 4), (Qt.KeyboardModifier.MetaModifier, 8),
        ) if qt_modifiers & flag)
        key = chord.key().value
        if Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F24.value:
            key = 0x70 + key - Qt.Key.Key_F1.value
        elif not (ord("A") <= key <= ord("Z") or ord("0") <= key <= ord("9")):
            raise ValueError("全局截图请使用带修饰键的字母、数字或功能键。")
        if not modifiers:
            raise ValueError("全局截图必须包含 Ctrl、Alt、Shift 或 Win 修饰键。")
        return modifiers | 0x4000, key  # MOD_NOREPEAT

    def set_sequence(self, sequence: str) -> None:
        if sequence == self.sequence:
            return
        previous = self.sequence
        arguments = self._native(sequence) if sequence else None
        if previous:
            self.unregister(None, self.ID)
        if arguments and not self.register(None, self.ID, *arguments):
            if previous:
                self.register(None, self.ID, *self._native(previous))
            raise ValueError("Windows 无法注册全局截图快捷键，可能已被系统或其它程序使用。")
        self.sequence = sequence
        if sequence and not self.installed:
            QApplication.instance().installNativeEventFilter(self)
            self.installed = True
        elif not sequence and self.installed:
            QApplication.instance().removeNativeEventFilter(self)
            self.installed = False

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_dispatcher_MSG" and self.sequence:
            event = MSG.from_address(int(message))
            if event.message == 0x0312 and event.wParam == self.ID:  # WM_HOTKEY
                self.callback()
                return True, 0
        return False, 0


class ShortcutProfile(QObject):
    changed = Signal()
    global_capture = Signal()

    def __init__(self, repository=None, parent=None):
        super().__init__(parent)
        self.repository = repository
        self.commands = {**CANVAS, GLOBAL: ("全局区域截图", GLOBAL_DEFAULT)}
        saved = repository.settings("ui/shortcuts") if repository else None
        saved = saved if isinstance(saved, dict) else {}
        overrides = saved.get("bindings")
        self.overrides = ({key: value for key, value in overrides.items() if isinstance(value, str)}
                          if isinstance(overrides, dict) else {})
        self.global_enabled = saved.get("global_enabled") is True
        self._hotkey = _Hotkey(self.global_capture.emit)
        self.registration_error = ""

    def register(self, key: str, label: str, defaults: tuple[str, ...] = ()) -> None:
        self.commands.setdefault(key, (label, defaults))

    def sequences(self, key: str, overrides=None) -> tuple[str, ...]:
        values = self.overrides if overrides is None else overrides
        if key in values:
            return (values[key],) if values[key] else ()
        return self.commands.get(key, ("", ()))[1]

    def matches(self, key: str, event) -> bool:
        return any(QKeySequence.fromString(value, PORTABLE)[0] == event.keyCombination()
                   for value in self.sequences(key))

    def activate(self) -> None:
        if self.global_enabled:
            try:
                choices = self.sequences(GLOBAL)
                self._hotkey.set_sequence(choices[0] if choices else "")
            except ValueError as error:
                self.registration_error = str(error)
                self.global_enabled = False

    def update_bindings(self, values: dict[str, str], enabled: bool) -> None:
        overrides = {key: value for key, value in self.overrides.items() if key not in self.commands}
        for key, value in values.items():
            defaults = self.commands[key][1]
            if value != (defaults[0] if defaults else ""):
                overrides[key] = value
        used = {}
        for key, (label, _) in self.commands.items():
            if key == GLOBAL and not enabled:
                continue
            for value in self.sequences(key, overrides):
                sequence = QKeySequence.fromString(value, PORTABLE)
                if sequence.count() != 1 or sequence[0].key() == Qt.Key.Key_Escape:
                    raise ValueError(f"「{label}」需要一个有效的组合键，Esc 保留用于取消。")
                if value in used:
                    raise ValueError(f"「{label}」和「{used[value]}」使用了相同快捷键。")
                used[value] = label
        choices = self.sequences(GLOBAL, overrides)
        if enabled and not choices:
            raise ValueError("开启全局区域截图前，请先设置快捷键。")
        previous = self._hotkey.sequence
        self._hotkey.set_sequence(choices[0] if enabled else "")
        try:
            if self.repository:
                self.repository.save_settings("ui/shortcuts", {"bindings": overrides, "global_enabled": enabled})
        except DnotesError:
            self._hotkey.set_sequence(previous)
            raise
        self.overrides = overrides
        self.global_enabled = enabled
        self.changed.emit()

    def close(self) -> None:
        self._hotkey.set_sequence("")


def matches(widget, key: str, event) -> bool:
    profile = getattr(widget.window(), "shortcuts", None)
    if profile is not None:
        return profile.matches(key, event)
    return any(QKeySequence(value)[0] == event.keyCombination() for value in CANVAS[key][1])


class ShortcutDialog(QDialog):
    def __init__(self, profile: ShortcutProfile, parent=None):
        super().__init__(parent)
        self.profile = profile
        self.setWindowTitle("快捷键")
        self.resize(530, 600)
        self.fields = {}
        form = QFormLayout()
        self.global_enabled = QCheckBox("在其它程序前台时也可触发区域截图")
        self.global_enabled.setChecked(profile.global_enabled)
        form.addRow(self.global_enabled)
        for key, (label, _) in profile.commands.items():
            sequences = profile.sequences(key)
            editor = QKeySequenceEdit(QKeySequence.fromString(sequences[0], PORTABLE) if sequences else QKeySequence())
            editor.setMaximumSequenceLength(1)
            editor.setClearButtonEnabled(True)
            self.fields[key] = editor
            form.addRow(label, editor)
        content = QWidget()
        content.setLayout(form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        reset = QPushButton("恢复默认")
        buttons.addButton(reset, QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(self._reset)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.error = QLabel()
        self.error.setWordWrap(True)
        description = QLabel("清空编辑框可解除绑定。Esc 用于取消，系统和输入法快捷键由 Windows 管理。")
        description.setWordWrap(True)
        layout = QVBoxLayout(self)
        for control in (description, scroll, self.error, buttons):
            layout.addWidget(control)

    def _reset(self) -> None:
        self.global_enabled.setChecked(False)
        for key, editor in self.fields.items():
            defaults = self.profile.commands[key][1]
            editor.setKeySequence(QKeySequence.fromString(defaults[0], PORTABLE) if defaults else QKeySequence())
        self.error.clear()

    def accept(self) -> None:
        values = {key: editor.keySequence().toString(PORTABLE) for key, editor in self.fields.items()}
        try:
            self.profile.update_bindings(values, self.global_enabled.isChecked())
        except (ValueError, DnotesError) as error:
            self.error.setText(str(error))
            return
        super().accept()
