"""全螢幕取色器（顏色偵測步驟「從畫面選色」用）。

開啟時先對所有螢幕拍一份快照（父視窗已縮小），之後滑鼠移動只從快照取樣、
零延遲。放大鏡顯示色碼與「偵測區域命中率」；若有偵測區域，進場先列出
區域內最常見的幾個顏色（候選色卡，點一下選用）。Esc 取消回 None。
"""

import sys
from typing import Optional

import numpy as np
from PyQt6.QtCore import QEventLoop, QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from i18n import T

# 放大鏡：抓游標周圍 (2*_HALF+1)² 個像素，每格放大 _CELL px
_HALF = 10
_CELL = 12
_MAX_SUGGESTIONS = 3


def to_hex(rgb: tuple[int, int, int]) -> str:
    """(r,g,b) → '#RRGGBB'（與步驟表單 color 欄位格式一致）。"""
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, rgb[0])), max(0, min(255, rgb[1])), max(0, min(255, rgb[2]))
    )


def color_name(rgb: tuple[int, int, int]) -> str:
    """(r,g,b) → 白話色名（紅/橙/黃/綠/青/藍/紫/粉/灰/黑/白）。"""
    r, g, b = (max(0, min(255, v)) for v in rgb)
    mx, mn = max(r, g, b), min(r, g, b)
    if mx - mn < 24:  # 無彩色
        if mx < 60:
            return T("colorname.black")
        if mx < 170:
            return T("colorname.gray")
        return T("colorname.white")
    if mx == r:  # hue 由紅起算
        hue = (60 * ((g - b) / (mx - mn))) % 360
    elif mx == g:
        hue = 60 * ((b - r) / (mx - mn)) + 120
    else:
        hue = 60 * ((r - g) / (mx - mn)) + 240
    if hue < 15 or hue >= 345:
        return T("colorname.red")
    if hue < 45:
        return T("colorname.orange")
    if hue < 70:
        return T("colorname.yellow")
    if hue < 160:
        return T("colorname.green")
    if hue < 200:
        return T("colorname.cyan")
    if hue < 260:
        return T("colorname.blue")
    if hue < 320:
        return T("colorname.purple")
    return T("colorname.pink")


def match_fraction(bgr: Optional[np.ndarray], rgb: tuple[int, int, int], tolerance: int) -> float:
    """每個通道色差 ≤ tolerance 的像素比例（0.0–1.0）。

    與 core/05_main_loop._color_match_fraction 同義（inRange 對 [0,255] 像素
    的 clipped 上下界等價於逐通道 abs 色差 ≤ tol），bgr 為 Nx3（或 HxWx3）BGR。
    """
    if bgr is None or bgr.size == 0:
        return 0.0
    pixels = bgr.reshape(-1, 3).astype(np.int16)
    tol = max(0, min(255, int(tolerance)))
    target = np.array([rgb[2], rgb[1], rgb[0]], dtype=np.int16)
    matched = (np.abs(pixels - target) <= tol).all(axis=1)
    return float(np.count_nonzero(matched)) / len(matched)


