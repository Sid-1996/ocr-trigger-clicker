"""顏色偵測「單點辨識」模式：引擎、健檢、表單分流。"""

import sys
from pathlib import Path

import numpy as np
import pytest

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from conftest import make_main_loop as _make_ml  # noqa: E402

from _loader import load_sibling  # noqa: E402

_models = load_sibling("rule_models", "core/rule_models.py")
Rule = _models.Rule
Step = _models.Step
_ml_mod = load_sibling("main_loop", "core/05_main_loop.py")
StepContext = _ml_mod.StepContext
_preflight = load_sibling("rule_preflight", "core/rule_preflight.py")


def _ctx(img: np.ndarray) -> StepContext:
    return StepContext(img=img, rect={"x": 0, "y": 0, "w": img.shape[1], "h": img.shape[0]})


def _ml() -> object:
    ml = _make_ml()
    ml._chrome = lambda: (0, 0)
    ml._client_size = lambda rect: (rect["w"], rect["h"])
    return ml


def _red_frame() -> np.ndarray:
    img = np.zeros((100, 100, 3), dtype=np.uint8)  # BGR
    img[:, :] = (0, 0, 255)  # 紅
    return img


def test_point_mode_hits_matching_pixel():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    params = {
        "mode": "point",
        "color": "#FF0000",
        "tolerance": 0,
        "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
    }
    result = ml._handle_color_detect(params, _ctx(_red_frame()), rule)
    assert result.action == "continue"


def test_point_mode_misses_different_pixel():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    img = np.zeros((100, 100, 3), dtype=np.uint8)  # 黑
    params = {
        "mode": "point",
        "color": "#FF0000",
        "tolerance": 10,
        "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
    }
    result = ml._handle_color_detect(params, _ctx(img), rule)
    assert result.action != "continue"  # 走 on_fail（預設 stop）
    # 失敗日誌帶實際色值（可觀測性）
    if result.detail:
        assert "#000000" in result.detail


def test_point_mode_unset_point_zero_zero_is_invalid():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    params = {"mode": "point", "color": "#FF0000", "tolerance": 10, "point": {"x": 0, "y": 0}}
    result = ml._handle_color_detect(params, _ctx(_red_frame()), rule)
    assert result.action == "stop"
    assert result.detail == _ml_mod.T("exec_log.detail.color_point_invalid")


def test_region_mode_miss_log_carries_measured_pct():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    img = np.zeros((100, 100, 3), dtype=np.uint8)  # 黑
    params = {
        "color": "#FF0000",
        "tolerance": 0,
        "min_percent": 50,
        "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
    }
    result = ml._handle_color_detect(params, _ctx(img), rule)
    assert result.action != "continue"
    assert "0%" in (result.detail or "")


def test_point_mode_tolerance_admits_near_color():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :] = (0, 0, 230)  # 略暗的紅（BGR）
    params = {
        "mode": "point",
        "color": "#FF0000",
        "tolerance": 40,
        "point": {"x": 0.1, "y": 0.2, "roi_coord": "client"},
    }
    result = ml._handle_color_detect(params, _ctx(img), rule)
    assert result.action == "continue"


def test_point_mode_invalid_point_stops():
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    params = {"mode": "point", "color": "#FF0000", "tolerance": 10, "point": {}}
    result = ml._handle_color_detect(params, _ctx(_red_frame()), rule)
    assert result.action == "stop"
    assert result.detail == _ml_mod.T("exec_log.detail.color_point_invalid")


def test_region_mode_unchanged_without_mode_field():
    """舊任務（無 mode 欄位）維持區域語義。"""
    ml = _ml()
    rule = Rule(id="r", name="r", enabled=True, steps=[])
    params = {
        "color": "#FF0000",
        "tolerance": 0,
        "min_percent": 50,
        "roi": {"x": 0.0, "y": 0.0, "w": 0.5, "h": 1.0},
    }
    result = ml._handle_color_detect(params, _ctx(_red_frame()), rule)
    assert result.action == "continue"


def _preflight_codes(rule):
    return {issue["key"] for issue in _preflight.rule_preflight(rule).issues}


def test_preflight_rejects_point_without_coords():
    rule = Rule(
        id="r",
        name="r",
        enabled=True,
        steps=[Step(type="color_detect", params={"mode": "point", "color": "#FF0000"})],
    )
    assert "invalid_color_detect" in _preflight_codes(rule)


def test_preflight_accepts_valid_point():
    rule = Rule(
        id="r",
        name="r",
        enabled=True,
        steps=[
            Step(
                type="color_detect",
                params={
                    "mode": "point",
                    "color": "#FF0000",
                    "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
                },
            )
        ],
    )
    assert "invalid_color_detect" not in _preflight_codes(rule)


def test_preflight_rejects_unset_zero_zero_point():
    rule = Rule(
        id="r",
        name="r",
        enabled=True,
        steps=[
            Step(
                type="color_detect",
                params={"mode": "point", "color": "#FF0000", "point": {"x": 0, "y": 0}},
            )
        ],
    )
    assert "invalid_color_detect" in _preflight_codes(rule)


# ── GUI 分流 ─────────────────────────────────────────────────────────────

import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # noqa: E402

from PyQt6.QtCore import QPoint, QRect  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_step_forms = load_sibling("step_forms", "gui/step_forms.py")
_roi_color_pick = load_sibling("roi_color_pick", "gui/19_roi_color_pick.py")
_StepListWidget = load_sibling("gui_main", "gui/06_gui_main.py")._StepListWidget


def _form(params: dict | None = None):
    step = Step(type="color_detect", params=params or {"color": "#FF0000"})
    lst = _StepListWidget()
    form = _step_forms._ColorDetectStepForm(lst, step, 0, None)
    return lst, form, step


