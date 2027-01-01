import os

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect
from PyQt6.QtWidgets import QApplication

from _loader import load_sibling

_APP = QApplication.instance() or QApplication([])

_RCP = load_sibling("roi_color_pick", "gui/19_roi_color_pick.py")
_ED = load_sibling("color_eyedropper", "gui/18_color_eyedropper.py")


def _snapshot(half_red_half_green: bool = True) -> np.ndarray:
    """160x120 BGR 快照：左半紅、右半綠（ROI 慣例 BGR）。"""
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    img[:, :80] = (0, 0, 255)  # BGR 紅
    if half_red_half_green:
        img[:, 80:] = (0, 255, 0)  # BGR 綠
    return img


def _dialog(roi_px=None, **kw) -> _RCP.RoiColorPickDialog:
    return _RCP.RoiColorPickDialog(_snapshot(), roi_px, **kw)


def test_bgr_to_qimage_colors():
    img = _RCP.bgr_to_qimage(_snapshot())
    c = img.pixelColor(40, 60)  # 左半 → 紅
    assert (c.red(), c.green(), c.blue()) == (255, 0, 0)
    c2 = img.pixelColor(120, 60)  # 右半 → 綠
    assert (c2.red(), c2.green(), c2.blue()) == (0, 255, 0)


def test_picked_color_verdict_pass():
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, tolerance=0, min_percent=50.0)
    dlg._on_picked(10, 10)  # ROI 內紅色
    pct = dlg._roi_pct((255, 0, 0))
    assert pct == 100
    dlg._refresh_verdict()
    assert "✓" in dlg._verdict.text()
    dlg.deleteLater()


def test_picked_color_verdict_fail_then_auto_tune():
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, tolerance=0, min_percent=50.0)
    dlg._on_picked(120, 60)  # 點到 ROI 外的綠色 → ROI 內占比 0
    dlg._refresh_verdict()
    assert "✗" in dlg._verdict.text()
    assert dlg._need_spin.value() == 50.0  # 0% 時自動判斷不會改門檻
    dlg.deleteLater()


def test_auto_tune_safety_margin():
    # ROI 半紅半綠：紅色實測 50% → 門檻自動設 37.5%
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :50] = (0, 0, 255)
    img[:, 50:] = (0, 255, 0)
    dlg = _RCP.RoiColorPickDialog(img, {"x": 0, "y": 0, "w": 100, "h": 100}, 0, "", 50.0)
    dlg._on_picked(10, 10)
    assert dlg._roi_pct((255, 0, 0)) == 50
    dlg._auto_tune()
    assert dlg._need_spin.value() == 37.5
    dlg.deleteLater()


def test_tolerance_change_updates_verdict():
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, tolerance=0, min_percent=50.0)
    dlg._on_picked(120, 60)  # 綠色，ROI 內占比 0
    dlg._tol_slider.setValue(255)  # 容差全開 → 全部符合
    assert dlg._roi_pct((0, 255, 0)) == 100
    dlg.deleteLater()


def test_existing_color_prefilled():
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, color_hex="#FF0000")
    assert dlg._picked == (255, 0, 0)
    assert dlg._swatch.toolTip() == "#FF0000"  # hex 退居 tooltip
    assert dlg._hex_label.text()  # 顯示白話色名
    dlg.deleteLater()


def test_apply_result_dict():
    dlg = _dialog(roi_px=None, tolerance=40, min_percent=50.0)
    dlg._on_picked(40, 60)
    dlg._apply()
    assert dlg._result["color"] == "#FF0000"
    assert dlg._result["tolerance"] == 40
    assert dlg._result["min_percent"] == 50.0
    dlg.deleteLater()


def test_snapshot_view_roi_highlight_and_loupe(qt_app):
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120})
    view = dlg._view
    view.resize(800, 600)
    view._hover_px = (10, 10)
    view._hover_widget_pos = QPoint(50, 50)
    pix = view.grab()  # 亮框＋放大鏡繪製路徑
    assert not pix.isNull()
    assert view.pixel_rgb(40, 60) == (255, 0, 0)
    dlg.deleteLater()


def test_roi_intersect_clamps_out_of_bounds():
    dlg = _dialog(roi_px={"x": 100, "y": 50, "w": 999, "h": 999})
    assert dlg._roi == QRect(100, 50, 60, 70)  # 裁進 160x120 影像範圍
    dlg.deleteLater()


