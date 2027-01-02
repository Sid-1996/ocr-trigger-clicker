"""顏色偵測反向條件（expect=absent）：顏色不足／消失才通過，以及 on_fail 編輯器。"""

import os
import sys
from pathlib import Path

import numpy as np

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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_step_forms = load_sibling("step_forms", "gui/step_forms.py")
_roi_color_pick = load_sibling("roi_color_pick", "gui/19_roi_color_pick.py")
_gui_main = load_sibling("gui_main", "gui/06_gui_main.py")
_StepListWidget = _gui_main._StepListWidget


def _ml():
    ml = _make_ml()
    ml._chrome = lambda: (0, 0)
    ml._client_size = lambda rect: (rect["w"], rect["h"])
    return ml


def _ctx(img: np.ndarray) -> StepContext:
    return StepContext(img=img, rect={"x": 0, "y": 0, "w": img.shape[1], "h": img.shape[0]})


def _half_red() -> np.ndarray:
    """100x100 BGR：左半紅（50%）、右半黑。"""
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :50] = (0, 0, 255)
    return img


def _rule() -> Rule:
    return Rule(id="r", name="r", enabled=True, steps=[])


# ── 引擎：反向條件 ──────────────────────────────────────────────────────


def test_region_absent_passes_when_color_below_threshold():
    ml = _ml()
    params = {
        "color": "#FF0000",
        "tolerance": 0,
        "min_percent": 60,
        "expect": "absent",
        "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
    }
    # 紅色只有 50% < 60 → 反向條件成立 → 通過
    assert ml._handle_color_detect(params, _ctx(_half_red()), _rule()).action == "continue"


def test_region_absent_fails_when_color_still_high():
    ml = _ml()
    params = {
        "color": "#FF0000",
        "tolerance": 0,
        "min_percent": 40,
        "expect": "absent",
        "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
    }
    res = ml._handle_color_detect(params, _ctx(_half_red()), _rule())
    assert res.action != "continue"  # 紅色 50% ≥ 40 → 條件未成立，走 on_fail
    assert "50%" in (res.detail or "")


def test_point_absent_passes_when_pixel_differs():
    ml = _ml()
    img = np.zeros((100, 100, 3), dtype=np.uint8)  # 全黑
    params = {
        "mode": "point",
        "color": "#FF0000",
        "tolerance": 10,
        "expect": "absent",
        "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
    }
    assert ml._handle_color_detect(params, _ctx(img), _rule()).action == "continue"


def test_point_absent_fails_when_pixel_matches():
    ml = _ml()
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :] = (0, 0, 255)  # 全紅
    params = {
        "mode": "point",
        "color": "#FF0000",
        "tolerance": 10,
        "expect": "absent",
        "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
    }
    res = ml._handle_color_detect(params, _ctx(img), _rule())
    assert res.action != "continue"
    assert "#FF0000" in (res.detail or "")


def test_region_absent_with_on_fail_notify_fires_when_color_high():
    """正向 + on_fail notify：顏色不足時走通知（使用者「低於 35% 提醒」的單步做法）。"""
    ml = _ml()
    warnings = []
    ml.on_warning = warnings.append
    params = {
        "color": "#FF0000",
        "tolerance": 0,
        "min_percent": 60,
        "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
        "on_fail": {"action": "notify", "message": "體力低了", "stop_groups": []},
    }
    res = ml._handle_color_detect(params, _ctx(_half_red()), _rule())
    assert res.action == "stop"
    assert any("體力低了" in w for w in warnings)


def test_absent_rule_notifies_when_color_drops_and_rearms(monkeypatch):
    """使用者情境：滿體力顏色抓到了，體力掉到界線以下才通知；回到滿再掉下來再通知一次。"""
    monkeypatch.setattr(_ml_mod, "log_main", lambda *a, **k: None)
    ml = _ml()
    ml._thread = None
    ml._loop = lambda: None
    notes: list[str] = []
    ml.on_warning = notes.append
    rule = Rule(
        id="stamina",
        name="體力提醒",
        enabled=True,
        steps=[
            Step(
                type="color_detect",
                params={
                    "color": "#FF0000",
                    "tolerance": 0,
                    "min_percent": 60,
                    "expect": "absent",
                    "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
                },
            ),
            Step(type="notify", params={"message": "體力低了"}),
        ],
    )
    high = np.zeros((100, 100, 3), dtype=np.uint8)
    high[:, :] = (0, 0, 255)  # 紅色 100%（體力滿）
    low = np.zeros((100, 100, 3), dtype=np.uint8)  # 紅色 0%（體力低）
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}

    ml._run_rule(rule, high, rect)
    assert notes == [], "顏色還很多時不可觸發"
    ml._run_rule(rule, low, rect)
    assert notes == ["體力低了"], "顏色掉到界線以下要通知一次"
    ml._run_rule(rule, low, rect)
    assert notes == ["體力低了"], "持續偏低不可重複通知"
    ml._run_rule(rule, high, rect)  # 回到滿 → 重新武裝
    ml._run_rule(rule, low, rect)
    assert notes == ["體力低了", "體力低了"], "重新武裝後再次掉下來要再通知"