def test_form_region_mode_shows_level_hides_tuning():
    _lst, form, _step = _form()
    assert form._mode == "region"
    assert not form._roi_row.isHidden()
    assert not form._level_combo.isHidden()
    assert form._tuning_box.isHidden()  # 微調預設收合
    assert form._point_label.isHidden()


def test_form_level_combo_writes_percent():
    _lst, form, step = _form({"color": "#FF0000"})
    form._level_combo.setCurrentIndex(form._level_combo.findData(90.0))
    assert step.params["min_percent"] == 90.0
    assert step.params["mode"] == "region"


def test_form_manual_hex_edit_saves_on_editing_finished():
    """手動輸入色碼：editingFinished 後存進 params 並刷新摘要（qa 打磨）。"""
    lst, form, step = _form({"color": "#FF0000"})
    form._color_edit.setText("#34C759")
    form._color_edit.editingFinished.emit()
    assert step.params["color"] == "#34C759"


def test_form_no_palette_button_in_main_row():
    """主列只留「從畫面選色」：調色盤入口收斂到色塊點擊（qa 打磨）。"""
    _lst, form, _step = _form({"color": "#FF0000"})
    assert not hasattr(form, "_pick_btn")


def test_form_point_mode_hides_roi_and_level():
    _lst, form, _step = _form({"mode": "point", "color": "#FF0000", "point": {"x": 0.25, "y": 0.5}})
    assert form._mode == "point"
    assert form._roi_row.isHidden()
    assert form._level_combo.isHidden()
    assert form._tuning_box.isHidden()
    assert not form._point_label.isHidden()
    assert "25.0%" in form._point_label.text()


def test_form_save_roundtrip_both_params():
    _lst, form, step = _form({"color": "#FF0000"})
    form._mode_combo.setCurrentIndex(form._mode_combo.findData("point"))
    form._point = {"x": 0.3, "y": 0.4, "roi_coord": "client"}
    form.save()
    assert step.params["mode"] == "point"
    assert step.params["point"]["x"] == 0.3
    # 切回區域模式，mode 與 roi 都保留
    form._mode_combo.setCurrentIndex(form._mode_combo.findData("region"))
    form.save()
    assert step.params["mode"] == "region"
    assert "roi" in step.params


def test_form_point_to_ratio_uses_client_mapping():
    _lst, form, _step = _form({"color": "#FF0000"})
    _step_mod = _step_forms
    _orig = _step_mod.get_client_rect_for_image
    _step_mod.get_client_rect_for_image = lambda *a, **k: (10, 20, 80, 40)
    try:
        pt = form._point_to_ratio("win", 50, 60, 100, 100)
    finally:
        _step_mod.get_client_rect_for_image = _orig
    assert pt["roi_coord"] == "client"
    assert pt["x"] == pytest.approx((50 - 10) / 80)
    assert pt["y"] == pytest.approx((60 - 20) / 40)


def test_dialog_point_mode_returns_point_px():
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :] = (0, 0, 255)  # BGR 紅
    dlg = _roi_color_pick.RoiColorPickDialog(img, None, tolerance=10, mode="point")
    dlg._on_picked(40, 60)
    dlg._apply()
    assert dlg._result["color"] == "#FF0000"
    assert dlg._result["point_px"] == (40, 60)
    assert "min_percent" not in dlg._result
    dlg.deleteLater()


def test_dialog_region_zoom_click_maps_to_image_coords():
    # ROI 佔左上 1/4：檢視只顯示 ROI，點擊應對回原圖座標
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :] = (0, 0, 255)
    dlg = _roi_color_pick.RoiColorPickDialog(
        img, {"x": 0, "y": 0, "w": 50, "h": 50}, tolerance=0, mode="region"
    )
    assert dlg._view._view == QRect(0, 0, 50, 50)  # 放大顯示 ROI
    dlg._view.resize(400, 400)
    fit = dlg._view._fit_rect()
    # 點檢視中央 → 原圖 (25,25)
    center = QPoint(fit.center().x(), fit.center().y())
    got = []
    dlg._view.color_picked.connect(lambda x, y: got.append((x, y)))
    from PyQt6.QtCore import QEvent, QPointF, Qt  # noqa: E402
    from PyQt6.QtGui import QMouseEvent  # noqa: E402

    evt = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(center),
        QPointF(center),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dlg._view.mousePressEvent(evt)
    # int 截斷允許 ±1px
    assert abs(got[0][0] - 25) <= 1 and abs(got[0][1] - 25) <= 1
    dlg.deleteLater()


def test_add_color_step_replaces_empty_default_detect(
    real_mainwindow, write_task, make_step, make_rule
):
    """新增規則自帶的空白「偵測文字」步驟：加顏色偵測時直接換掉，不用手動刪。"""
    win = real_mainwindow
    write_task("t1", [make_rule("r0", "規則零", [make_step("detect", text="")])])
    win._on_task_changed("t1")
    win._add_step("color_detect")
    types = [s.type for s in win._rules[0].steps]
    assert types == ["color_detect"], f"空白偵測文字應被顏色偵測取代，實際 {types}"


def test_add_color_step_keeps_filled_detect(real_mainwindow, write_task, make_step, make_rule):
    """已填文字的偵測文字步驟不可被顏色偵測取代（只換空白的）。"""
    win = real_mainwindow
    write_task("t1", [make_rule("r0", "規則零", [make_step("detect", text="確認")])])
    win._on_task_changed("t1")
    win._add_step("color_detect")
    types = [s.type for s in win._rules[0].steps]
    assert types == ["detect", "color_detect"]
