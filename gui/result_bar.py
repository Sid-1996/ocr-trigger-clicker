"""統一結果列：把「啟動結束 / 規則測試 / 錄製轉換」的結果收在同一條列上。

以前三種結果各走各的：狀態列閃一下、彈窗關掉就沒了。這裡提供一條可留在
畫面上的結果列（標題＋一句摘要＋下一步按鈕），讓使用者跑完之後知道
「剛剛發生了什麼、接下來按哪個」。
"""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from i18n import T

_KIND_COLORS = {
    "ok": "#2e9d57",
    "warn": "#c98a12",
    "fail": "#d24b43",
    "info": "#4fc3f7",
}


class ResultBar(QFrame):
    """單列結果提示；預設隱藏，show_result() 之後才出現。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("resultBar")
        self._actions: list[tuple[str, object]] = []
        self._action_buttons: list[QPushButton] = []

        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 4)
        outer.setSpacing(8)

        self._accent = QFrame()
        self._accent.setFixedWidth(3)
        self._accent.setStyleSheet("background: #888; border-radius: 1px;")
        outer.addWidget(self._accent)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(0)
        self._title = QLabel("")
        self._title.setStyleSheet("font-size: 12px; font-weight: bold;")
        self._detail = QLabel("")
        self._detail.setStyleSheet("font-size: 11px; color: #888;")
        self._detail.setWordWrap(True)
        text_col.addWidget(self._title)
        text_col.addWidget(self._detail)
        outer.addLayout(text_col, 1)

        self._btn_row = QHBoxLayout()
        self._btn_row.setContentsMargins(0, 0, 0, 0)
        self._btn_row.setSpacing(4)
        outer.addLayout(self._btn_row)

        self._close_btn = QPushButton("✕")
        self._close_btn.setFixedWidth(24)
        self._close_btn.setStyleSheet("QPushButton { border: none; padding: 2px; }")
        self._close_btn.setToolTip(T("result.close_tooltip"))
        self._close_btn.clicked.connect(self.hide)
        outer.addWidget(self._close_btn)

        self.hide()

    def show_result(self, kind: str, title: str, detail: str = "", actions=None):
        """顯示一則結果。

        kind：ok / warn / fail / info（只影響左側色條）。
        actions：[(按鈕文字, 回呼函式), ...]，最多保留前兩個，避免搶走焦點。
        """
        color = _KIND_COLORS.get(kind, _KIND_COLORS["info"])
        self._accent.setStyleSheet(f"background: {color}; border-radius: 1px;")
        self._title.setText(title)
        self._detail.setText(detail or "")
        self._detail.setVisible(bool(detail))

        for btn in self._action_buttons:
            self._btn_row.removeWidget(btn)
            btn.setParent(None)
            btn.deleteLater()
        self._action_buttons = []
        self._actions = list(actions or [])[:2]
        for label, callback in self._actions:
            btn = QPushButton(label)
            btn.setStyleSheet("QPushButton { font-size: 11px; padding: 3px 10px; }")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, cb=callback: cb())
            self._btn_row.addWidget(btn)
            self._action_buttons.append(btn)

        self.show()

    def action_labels(self) -> list[str]:
        return [btn.text() for btn in self._action_buttons]


if __name__ == "__main__":
    import os
    import sys

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from PyQt6.QtWidgets import QApplication

    app = QApplication([])
    w = ResultBar()
    assert not w.isVisible()
    print("  [OK] 預設隱藏")

    hit: list[str] = []
    w.show_result("ok", "標題", "摘要", [("開始跑", lambda: hit.append("run"))])
    assert w._title.text() == "標題"
    assert w._detail.text() == "摘要"
    assert w.action_labels() == ["開始跑"]
    w._action_buttons[0].click()
    assert hit == ["run"], hit
    print("  [OK] 顯示結果與動作按鈕可觸發")

    w.show_result(
        "fail", "失敗", "", [("甲", lambda: None), ("乙", lambda: None), ("丙", lambda: None)]
    )
    assert w.action_labels() == ["甲", "乙"], w.action_labels()
    assert not w._detail.isVisible()
    print("  [OK] 最多兩個動作、空摘要自動隱藏")

    w._close_btn.click()
    assert not w.isVisible()
    print("  [OK] 關閉按鈕可收起")

    print("\n=== All ResultBar checks passed ===")
    raise SystemExit(0)