# ── 健檢 ────────────────────────────────────────────────────────────────


def _preflight_codes(rule):
    return {issue["key"] for issue in _preflight.rule_preflight(rule).issues}


def test_preflight_rejects_unknown_expect():
    rule = Rule(
        id="r",
        name="r",
        enabled=True,
        steps=[Step(type="color_detect", params={"color": "#FF0000", "expect": "maybe"})],
    )
    assert "invalid_color_detect" in _preflight_codes(rule)


def test_preflight_accepts_absent_expect():
    rule = Rule(
        id="r",
        name="r",
        enabled=True,
        steps=[Step(type="color_detect", params={"color": "#FF0000", "expect": "absent"})],
    )
    assert "invalid_color_detect" not in _preflight_codes(rule)


# ── 摘要文字 ────────────────────────────────────────────────────────────


def test_summary_region_absent_shows_limit():
    step = Step(
        type="color_detect",
        params={
            "color": "#51D66D",
            "expect": "absent",
            "min_percent": 35,
            "roi": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1},
        },
    )
    text = _gui_main._step_summary(step)
    assert "35%" in text
    assert "少於" in text


def test_summary_point_absent_mentions_differs():
    step = Step(
        type="color_detect",
        params={
            "mode": "point",
            "color": "#51D66D",
            "expect": "absent",
            "point": {"x": 0.5, "y": 0.5, "roi_coord": "client"},
        },
    )
    text = _gui_main._step_summary(step)
    assert "顏色不符" in text


# ── 表單 ────────────────────────────────────────────────────────────────


def _form(params: dict | None = None, step_count: int = 0):
    step = Step(type="color_detect", params=params or {"color": "#FF0000"})
    lst = _StepListWidget()
    form = _step_forms._ColorDetectStepForm(lst, step, 0, None, step_count=step_count)
    return lst, form, step


def test_form_expect_defaults_to_present():
    _lst, form, _step = _form({"color": "#FF0000"})
    assert form._expect == "present"
    assert form._expect_combo.currentData() == "present"


def test_form_expect_combo_writes_absent_and_relabels_levels():
    _lst, form, step = _form({"color": "#FF0000"})
    before = form._level_combo.itemText(0)
    form._expect_combo.setCurrentIndex(form._expect_combo.findData("absent"))
    assert step.params["expect"] == "absent"
    assert form._level_combo.itemText(0) != before  # 程度選項文字換成「少到什麼程度」
    assert "<15%" in form._level_combo.itemText(0)


def test_form_expect_roundtrip_save():
    _lst, form, step = _form({"color": "#FF0000", "expect": "absent"})
    assert form._expect == "absent"
    form.save()
    assert step.params["expect"] == "absent"


def test_form_on_fail_defaults_to_stop_and_is_saved():
    _lst, form, step = _form({"color": "#FF0000"})
    assert form._on_fail_editor._container.isHidden()  # 預設收合
    form.save()
    assert step.params["on_fail"] == "stop"


def test_form_on_fail_notify_saves_message_and_groups():
    _lst, form, step = _form({"color": "#FF0000"})
    ed = form._on_fail_editor
    ed._action.setCurrentIndex(ed._action.findData("notify"))
    ed._notify_msg.setText("體力低於 35% 了")
    form.save()
    of = step.params["on_fail"]
    assert of["action"] == "notify"
    assert of["message"] == "體力低於 35% 了"
    assert isinstance(of["stop_groups"], list)


def test_form_on_fail_preserves_existing_skip():
    _lst, form, step = _form(
        {"color": "#FF0000", "on_fail": {"action": "skip", "skip_to": 2, "fail_duration_sec": 0.5}},
        step_count=4,
    )
    ed = form._on_fail_editor
    assert ed._action.currentData() == "skip"
    form.save()
    of = step.params["on_fail"]
    assert of["action"] == "skip"
    assert of["skip_to"] == 2
    assert of["fail_duration_sec"] == 0.5


# ── 選色對話框：反向判決 ────────────────────────────────────────────────


def _snapshot(half_red_half_green: bool = True) -> np.ndarray:
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    img[:, :80] = (0, 0, 255)  # 左半紅（BGR）
    if half_red_half_green:
        img[:, 80:] = (0, 255, 0)
    return img


