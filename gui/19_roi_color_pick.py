"""偵測區域內選色對話框（顏色偵測步驟「從畫面選色」主路徑）。

以目標視窗快照為底，亮框標示偵測區域，直接在快照上點顏色（含放大鏡）；
右側即時顯示「符合幾 %、門檻幾 %」判決，可調容差與門檻、一鍵「幫我配好
門檻」（實測值打安全折）。回傳 {"color", "tolerance", "min_percent"}。
"""

from typing import Optional

import cv2
import numpy as np
from PyQt6.QtCore import QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen
from PyQt6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from _loader import load_sibling
from i18n import T

_eyedropper = load_sibling("color_eyedropper", "gui/18_color_eyedropper.py")
match_fraction = _eyedropper.match_fraction
to_hex = _eyedropper.to_hex

_HALF = 10  # 放大鏡半徑（裝置像素）
_CELL = 12  # 放大鏡每格大小


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class _SnapshotView(QWidget):
    """快照顯示：亮框偵測區域、懸停放大鏡與色碼、點擊取色。"""

    color_picked = pyqtSignal(int, int)  # 圖片像素座標
    color_hovered = pyqtSignal(int, int)  # 圖片像素座標（滑鼠移動）

    def __init__(self, image: QImage, roi_px: Optional[QRect], parent=None):
        super().__init__(parent)
        self._img = image
        self._roi = roi_px
        self.setMinimumSize(420, 320)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self._hover_px: Optional[tuple[int, int]] = None
        self._hover_widget_pos = None

    def _fit_rect(self) -> QRect:
        if self._img.isNull():
            return QRect()
        avail = self.rect()
        scale = min(avail.width() / self._img.width(), avail.height() / self._img.height())
        w = max(1, int(self._img.width() * scale))
        h = max(1, int(self._img.height() * scale))
        return QRect(
            avail.x() + (avail.width() - w) // 2,
            avail.y() + (avail.height() - h) // 2,
            w,
            h,
        )

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(28, 28, 30))
        fit = self._fit_rect()
        if not fit.isValid():
            painter.end()
            return
        scaled = self._img.scaled(
            fit.size(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawImage(fit, scaled)
        painter.setPen(QPen(QColor(80, 80, 80), 1))
        painter.drawRect(fit.adjusted(0, 0, -1, -1))
        if self._roi is not None:
            sx = fit.width() / self._img.width()
            sy = fit.height() / self._img.height()
            roi = QRect(
                fit.x() + int(self._roi.x() * sx),
                fit.y() + int(self._roi.y() * sy),
                max(2, int(self._roi.width() * sx)),
                max(2, int(self._roi.height() * sy)),
            )
            painter.setPen(QPen(QColor(255, 214, 10), 2))
            painter.drawRect(roi)
        # 放大鏡
        if self._hover_px is not None:
            hx, hy = self._hover_px
            crop = QRect(hx - _HALF, hy - _HALF, 2 * _HALF + 1, 2 * _HALF + 1).intersected(
                self._img.rect()
            )
            if not crop.isEmpty():
                size = (2 * _HALF + 1) * _CELL
                lx = self._hover_widget_pos.x() + 20
                ly = self._hover_widget_pos.y() + 20
                lx = max(2, min(self.width() - size - 2, lx))
                ly = max(2, min(self.height() - size - 2, ly))
                sub = self._img.copy(crop).scaled(
                    crop.width() * _CELL,
                    crop.height() * _CELL,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
                painter.drawImage(lx, ly, sub)
                painter.setPen(QPen(QColor(255, 255, 255), 2))
                painter.drawRect(lx, ly, sub.width() - 1, sub.height() - 1)
        painter.end()

    def _to_image_px(self, widget_pos) -> Optional[tuple[int, int]]:
        fit = self._fit_rect()
        if not fit.isValid() or not fit.contains(widget_pos):
            return None
        x = int((widget_pos.x() - fit.x()) * self._img.width() / fit.width())
        y = int((widget_pos.y() - fit.y()) * self._img.height() / fit.height())
        x = max(0, min(self._img.width() - 1, x))
        y = max(0, min(self._img.height() - 1, y))
        return (x, y)

    def pixel_rgb(self, x: int, y: int) -> tuple[int, int, int]:
        c = self._img.pixelColor(x, y)
        return (c.red(), c.green(), c.blue())

    def mouseMoveEvent(self, event):
        px = self._to_image_px(event.position().toPoint())
        self._hover_widget_pos = event.position().toPoint()
        self._hover_px = px
        if px is not None:
            self.color_hovered.emit(px[0], px[1])
        self.update()

    def leaveEvent(self, event):
        self._hover_px = None
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        px = self._to_image_px(event.position().toPoint())
        if px is not None:
            self.color_picked.emit(px[0], px[1])


class RoiColorPickDialog(QDialog):
    def __init__(
        self,
        snapshot_bgr: np.ndarray,
        roi_px: Optional[dict],
        tolerance: int = 40,
        color_hex: str = "",
        min_percent: float = 50.0,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(T("roi_color_pick.title"))
        self.setModal(True)
        self.resize(980, 620)
        self._bgr = snapshot_bgr
        self._img = bgr_to_qimage(snapshot_bgr)
        h, w = snapshot_bgr.shape[:2]
        self._roi = (
            QRect(int(roi_px["x"]), int(roi_px["y"]), int(roi_px["w"]), int(roi_px["h"]))
            if roi_px
            else None
        )
        if self._roi is not None:
            self._roi = self._roi.intersected(QRect(0, 0, w, h))
            if self._roi.isEmpty():
                self._roi = None
        self._roi_bgr = self._crop_roi_bgr()
        self._picked: Optional[tuple[int, int, int]] = None
        if color_hex:
            try:
                self._picked = (
                    int(color_hex[1:3], 16),
                    int(color_hex[3:5], 16),
                    int(color_hex[5:7], 16),
                )
            except (ValueError, IndexError):
                self._picked = None
        self._result: Optional[dict] = None

        self._view = _SnapshotView(self._img, self._roi, self)
        self._view.color_picked.connect(self._on_picked)
        self._view.color_hovered.connect(self._on_hovered)

        self._swatch = QLabel()
        self._swatch.setFixedSize(28, 28)
        self._swatch.setStyleSheet("background:#888888; border:1px solid #666;")
        self._hex_label = QLabel(T("roi_color_pick.no_color"))

        tol_row = QHBoxLayout()
        tol_row.addWidget(QLabel(T("roi_color_pick.tolerance")))
        self._tol_slider = QSlider(Qt.Orientation.Horizontal)
        self._tol_slider.setRange(0, 255)
        self._tol_slider.setValue(max(0, min(255, int(tolerance))))
        self._tol_value = QLabel(str(self._tol_slider.value()))
        tol_row.addWidget(self._tol_slider, 1)
        tol_row.addWidget(self._tol_value)

        need_row = QHBoxLayout()
        need_row.addWidget(QLabel(T("roi_color_pick.min_percent")))
        self._need_spin = QDoubleSpinBox()
        self._need_spin.setRange(0.0, 100.0)
        self._need_spin.setDecimals(1)
        self._need_spin.setSuffix("%")
        self._need_spin.setValue(float(min_percent))
        need_row.addWidget(self._need_spin)

        self._auto_btn = QPushButton(T("roi_color_pick.auto_tune"))
        self._auto_btn.clicked.connect(self._auto_tune)

        self._verdict = QLabel(T("roi_color_pick.no_color"))
        self._verdict.setWordWrap(True)
        self._hover_label = QLabel("")
        self._hover_label.setStyleSheet("color:#888; font-size:11px;")

        right = QVBoxLayout()
        pick_row = QHBoxLayout()
        pick_row.addWidget(self._swatch)
        pick_row.addWidget(self._hex_label, 1)
        right.addLayout(pick_row)
        right.addLayout(tol_row)
        right.addLayout(need_row)
        right.addWidget(self._auto_btn)
        right.addWidget(self._verdict)
        right.addWidget(self._hover_label)
        right.addStretch(1)
        hint = QLabel(T("roi_color_pick.hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#888; font-size:11px;")
        right.addWidget(hint)

        body = QHBoxLayout()
        body.addWidget(self._view, 1)
        body.addLayout(right)

        ok_btn = QPushButton(T("template_crop.ok"))
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._apply)
        cancel_btn = QPushButton(T("template_crop.cancel"))
        cancel_btn.clicked.connect(self.reject)
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(T("roi_color_pick.instruction")))
        layout.addLayout(body, 1)
        layout.addLayout(btn_row)

        self._tol_slider.valueChanged.connect(self._on_tolerance_changed)
        self._need_spin.valueChanged.connect(self._refresh_verdict)
        self._sync_picked_ui()
        self._refresh_verdict()

    def _crop_roi_bgr(self) -> Optional[np.ndarray]:
        if self._roi is None:
            return self._bgr.reshape(-1, 3)
        r = self._roi
        return np.ascontiguousarray(
            self._bgr[r.y() : r.y() + r.height(), r.x() : r.x() + r.width()]
        )

    def _on_tolerance_changed(self, value: int):
        self._tol_value.setText(str(value))
        self._refresh_verdict()

    def _on_picked(self, x: int, y: int):
        self._picked = self._view.pixel_rgb(x, y)
        self._sync_picked_ui()
        self._refresh_verdict()

    def _on_hovered(self, x: int, y: int):
        rgb = self._view.pixel_rgb(x, y)
        pct = self._roi_pct(rgb)
        self._hover_label.setText(f"{to_hex(rgb)}  ({T('eyedropper.roi_pct', pct=pct)})")

    def _roi_pct(self, rgb: tuple[int, int, int]) -> int:
        if self._roi_bgr is None:
            return 0
        return int(round(match_fraction(self._roi_bgr, rgb, self._tol_slider.value()) * 100))

    def _sync_picked_ui(self):
        if self._picked is None:
            return
        r, g, b = self._picked
        self._swatch.setStyleSheet(f"background: rgb({r},{g},{b}); border:1px solid #666;")
        self._hex_label.setText(to_hex(self._picked))

    def _refresh_verdict(self):
        if self._picked is None:
            self._verdict.setText(T("roi_color_pick.no_color"))
            self._verdict.setStyleSheet("color:#888;")
            self._auto_btn.setEnabled(False)
            return
        pct = self._roi_pct(self._picked)
        need = self._need_spin.value()
        if pct >= need:
            self._verdict.setText(T("roi_color_pick.verdict_ok", pct=pct, need=need))
            self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")
        else:
            self._verdict.setText(T("roi_color_pick.verdict_ng", pct=pct, need=need))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
        self._auto_btn.setEnabled(pct > 0)

    def _auto_tune(self):
        if self._picked is None:
            return
        pct = self._roi_pct(self._picked)
        if pct <= 0:
            return
        need = max(1.0, min(99.0, round(pct * 0.75, 1)))
        self._need_spin.setValue(need)
        self._verdict.setText(T("roi_color_pick.auto_tuned", need=need, pct=pct))
        self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")

    def _apply(self):
        if self._picked is None:
            self.reject()
            return
        self._result = {
            "color": to_hex(self._picked),
            "tolerance": self._tol_slider.value(),
            "min_percent": self._need_spin.value(),
        }
        self.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)


def pick_roi_color_dialog(
    parent,
    snapshot_bgr: np.ndarray,
    roi_px: Optional[dict],
    tolerance: int = 40,
    color_hex: str = "",
    min_percent: float = 50.0,
) -> Optional[dict]:
    dlg = RoiColorPickDialog(snapshot_bgr, roi_px, tolerance, color_hex, min_percent, parent)
    dlg.exec()
    return dlg._result