def test_apply_without_pick_stays_open_with_hint():
    """沒選色按確認：不靜默關閉，改為提示先點色（qa 打磨）。"""
    dlg = _dialog()
    fired = []
    dlg.rejected.connect(lambda: fired.append(1))
    dlg._apply()
    assert dlg._result is None  # 沒產生結果
    assert not fired  # 對話框沒被關掉（沒呼叫 reject）
    assert "請先在畫面上點" in dlg._verdict.text()
    dlg.deleteLater()


def test_auto_level_without_pick_shows_hint():
    """先選「讓程式自己判斷」但還沒點色：提示先點色，不要靜默無反應。"""
    dlg = _dialog()
    auto_idx = dlg._level_combo.findData("auto")
    dlg._level_combo.setCurrentIndex(auto_idx)
    assert "請先在畫面上點" in dlg._verdict.text()
    dlg.deleteLater()


def test_point_recapture_regrabs_color_at_point():
    """單點模式重新截圖後：自動取同一座標的新顏色。"""
    dlg = _dialog(mode="point", color_hex="#FF0000")
    dlg._on_picked(10, 10)  # 選在紅色區
    assert dlg._picked == (255, 0, 0)
    dlg._point_px = (150, 60)  # 使用者之後選在右半綠色區的座標

    new_img = np.zeros((120, 160, 3), dtype=np.uint8)
    new_img[:] = (0, 255, 0)  # 新快照：全綠（BGR）
    dlg._recapture_cb = lambda: new_img
    dlg._recapture()
    assert dlg._picked == (0, 255, 0)  # 自動重取該點的新顏色（RGB）
    assert dlg._point_px == (150, 60)  # 座標不變
    assert dlg._swatch.toolTip() == "#00FF00"
    dlg.deleteLater()


def test_point_recapture_clamps_point_into_new_image():
    """新快照尺寸縮小時，單點座標夾進新影像範圍。"""
    dlg = _dialog(mode="point")
    dlg._on_picked(10, 10)
    dlg._point_px = (150, 100)
    small = np.zeros((60, 100, 3), dtype=np.uint8)  # 100x60，比原 160x120 小
    small[:] = (255, 0, 0)  # BGR 藍
    dlg._recapture_cb = lambda: small
    dlg._recapture()
    assert dlg._point_px == (99, 59)
    assert dlg._picked == (0, 0, 255)  # RGB 藍
    dlg.deleteLater()


def test_no_roi_instruction_guides_framing():
    """沒框偵測區域：說明文字改成引導先回表單框區域。"""
    dlg = _dialog(roi_px=None)
    assert "框選偵測區域" in dlg._instr_label.text()
    dlg.deleteLater()


def test_auto_pick_zero_percent_shows_reason_not_silent():
    """選了「讓程式自己判斷」但顏色 0%：要說明原因，不能靜默無反應。"""
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, tolerance=0, min_percent=50.0)
    dlg._level_combo.setCurrentIndex(dlg._level_combo.findData("auto"))
    dlg._on_picked(120, 60)  # ROI 外的綠色 → ROI 內占比 0%
    assert "幾乎沒出現" in dlg._verdict.text()
    assert dlg._need_spin.value() == 50.0  # 0% 不改門檻
    dlg.deleteLater()


def test_auto_pick_positive_percent_shows_tuned_message():
    """選了自動判斷且顏色有出現：顯示自動調校結果（不被一般判決覆寫）。"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :50] = (0, 0, 255)
    img[:, 50:] = (0, 255, 0)
    dlg = _RCP.RoiColorPickDialog(img, {"x": 0, "y": 0, "w": 100, "h": 100}, 0, "", 50.0)
    dlg._level_combo.setCurrentIndex(dlg._level_combo.findData("auto"))
    dlg._on_picked(10, 10)
    assert dlg._need_spin.value() == 37.5
    assert "37.5" in dlg._verdict.text()
    dlg.deleteLater()


def test_zero_pct_verdict_explains_cause():
    """一般模式選到 0% 顏色：判決要說「幾乎沒出現」而不是叫使用者調低門檻。"""
    dlg = _dialog(roi_px={"x": 0, "y": 0, "w": 40, "h": 120}, tolerance=0, min_percent=50.0)
    dlg._on_picked(120, 60)  # 綠色，ROI 內 0%
    assert "幾乎沒出現" in dlg._verdict.text()
    dlg.deleteLater()
