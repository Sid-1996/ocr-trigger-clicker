"""偵測畫面選色對話框（顏色偵測步驟「從畫面選色」主路徑）。

以目標視窗快照為底，雙模式：
- region：亮框偵測區域並放大顯示（點擊只落在區域內），右側即時判決
  「符合幾 %、門檻幾 %」，可調容差與門檻、一鍵「幫我配好門檻」。
- point：整張快照可點，選定一個像素當「單點」（放大鏡輔助），無占比門檻。
回傳 region：{"color","tolerance","min_percent"}；point：{"color","tolerance","point_px"}。
"""

from typing import Optional

import cv2
import numpy as np
from PyQt6.QtCore import QPoint, QRect, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen
from PyQt6.QtWidgets import (
    QComboBox,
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
color_name = _eyedropper.color_name

_HALF = 10  # 放大鏡半徑（裝置像素）
_CELL = 12  # 放大鏡每格大小
_THUMB_W = 150  # 整窗縮圖寬度
_LEVEL_PERCENTS = {"appear": 15.0, "majority": 55.0, "entire": 90.0}
_LEVEL_PRESETS = tuple(_LEVEL_PERCENTS.values())


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class _SnapshotView(QWidget):
    """快照顯示：可只顯示某個裁切區域（offset 對回原圖座標）、懸停放大鏡、點擊取色。"""

    color_picked = pyqtSignal(int, int)  # 原圖像素座標
    color_hovered = pyqtSignal(int, int)  # 原圖像素座標（滑鼠移動）

    def __init__(
        self,
        image: QImage,
        view_rect: Optional[QRect] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._full = image
        if view_rect is not None and view_rect.isValid():
            self._view = QRect(view_rect)
            self._crop = image.copy(self._view)
        else:
            self._view = None
            self._crop = image
        self._point: Optional[tuple[int, int]] = None  # 單點標記（原圖座標）
        self.setMinimumSize(420, 320)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self._hover_px: Optional[tuple[int, int]] = None
        self._hover_widget_pos = QPoint(0, 0)

    def set_point(self, x: int, y: int):
        self._point = (x, y)
        self.update()

    def set_snapshot(self, image: QImage, view_rect: Optional[QRect] = None):
        """重新截圖後更新底圖與檢視範圍。"""
        self._full = image
        if view_rect is not None and view_rect.isValid():
            self._view = QRect(view_rect)
            self._crop = image.copy(self._view)
        else:
            self._view = None
            self._crop = image
        self.update()

    def _fit_rect(self) -> QRect:
        if self._crop.isNull():
            return QRect()
        avail = self.rect()
        scale = min(avail.width() / self._crop.width(), avail.height() / self._crop.height())
        w = max(1, int(self._crop.width() * scale))
        h = max(1, int(self._crop.height() * scale))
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
        scaled = self._crop.scaled(
            fit.size(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter.drawImage(fit, scaled)
        painter.setPen(QPen(QColor(80, 80, 80), 1))
        painter.drawRect(fit.adjusted(0, 0, -1, -1))
        if self._view is not None:
            # 放大顯示的就是偵測區域：以亮黃框標示邊界
            painter.setPen(QPen(QColor(255, 214, 10), 2))
            painter.drawRect(fit.adjusted(1, 1, -2, -2))

        # 單點標記（在檢視範圍內才畫）
        if self._point is not None:
            px, py = self._point
            if self._to_view_px(px, py) is not None:
                ox = self._view.x() if self._view else 0
                oy = self._view.y() if self._view else 0
                fx = fit.x() + (px - ox) * fit.width() / self._crop.width()
                fy = fit.y() + (py - oy) * fit.height() / self._crop.height()
                painter.setPen(QPen(QColor(255, 255, 255), 2))
                painter.setBrush(QColor(255, 214, 10))
                painter.drawEllipse(QPoint(int(fx), int(fy)), 6, 6)
                painter.setBrush(Qt.BrushStyle.NoBrush)

        # 放大鏡
        if self._hover_px is not None:
            hx, hy = self._hover_px
            crop = QRect(hx - _HALF, hy - _HALF, 2 * _HALF + 1, 2 * _HALF + 1).intersected(
                self._full.rect()
            )
            if not crop.isEmpty():
                size = (2 * _HALF + 1) * _CELL
                lx = self._hover_widget_pos.x() + 20
                ly = self._hover_widget_pos.y() + 20
                lx = max(2, min(self.width() - size - 2, lx))
                ly = max(2, min(self.height() - size - 2, ly))
                sub = self._full.copy(crop).scaled(
                    crop.width() * _CELL,
                    crop.height() * _CELL,
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.FastTransformation,
                )
                painter.drawImage(lx, ly, sub)
                painter.setPen(QPen(QColor(255, 255, 255), 2))
                painter.drawRect(lx, ly, sub.width() - 1, sub.height() - 1)

        # 整窗縮圖對照（只在放大顯示局部時出現）
        if self._view is not None and self._view.size() != self._full.size():
            tw = min(_THUMB_W, self.width() // 4)
            th = max(1, int(self._full.height() * tw / self._full.width()))
            tx, ty = 8, self.height() - th - 8
            thumb = self._full.scaled(
                tw,
                th,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            painter.drawImage(tx, ty, thumb)
            painter.setPen(QPen(QColor(255, 214, 10), 1))
            painter.drawRect(
                tx + int(self._view.x() * tw / self._full.width()),
                ty + int(self._view.y() * th / self._full.height()),
                max(2, int(self._view.width() * tw / self._full.width())),
                max(2, int(self._view.height() * th / self._full.height())),
            )
            painter.setPen(QPen(QColor(120, 120, 120), 1))
            painter.drawRect(tx - 1, ty - 1, tw + 1, th + 1)
        painter.end()

    def _to_view_px(self, x: int, y: int):
        """原圖座標是否落在檢視範圍內；是則回傳裁切內座標。"""
        ox = self._view.x() if self._view else 0
        oy = self._view.y() if self._view else 0
        vx, vy = x - ox, y - oy
        if 0 <= vx < self._crop.width() and 0 <= vy < self._crop.height():
            return vx, vy
        return None

    def _to_image_px(self, widget_pos) -> Optional[tuple[int, int]]:
        fit = self._fit_rect()
        if not fit.isValid() or not fit.contains(widget_pos):
            return None
        x = int((widget_pos.x() - fit.x()) * self._crop.width() / fit.width())
        y = int((widget_pos.y() - fit.y()) * self._crop.height() / fit.height())
        x = max(0, min(self._crop.width() - 1, x))
        y = max(0, min(self._crop.height() - 1, y))
        ox = self._view.x() if self._view else 0
        oy = self._view.y() if self._view else 0
        return (x + ox, y + oy)

    def pixel_rgb(self, x: int, y: int) -> tuple[int, int, int]:
        c = self._full.pixelColor(x, y)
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
        mode: str = "region",
        recapture_cb=None,
        expect: str = "present",
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(T("roi_color_pick.title"))
        self.setModal(True)
        self.resize(1040, 700)
        self._mode = mode if mode in ("region", "point") else "region"
        # present：顏色達到門檻才通過；absent：顏色不足（或該點顏色不同）才通過
        self._expect = "absent" if expect == "absent" else "present"
        self._bgr = snapshot_bgr
        self._img = bgr_to_qimage(snapshot_bgr)
        h, w = snapshot_bgr.shape[:2]
        roi = None
        if roi_px and self._mode == "region":
            roi = QRect(int(roi_px["x"]), int(roi_px["y"]), int(roi_px["w"]), int(roi_px["h"]))
            roi = roi.intersected(QRect(0, 0, w, h))
            if roi.isEmpty():
                roi = None
        self._roi = roi
        self._roi_bgr = self._crop_roi_bgr()
        self._picked: Optional[tuple[int, int, int]] = None
        self._point_px: Optional[tuple[int, int]] = None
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

        view_rect = self._roi if self._roi is not None else None
        self._view = _SnapshotView(self._img, view_rect, self)
        self._view.color_picked.connect(self._on_picked)
        self._view.color_hovered.connect(self._on_hovered)

        self._swatch = QLabel()
        self._swatch.setFixedSize(28, 28)
        self._swatch.setStyleSheet("background:#888888; border:1px solid #666;")
        self._hex_label = QLabel(T("roi_color_pick.no_color"))

        self._tol_slider = QSlider(Qt.Orientation.Horizontal)
        self._tol_slider.setRange(0, 255)
        self._tol_slider.setValue(max(0, min(255, int(tolerance))))
        self._tol_value = QLabel(str(self._tol_slider.value()))
        tol_row = QHBoxLayout()
        tol_row.addWidget(QLabel(T("roi_color_pick.tolerance")))
        tol_row.addWidget(self._tol_slider, 1)
        tol_row.addWidget(self._tol_value)
        self._tol_slider.setToolTip(T("roi_color_pick.tolerance_example"))

        # 容差屬於微調：預設收合（普通使用者不需要懂 0-255）
        self._tuning_toggle = QPushButton(T("roi_color_pick.tuning_toggle"))
        self._tuning_toggle.setFlat(True)
        self._tuning_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tuning_toggle.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._tuning_box = QWidget()
        self._tuning_box.setVisible(False)
        tuning_layout = QHBoxLayout(self._tuning_box)
        tuning_layout.setContentsMargins(0, 0, 0, 0)
        tuning_layout.addLayout(tol_row)
        self._tuning_toggle.clicked.connect(
            lambda: self._tuning_box.setVisible(not self._tuning_box.isVisible())
        )

        # 門檻只有一個入口：下拉（每項自帶數字）＋選「自訂」才出現的數字框；
        # need_spin 是數值真相來源，下拉永遠對齊它（不會再出現下拉說 55%、實際 35%）
        self._need_spin = QDoubleSpinBox()
        self._need_spin.setRange(0.0, 100.0)
        self._need_spin.setDecimals(1)
        self._need_spin.setSuffix("%")
        self._need_spin.setValue(float(min_percent))
        self._level_combo = QComboBox()
        self._level_combo.addItem(T("roi_color_pick.level_auto"), "auto")
        for _lv_key in ("appear", "majority", "entire"):
            self._level_combo.addItem("", _lv_key)
        self._level_combo.addItem("", "custom")
        self._level_row = QWidget()
        _lr = QHBoxLayout(self._level_row)
        _lr.setContentsMargins(0, 0, 0, 0)
        _lr.addWidget(self._level_combo, 1)
        _lr.addWidget(self._need_spin)
        self._sync_level_to_need()

        self._recapture_btn = QPushButton(T("roi_color_pick.recapture"))
        self._recapture_btn.clicked.connect(self._recapture)
        self._recapture_cb = recapture_cb

        self._verdict = QLabel(T("roi_color_pick.no_color"))
        self._verdict.setWordWrap(True)
        self._hover_label = QLabel("")
        self._hover_label.setStyleSheet("color:#888; font-size:11px;")

        right = QVBoxLayout()
        pick_row = QHBoxLayout()
        pick_row.addWidget(self._swatch)
        pick_row.addWidget(self._hex_label, 1)
        right.addLayout(pick_row)
        if self._mode == "region":
            right.addWidget(
                QLabel(
                    T(
                        "roi_color_pick.level_label_absent"
                        if self._expect == "absent"
                        else "roi_color_pick.level_label"
                    )
                )
            )
            right.addWidget(self._level_row)
        right.addWidget(self._tuning_toggle)
        right.addWidget(self._tuning_box)
        right.addWidget(self._verdict)
        right.addWidget(self._hover_label)
        right.addStretch(1)
        if self._recapture_cb is not None:
            right.addWidget(self._recapture_btn)
        hint_key = "roi_color_pick.hint" if self._mode == "region" else "roi_color_pick.hint_point"
        hint = QLabel(T(hint_key))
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
        if self._mode == "region":
            instr_key = (
                "roi_color_pick.instruction_no_roi"
                if self._roi is None
                else "roi_color_pick.instruction"
            )
        else:
            instr_key = "roi_color_pick.instruction_point"
        self._instr_label = QLabel(T(instr_key))
        layout.addWidget(self._instr_label)
        layout.addLayout(body, 1)
        layout.addLayout(btn_row)

        self._tol_slider.valueChanged.connect(self._on_tolerance_changed)
        self._need_spin.valueChanged.connect(self._on_need_changed)
        self._level_combo.currentIndexChanged.connect(self._on_level_changed)
        self._sync_picked_ui()
        self._refresh_verdict()

    def _crop_roi_bgr(self) -> Optional[np.ndarray]:
        if self._mode != "region":
            return None
        if self._roi is None:
            return self._bgr.reshape(-1, 3)
        r = self._roi
        return np.ascontiguousarray(
            self._bgr[r.y() : r.y() + r.height(), r.x() : r.x() + r.width()]
        )

    @staticmethod
    def _classify_level(min_percent: float) -> int:
        """門檻 → 下拉索引：對上預設三檔回 1/2/3，其餘回 4（自訂）。"""
        for i, preset in enumerate(_LEVEL_PRESETS, start=1):
            if abs(min_percent - preset) < 0.05:
                return i
        return 4

    def _refresh_level_texts(self):
        """下拉文字依條件方向切換，每項自帶實際數字；自訂項顯示目前門檻值。"""
        absent = self._expect == "absent"
        keys = (
            ("step_form.color_level_appear", "step_form.color_level_appear_absent"),
            ("step_form.color_level_majority", "step_form.color_level_majority_absent"),
            ("step_form.color_level_entire", "step_form.color_level_entire_absent"),
        )
        for i, (present_key, absent_key) in enumerate(keys, start=1):
            self._level_combo.setItemText(i, T(absent_key if absent else present_key))
        custom_key = (
            "step_form.color_level_custom_absent" if absent else "step_form.color_level_custom"
        )
        self._level_combo.setItemText(4, T(custom_key, percent=("%g" % self._need_spin.value())))

    def _sync_level_to_need(self):
        """下拉對齊實際門檻：落在預設三檔選該檔，否則選「自訂（xx%）」並顯示數字框。"""
        idx = self._classify_level(self._need_spin.value())
        self._level_combo.blockSignals(True)
        self._level_combo.setCurrentIndex(idx)
        self._level_combo.blockSignals(False)
        self._need_spin.setVisible(idx == 4)
        self._refresh_level_texts()

    def _on_need_changed(self, _value):
        if self._level_combo.currentData() == "custom":
            self._refresh_level_texts()
        self._refresh_verdict()

    def _on_level_changed(self, _idx):
        lv = self._level_combo.currentData()
        if lv == "auto":
            if self._picked is not None:
                self._auto_tune()
            else:
                # 還沒選色：提示先點色，不要靜默無反應
                self._verdict.setText(T("roi_color_pick.pick_first"))
                self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
            return
        if lv == "custom":
            self._need_spin.setVisible(True)
            self._refresh_level_texts()
            self._refresh_verdict()
            return
        self._need_spin.blockSignals(True)
        self._need_spin.setValue(_LEVEL_PERCENTS.get(lv, 55.0))
        self._need_spin.blockSignals(False)
        self._need_spin.setVisible(False)
        self._refresh_level_texts()
        self._refresh_verdict()

    def _on_tolerance_changed(self, value: int):
        self._tol_value.setText(str(value))
        self._refresh_verdict()

    def _suggest_point_tolerance(self, x: int, y: int) -> int:
        """依選定點周圍 7x7 的色彩變異建議容差：雜訊大的區域自動放寬。"""
        h, w = self._bgr.shape[:2]
        x0, x1 = max(0, x - 3), min(w, x + 4)
        y0, y1 = max(0, y - 3), min(h, y + 4)
        patch = self._bgr[y0:y1, x0:x1].reshape(-1, 3).astype(np.int16)
        center = np.array([[self._bgr[y, x]]], dtype=np.int16)
        dev = int(np.abs(patch - center).max())
        return max(10, min(120, dev * 2 + 10))

    def _on_picked(self, x: int, y: int):
        self._picked = self._view.pixel_rgb(x, y)
        if self._mode == "point":
            self._point_px = (x, y)
            self._view.set_point(x, y)
            self._tol_slider.setValue(self._suggest_point_tolerance(x, y))
        elif self._level_combo.currentData() == "auto":
            # 自動判斷：_auto_tune 會自己寫判決訊息（含 0% 的引導），不再被 _refresh_verdict 蓋掉
            self._auto_tune()
            self._sync_picked_ui()
            return
        self._sync_picked_ui()
        self._refresh_verdict()

    def _on_hovered(self, x: int, y: int):
        rgb = self._view.pixel_rgb(x, y)
        text = f"{color_name(rgb)} ({to_hex(rgb)})"
        if self._mode == "region":
            pct = self._roi_pct(rgb)
            text += f"  ({T('eyedropper.roi_pct', pct=pct)})"
        self._hover_label.setText(text)

    def _roi_pct(self, rgb: tuple[int, int, int]) -> int:
        if self._roi_bgr is None:
            return 0
        return int(round(match_fraction(self._roi_bgr, rgb, self._tol_slider.value()) * 100))

    def _sync_picked_ui(self):
        if self._picked is None:
            return
        r, g, b = self._picked
        self._swatch.setStyleSheet(f"background: rgb({r},{g},{b}); border:1px solid #666;")
        self._hex_label.setText(color_name(self._picked))
        self._swatch.setToolTip(to_hex(self._picked))

    def _refresh_verdict(self):
        if self._picked is None:
            self._verdict.setText(T("roi_color_pick.no_color"))
            self._verdict.setStyleSheet("color:#888;")
            self._verdict.setToolTip("")
            return
        if self._mode == "point":
            self._verdict.setText(T("roi_color_pick.point_set", color=color_name(self._picked)))
            self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")
            self._verdict.setToolTip(to_hex(self._picked))
            return
        pct = self._roi_pct(self._picked)
        need = self._need_spin.value()
        need_text = "%g" % need
        if self._expect == "absent":
            # 反向條件（顏色少於門檻才觸發）：兩種狀態都是「設定有效」，不用 ✗ 嚇使用者
            key = (
                "roi_color_pick.verdict_absent_hit"
                if pct < need
                else "roi_color_pick.verdict_absent_idle"
            )
            self._verdict.setText(T(key))
            self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")
        elif pct == 0:
            # 顏色幾乎沒出現：低門檻也救不了，直接告訴使用者原因與下一步
            self._verdict.setText(T("roi_color_pick.zero_pct"))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
        elif pct >= need:
            self._verdict.setText(T("roi_color_pick.verdict_ok_human"))
            self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")
        else:
            self._verdict.setText(T("roi_color_pick.verdict_ng_human"))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
        self._verdict.setToolTip(T("roi_color_pick.verdict_detail", pct=pct, need=need_text))

    def _auto_tune(self):
        if self._picked is None:
            return
        pct = self._roi_pct(self._picked)
        if self._expect == "absent":
            if pct <= 0:
                self._sync_level_to_need()
                self._verdict.setText(T("roi_color_pick.auto_none_absent"))
                self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
                return
            # 界線設在目前占比的 75%：現在不會觸發，顏色掉到界線以下才觸發
            need = max(1.0, min(99.0, round(pct * 0.75, 1)))
            self._need_spin.setValue(need)
            self._sync_level_to_need()
            self._verdict.setText(
                T("roi_color_pick.auto_tuned_absent", need=("%g" % need), pct=pct)
            )
            self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")
            return
        if pct <= 0:
            # 不再靜默無反應：說明為什麼配不了、下一步怎麼做
            self._sync_level_to_need()
            self._verdict.setText(T("roi_color_pick.auto_none"))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
            return
        need = max(1.0, min(99.0, round(pct * 0.75, 1)))
        self._need_spin.setValue(need)
        self._sync_level_to_need()
        self._verdict.setText(T("roi_color_pick.auto_tuned", need=("%g" % need), pct=pct))
        self._verdict.setStyleSheet("color:#4caf50; font-weight:bold;")

    def _recapture(self):
        """重新擷取視窗快照（讓使用者先把遊戲弄到目標狀態再點顏色）。"""
        if self._recapture_cb is None:
            return
        img = self._recapture_cb()
        if img is None or img.size == 0:
            self._verdict.setText(T("roi_color_pick.recapture_failed"))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
            return
        h, w = img.shape[:2]
        self._bgr = img
        self._img = bgr_to_qimage(img)
        if self._roi is not None:
            self._roi = self._roi.intersected(QRect(0, 0, w, h))
            if self._roi.isEmpty():
                self._roi = None
        self._roi_bgr = self._crop_roi_bgr()
        view_rect = self._roi if self._roi is not None else None
        self._view.set_snapshot(self._img, view_rect)
        if self._mode == "point" and self._point_px is not None:
            # 單點模式重截後自動取該座標的新顏色（座標不變、顏色跟上最新畫面）
            px, py = self._point_px
            px = max(0, min(self._img.width() - 1, px))
            py = max(0, min(self._img.height() - 1, py))
            self._point_px = (px, py)
            self._picked = self._view.pixel_rgb(px, py)
            self._view.set_point(px, py)
            self._sync_picked_ui()
        self._refresh_verdict()

    def _apply(self):
        if self._picked is None:
            # 沒選色就按確認：留在對話框並提示，不靜默關閉（使用者不會以為存好了）
            self._verdict.setText(T("roi_color_pick.pick_first"))
            self._verdict.setStyleSheet("color:#e67e22; font-weight:bold;")
            return
        if self._mode == "point":
            if self._point_px is None:
                self.reject()
                return
            self._result = {
                "color": to_hex(self._picked),
                "tolerance": self._tol_slider.value(),
                "point_px": self._point_px,
            }
        else:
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
    mode: str = "region",
    recapture_cb=None,
    expect: str = "present",
) -> Optional[dict]:
    """開啟模態選色對話框；取消回 None，確認回 dict。"""
    dlg = RoiColorPickDialog(
        snapshot_bgr, roi_px, tolerance, color_hex, min_percent, mode, recapture_cb, expect, parent
    )
    dlg.exec()
    return dlg._result