def test_dialog_absent_idle_when_color_still_high():
    dlg = _roi_color_pick.RoiColorPickDialog(
        _snapshot(),
        {"x": 0, "y": 0, "w": 40, "h": 120},
        tolerance=0,
        min_percent=50.0,
        expect="absent",
    )
    dlg._on_picked(10, 10)  # ROI 內全紅 100% ≥ 50 → 還不會觸發
    assert "還不會觸發" in dlg._verdict.text()
    dlg.deleteLater()


def test_dialog_absent_hit_when_color_below_limit():
    dlg = _roi_color_pick.RoiColorPickDialog(
        _snapshot(),
        {"x": 0, "y": 0, "w": 40, "h": 120},
        tolerance=0,
        min_percent=50.0,
        expect="absent",
    )
    dlg._on_picked(120, 60)  # ROI 外綠色 → ROI 內 0% < 50 → 會觸發
    assert "符合觸發條件" in dlg._verdict.text()
    dlg.deleteLater()


def test_dialog_absent_auto_tune_sets_limit_below_measured():
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :50] = (0, 0, 255)
    img[:, 50:] = (0, 255, 0)
    dlg = _roi_color_pick.RoiColorPickDialog(
        img, {"x": 0, "y": 0, "w": 100, "h": 100}, 0, "", 50.0, expect="absent"
    )
    dlg._on_picked(10, 10)  # 紅色 50%
    dlg._auto_tune()
    assert dlg._need_spin.value() == 37.5
    assert "37.5" in dlg._verdict.text()
    dlg.deleteLater()


def test_dialog_absent_level_labels_inverted():
    dlg = _roi_color_pick.RoiColorPickDialog(_snapshot(), None, expect="absent")
    texts = [dlg._level_combo.itemText(i) for i in range(dlg._level_combo.count())]
    assert any("少於一半" in t for t in texts)
    dlg.deleteLater()


# ── 門檻單一入口（白話程度下拉＝唯一設定，自訂才出現數字框） ──────────────


def test_form_custom_threshold_selects_custom_option_with_real_number():
    _lst, form, _step = _form({"color": "#FF0000", "min_percent": 35})
    assert form._level_combo.currentData() == "custom"
    assert "35%" in form._level_combo.itemText(3)
    assert not form._min_percent.isHidden()  # 自訂才顯示數字框


def test_form_preset_threshold_hides_custom_spin():
    _lst, form, _step = _form({"color": "#FF0000", "min_percent": 55})
    assert form._level_combo.currentData() == 55.0
    assert form._min_percent.isHidden()


def test_form_custom_spin_edit_updates_combo_and_saves():
    _lst, form, step = _form({"color": "#FF0000", "min_percent": 35})
    form._min_percent.setValue(42.5)
    form._min_percent.editingFinished.emit()
    assert step.params["min_percent"] == 42.5
    assert form._level_combo.currentData() == "custom"
    assert "42.5%" in form._level_combo.itemText(3)


def test_form_custom_spin_snaps_back_to_preset_when_value_matches():
    _lst, form, _step = _form({"color": "#FF0000", "min_percent": 35})
    form._min_percent.setValue(90.0)
    form._min_percent.editingFinished.emit()
    assert form._level_combo.currentData() == 90.0
    assert form._min_percent.isHidden()


def test_form_tolerance_edit_saves_immediately():
    _lst, form, step = _form({"color": "#FF0000", "tolerance": 40})
    form._tolerance.setValue(100)
    form._tolerance.editingFinished.emit()
    assert step.params["tolerance"] == 100


def test_summary_present_uses_real_number():
    step = Step(
        type="color_detect",
        params={
            "color": "#51D66D",
            "min_percent": 35,
            "roi": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1},
        },
    )
    text = _gui_main._step_summary(step)
    assert "35%" in text


def test_dialog_custom_threshold_selected_and_shows_number():
    dlg = _roi_color_pick.RoiColorPickDialog(_snapshot(), None, min_percent=35.0)
    assert dlg._level_combo.currentData() == "custom"
    assert "35%" in dlg._level_combo.itemText(4)
    assert not dlg._need_spin.isHidden()
    dlg.deleteLater()


def test_dialog_auto_tune_syncs_combo_to_custom_value():
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    img[:, :50] = (0, 0, 255)
    img[:, 50:] = (0, 255, 0)
    dlg = _roi_color_pick.RoiColorPickDialog(img, {"x": 0, "y": 0, "w": 100, "h": 100}, 0, "", 50.0)
    dlg._level_combo.setCurrentIndex(dlg._level_combo.findData("auto"))
    dlg._on_picked(10, 10)  # 紅色 50% → 自動配 37.5%
    assert dlg._need_spin.value() == 37.5
    assert dlg._level_combo.currentData() == "custom"
    assert "37.5" in dlg._level_combo.itemText(4)
    dlg.deleteLater()
