import os

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QApplication

from _loader import load_sibling

_APP = QApplication.instance() or QApplication([])

_ED = load_sibling("color_eyedropper", "gui/18_color_eyedropper.py")


def _img(w: int, h: int, rgb: tuple[int, int, int]) -> QImage:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(QColor(*rgb))
    return img


def test_to_hex_format_and_clamp():
    assert _ED.to_hex((255, 0, 0)) == "#FF0000"
    assert _ED.to_hex((16, 200, 15)) == "#10C80F"
    assert _ED.to_hex((300, -5, 12)) == "#FF000C"  # 超界收斂


def test_match_fraction_formula():
    # Nx3 BGR：前 3 列是紅（BGR=0,0,255）、第 4 列是綠
    bgr = np.array([[0, 0, 255]] * 3 + [[0, 255, 0]], dtype=np.uint8)
    assert _ED.match_fraction(bgr, (255, 0, 0), 0) == 0.75
    assert _ED.match_fraction(bgr, (0, 255, 0), 0) == 0.25
    assert _ED.match_fraction(bgr, (255, 0, 0), 255) == 1.0
    assert _ED.match_fraction(None, (255, 0, 0), 40) == 0.0


def test_suggest_colors_top_dominant():
    bgr = np.array([[0, 0, 255]] * 90 + [[0, 255, 0]] * 10, dtype=np.uint8)
    result = _ED.suggest_colors(bgr)
    assert result[0][0] == (255, 0, 0)  # RGB
    assert result[0][1] == 90
    assert result[1][1] == 10


def test_suggest_colors_rejects_minor_noise():
    bgr = np.array([[0, 0, 255]] * 99 + [[9, 9, 246]], dtype=np.uint8)
    result = _ED.suggest_colors(bgr)
    # 1% 的雜訊不入候選
    assert len(result) == 1


def test_sample_returns_pixel_color():
    grabs = [(QRect(0, 0, 40, 40), _img(40, 40, (255, 128, 0)), 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs)
    assert ed.sample(QPoint(10, 10)) == (255, 128, 0)
    # 超出畫面座標被夾回邊界，仍能取樣不 crash
    assert ed.sample(QPoint(39, 39)) == (255, 128, 0)


def test_sample_respects_device_pixel_ratio():
    # 螢幕邏輯 40x40、DPR 2 → 快照 80x80 裝置像素
    img = _img(80, 80, (0, 255, 0))
    img.setPixelColor(20, 20, QColor(255, 0, 0))
    grabs = [(QRect(0, 0, 40, 40), img, 2.0)]
    ed = _ED.ColorEyedropper(grabs=grabs)
    assert ed.sample(QPoint(10, 10)) == (255, 0, 0)  # 邏輯(10,10)→裝置(20,20)
    assert ed.sample(QPoint(30, 30)) == (0, 255, 0)


def test_sample_outside_grabs_returns_none():
    grabs = [(QRect(0, 0, 40, 40), _img(40, 40, (0, 0, 255)), 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs)
    assert ed.sample(QPoint(100, 100)) is None


def test_roi_extraction_and_hover_pct():
    # 快照左半紅右半綠；ROI 螢幕矩形 (10,10,40,20) 跨兩側
    img = _img(80, 80, (255, 0, 0))
    painter_img = img  # 右半綠：直接逐行填
    for x in range(40, 80):
        for y in range(80):
            painter_img.setPixelColor(x, y, QColor(0, 255, 0))
    grabs = [(QRect(0, 0, 80, 80), painter_img, 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs, roi_screen_rect=(10, 10, 40, 20), tolerance=0)
    assert ed._roi_bgr is not None
    assert ed._roi_bgr.shape == (800, 3)  # 40x20
    # ROI 內 x=10..49：左半紅 30 欄、右半綠 10 欄
    assert ed.roi_match_pct((255, 0, 0)) == 75
    assert ed.roi_match_pct((0, 255, 0)) == 25
    # 無 ROI 時命中率回 None
    ed2 = _ED.ColorEyedropper(grabs=grabs)
    assert ed2.roi_match_pct((255, 0, 0)) is None


def test_roi_extraction_respects_dpr():
    img = _img(160, 160, (10, 20, 30))
    grabs = [(QRect(0, 0, 80, 80), img, 2.0)]
    ed = _ED.ColorEyedropper(grabs=grabs, roi_screen_rect=(10, 10, 40, 20), tolerance=40)
    # 邏輯矩形 ×2 → 裝置 (20,20,80,40) = 3200 像素
    assert ed._roi_bgr.shape == (3200, 3)


def test_suggestions_generated_for_roi():
    img = _img(80, 80, (255, 0, 0))
    grabs = [(QRect(0, 0, 80, 80), img, 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs, roi_screen_rect=(10, 10, 40, 20), tolerance=0)
    assert len(ed._suggestions) == 1
    assert ed._suggestions[0][0] == (255, 0, 0)


def test_grab_screens_offscreen_smoke(qt_app):
    # 真實抓屏路徑（offscreen 可能全 null → 回空清單也是合法結果）
    grabs = _ED.ColorEyedropper._grab_screens()
    assert isinstance(grabs, list)
    for geo, img, dpr in grabs:
        assert not img.isNull()
        assert dpr >= 1.0
        assert isinstance(geo, QRect)


def test_paint_event_smoke(qt_app):
    grabs = [(QRect(0, 0, 40, 40), _img(40, 40, (200, 100, 50)), 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs)
    ed._pos = QPoint(10, 10)
    pix = ed.grab()  # 觸發 paintEvent（放大鏡繪製路徑）
    assert not pix.isNull()
    ed.deleteLater()


def test_paint_event_with_chips_and_pct(qt_app):
    img = _img(80, 80, (255, 0, 0))
    grabs = [(QRect(0, 0, 80, 80), img, 1.0)]
    ed = _ED.ColorEyedropper(grabs=grabs, roi_screen_rect=(10, 10, 40, 20), tolerance=0)
    ed._pos = QPoint(10, 10)
    pix = ed.grab()  # 候選色卡 + 命中率繪製路徑
    assert not pix.isNull()
    assert len(ed._chip_rects) == 1
    ed.deleteLater()
