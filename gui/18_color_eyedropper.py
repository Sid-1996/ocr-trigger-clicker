"""全螢幕取色器（顏色偵測步驟「從畫面選色」用）。

開啟時先對所有螢幕拍一份快照（父視窗已縮小），之後滑鼠移動只從快照取樣、
零延遲；旁邊跟著放大鏡與色碼，點一下即選取該像素顏色，Esc 取消回 None。
"""

import sys
from typing import Optional

from PyQt6.QtCore import QEventLoop, QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from i18n import T

# 放大鏡：抓游標周圍 (2*_HALF+1)² 個像素，每格放大 _CELL px
_HALF = 10
_CELL = 12


def to_hex(rgb: tuple[int, int, int]) -> str:
    """(r,g,b) → '#RRGGBB'（與步驟表單 color 欄位格式一致）。"""
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, rgb[0])), max(0, min(255, rgb[1])), max(0, min(255, rgb[2]))
    )


class ColorEyedropper(QWidget):
    finished = pyqtSignal()

    def __init__(self, grabs: Optional[list] = None):
        super().__init__()
        # grabs: [(screen geometry, QImage, devicePixelRatio)]，測試可注入
        self._grabs = grabs if grabs is not None else self._grab_screens()
        self._result: Optional[tuple[int, int, int]] = None
        self._pos: Optional[QPoint] = None  # 全域邏輯座標

        all_geometry = QRect()
        for screen in QApplication.screens():
            all_geometry = all_geometry.united(screen.geometry())
        self.setGeometry(all_geometry)

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    @staticmethod
    def _grab_screens() -> list:
        grabs = []
        for screen in QApplication.screens():
            pm = screen.grabWindow(0)
            if pm.isNull():
                continue
            img = pm.toImage().convertToFormat(QImage.Format.Format_RGB32)
            grabs.append((screen.geometry(), img, screen.devicePixelRatio()))
        if not grabs:
            return []
        return grabs

    def _locate(self, gpos: QPoint):
        """回傳 (geometry, image, dpr, 該螢幕內的裝置像素座標)；不在任何螢幕回 None。"""
        for geo, img, dpr in self._grabs:
            if geo.contains(gpos) and not img.isNull():
                x = int((gpos.x() - geo.x()) * dpr)
                y = int((gpos.y() - geo.y()) * dpr)
                x = max(0, min(img.width() - 1, x))
                y = max(0, min(img.height() - 1, y))
                return geo, img, dpr, QPoint(x, y)
        return None

    def sample(self, gpos: QPoint) -> Optional[tuple[int, int, int]]:
        loc = self._locate(gpos)
        if loc is None:
            return None
        c = loc[1].pixelColor(loc[3])
        return (c.red(), c.green(), c.blue())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

        painter.setPen(QColor(255, 255, 255))
        font = QFont()
        font.setPointSize(16)
        painter.setFont(font)
        painter.drawText(16, 36, T("eyedropper.instruction"))

        if self._pos is None:
            painter.end()
            return

        size = (2 * _HALF + 1) * _CELL
        lx = self._pos.x() - self.geometry().x() + 24
        ly = self._pos.y() - self.geometry().y() + 24
        lx = max(4, min(self.width() - size - 4, lx))
        ly = max(4, min(self.height() - size - 4, ly))

        loc = self._locate(self._pos)
        if loc is None:
            painter.end()
            return
        _, img, _, dpos = loc
        crop = QRect(dpos.x() - _HALF, dpos.y() - _HALF, 2 * _HALF + 1, 2 * _HALF + 1).intersected(
            img.rect()
        )
        if crop.isEmpty():
            painter.end()
            return
        sub = img.copy(crop).scaled(
            crop.width() * _CELL,
            crop.height() * _CELL,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        painter.drawImage(lx, ly, sub)

        # 十字準心對準正中央那一格
        cx = lx + (dpos.x() - crop.x()) * _CELL + _CELL // 2
        cy = ly + (dpos.y() - crop.y()) * _CELL + _CELL // 2
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.drawLine(cx - _CELL, cy, cx + _CELL, cy)
        painter.drawLine(cx, cy - _CELL, cx, cy + _CELL)

        rgb = self.sample(self._pos)
        if rgb is not None:
            painter.setPen(QPen(QColor(255, 255, 255), 2))
            painter.drawRect(lx, ly, sub.width() - 1, sub.height() - 1)
            painter.setPen(QColor(255, 255, 255))
            font.setPointSize(12)
            painter.setFont(font)
            painter.drawText(lx, ly + sub.height() + 20, to_hex(rgb))
        painter.end()

    def mouseMoveEvent(self, event):
        self._pos = event.globalPosition().toPoint()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._pos is not None:
            self._result = self.sample(self._pos)
            self.finished.emit()
            self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._result = None
            self.finished.emit()
            self.close()


def pick_color_from_screen(parent_window=None) -> Optional[tuple[int, int, int]]:
    """全螢幕取色；Esc 取消回 None，點擊回 (r, g, b)。"""
    if parent_window:
        was_maxed = parent_window.isMaximized()
        parent_window.showMinimized()
        QApplication.processEvents()

    picker = ColorEyedropper()
    if not picker._grabs:
        # 快照全部失敗（無法抓屏）：不開取色器，直接還原視窗
        picker.deleteLater()
        if parent_window:
            if parent_window.isMaximized():
                parent_window.showMaximized()
            else:
                parent_window.showNormal()
            parent_window.raise_()
            parent_window.activateWindow()
            QApplication.processEvents()
        return None
    picker._pos = QPoint(picker.geometry().center().x() + 40, picker.geometry().center().y() + 40)
    picker.setFocus()
    loop = QEventLoop()
    picker.finished.connect(loop.quit)
    picker.show()
    picker.activateWindow()
    picker.raise_()
    loop.exec()

    if parent_window:
        import time

        time.sleep(0.1)
        if was_maxed:
            parent_window.showMaximized()
        else:
            parent_window.showNormal()
        parent_window.raise_()
        parent_window.activateWindow()
        QApplication.processEvents()

    result = picker._result
    picker.close()
    picker.deleteLater()
    return result


if __name__ == "__main__":
    app = QApplication(sys.argv)
    result = pick_color_from_screen()
    if result:
        print(f"選取顏色：{to_hex(result)}")
    else:
        print("已取消")
    sys.exit(0)