def suggest_colors(bgr: Optional[np.ndarray], max_colors: int = _MAX_SUGGESTIONS) -> list:
    """區域內最常見的顏色（RGB）連同占比 (%)，量化 32 級後統計。"""
    if bgr is None or bgr.size == 0:
        return []
    pixels = bgr.reshape(-1, 3)
    if len(pixels) == 0:
        return []
    quantized = (pixels // 32).astype(np.int16)
    unique, inverse, counts = np.unique(quantized, axis=0, return_inverse=True, return_counts=True)
    total = len(pixels)
    result = []
    for idx in np.argsort(-counts):
        cnt = int(counts[idx])
        pct = int(round(cnt / total * 100))
        if pct < 3:
            break
        pixels_in_bin = pixels[inverse == idx]
        b, g, r = (int(v) for v in pixels_in_bin.mean(axis=0))
        result.append(((r, g, b), pct))
        if len(result) >= max_colors:
            break
    return result


class ColorEyedropper(QWidget):
    finished = pyqtSignal()

    def __init__(
        self,
        grabs: Optional[list] = None,
        roi_screen_rect: Optional[tuple[int, int, int, int]] = None,
        tolerance: int = 40,
    ):
        super().__init__()
        # grabs: [(screen geometry, QImage, devicePixelRatio)]，測試可注入
        self._grabs = grabs if grabs is not None else self._grab_screens()
        self._result: Optional[tuple[int, int, int]] = None
        self._pos: Optional[QPoint] = None  # 全域邏輯座標
        self._tolerance = max(0, min(255, int(tolerance)))
        self._roi_bgr = self._extract_roi_bgr(roi_screen_rect)
        self._suggestions = suggest_colors(self._roi_bgr)
        self._chip_rects: list[tuple[QRect, tuple[int, int, int]]] = []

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

    def _extract_roi_bgr(self, roi: Optional[tuple[int, int, int, int]]) -> Optional[np.ndarray]:
        """把螢幕絕對矩形內的快照裁成 Nx3 BGR；跨螢幕會拼接，失敗回 None。"""
        if not roi or roi[2] <= 0 or roi[3] <= 0:
            return None
        pieces = []
        rx, ry, rw, rh = roi
        for geo, img, dpr in self._grabs:
            if img.isNull():
                continue
            dx = int((rx - geo.x()) * dpr)
            dy = int((ry - geo.y()) * dpr)
            crop = QRect(dx, dy, int(rw * dpr), int(rh * dpr)).intersected(img.rect())
            if crop.isEmpty():
                continue
            piece = img.copy(crop)
            buf = piece.constBits()
            buf.setsize(piece.sizeInBytes())
            arr = np.frombuffer(buf, dtype=np.uint8).reshape(piece.height(), piece.width(), 4)[
                :, :, :3
            ]
            pieces.append(np.ascontiguousarray(arr).reshape(-1, 3))
        if not pieces:
            return None
        return np.concatenate(pieces, axis=0)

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

    def roi_match_pct(self, rgb: tuple[int, int, int]) -> Optional[int]:
        """懸停顏色在偵測區域內的命中率（%）；無區域回 None。"""
        if self._roi_bgr is None:
            return None
        return int(round(match_fraction(self._roi_bgr, rgb, self._tolerance) * 100))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))

        font = QFont()
        font.setPointSize(16)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(16, 36, T("eyedropper.instruction"))

        self._chip_rects = []
        if self._suggestions:
            y = 56
            painter.setFont(font)
            painter.setPen(QColor(180, 180, 180))
            painter.drawText(16, y, T("eyedropper.suggest_hint"))
            y += 14
            chip_font = QFont()
            chip_font.setPointSize(11)
            painter.setFont(chip_font)
            fm = painter.fontMetrics()
            x = 16
            for rgb, pct in self._suggestions:
                swatch_h = fm.height() + 4
                text = f"{pct}%"
                chip_w = swatch_h + 8 + fm.horizontalAdvance(text) + 12
                rect = QRect(x, y, chip_w, swatch_h)
                self._chip_rects.append((rect, rgb))
                painter.setPen(QPen(QColor(120, 120, 120), 1))
                painter.setBrush(QColor(*rgb))
                painter.drawRect(x, y, swatch_h, swatch_h)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QColor(255, 255, 255))
                painter.drawText(x + swatch_h + 8, y + fm.ascent() + 2, text)
                x += chip_w + 16
            y += swatch_h + 8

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
            chip_font = QFont()
            chip_font.setPointSize(12)
            painter.setFont(chip_font)
            fm = painter.fontMetrics()
            ty = ly + sub.height() + fm.ascent() + 4
            painter.drawText(lx, ty, to_hex(rgb))
            pct = self.roi_match_pct(rgb)
            if pct is not None:
                painter.drawText(lx, ty + fm.height(), T("eyedropper.roi_pct", pct=pct))
        painter.end()

    def mouseMoveEvent(self, event):
        self._pos = event.globalPosition().toPoint()
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position().toPoint()
        for rect, rgb in self._chip_rects:
            if rect.contains(pos):
                self._result = rgb
                self.finished.emit()
                self.close()
                return
        if self._pos is not None:
            self._result = self.sample(self._pos)
            self.finished.emit()
            self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._result = None
            self.finished.emit()
            self.close()


def pick_color_from_screen(
    parent_window=None,
    roi_screen_rect: Optional[tuple[int, int, int, int]] = None,
    tolerance: int = 40,
) -> Optional[tuple[int, int, int]]:
    """全螢幕取色；Esc 取消回 None，點擊回 (r, g, b)。

    roi_screen_rect：偵測區域的螢幕絕對像素矩形（提供時顯示候選色卡與命中率）。
    """
    if parent_window:
        was_maxed = parent_window.isMaximized()
        parent_window.showMinimized()
        QApplication.processEvents()

    picker = ColorEyedropper(roi_screen_rect=roi_screen_rect, tolerance=tolerance)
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
