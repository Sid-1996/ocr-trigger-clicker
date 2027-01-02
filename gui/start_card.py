"""首啟三選一：空白任務時的起點卡片。

新使用者第一次打開時沒有任何規則，與其讀一段說明文字，不如直接給三條
現成的路（匯入任務 / 錄製操作 / OCR 診斷）。每張卡只做一件事，按下就
走既有流程，不新增任何底層能力。
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from i18n import T

_CARD_STYLE = """
QPushButton#startCardButton {
    text-align: left;
    padding: 10px 14px;
    font-size: 13px;
    border: 1px solid rgba(128, 128, 128, 0.45);
    border-radius: 8px;
    background: transparent;
}
QPushButton#startCardButton:hover {
    border-color: #4fc3f7;
    background: rgba(79, 195, 247, 0.10);
}
"""


class StartCardWidget(QWidget):
    """三選一起點：匯入任務 / 錄製操作 / OCR 診斷。"""

    import_requested = pyqtSignal()
    record_requested = pyqtSignal()
    debug_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(10)

        title = QLabel(T("start_card.title"))
        title.setStyleSheet("font-size: 17px; font-weight: bold;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel(T("start_card.subtitle"))
        subtitle.setStyleSheet("font-size: 12px; color: #888;")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle)
        layout.addSpacing(6)

        self._buttons: dict[str, QPushButton] = {}
        for key, title_key, desc_key, signal in (
            ("import", "start_card.import_title", "start_card.import_desc", self.import_requested),
            ("record", "start_card.record_title", "start_card.record_desc", self.record_requested),
            ("debug", "start_card.debug_title", "start_card.debug_desc", self.debug_requested),
        ):
            btn = QPushButton(f"{T(title_key)}\n{T(desc_key)}")
            btn.setObjectName("startCardButton")
            btn.setStyleSheet(_CARD_STYLE)
            btn.setMinimumHeight(64)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(signal.emit)
            layout.addWidget(btn)
            self._buttons[key] = btn
        layout.addStretch()


if __name__ == "__main__":
    import os
    import sys

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from PyQt6.QtWidgets import QApplication

    app = QApplication([])
    w = StartCardWidget()
    fired: list[str] = []
    w.import_requested.connect(lambda: fired.append("import"))
    w.record_requested.connect(lambda: fired.append("record"))
    w.debug_requested.connect(lambda: fired.append("debug"))
    assert set(w._buttons) == {"import", "record", "debug"}
    for key, expected in (("import", "import"), ("record", "record"), ("debug", "debug")):
        w._buttons[key].click()
        assert fired[-1] == expected, fired
    print("  [OK] 三張卡各自發出對應訊號")
    print("\n=== All StartCardWidget checks passed ===")
    raise SystemExit(0)
