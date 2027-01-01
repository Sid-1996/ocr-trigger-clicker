import os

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
