"""自動展開進階設定：開關、展開層級、手動收合、切換步驟、設定持久化。

層級依實際 UI 結構對應（gui/06_gui_main.py）：
  1 = 表單進階區（_adv_container）
  2 = 失敗處理子分類（_on_fail_container）
  3 = 驗證設定（_VerifyWidget._container）
  all = 再加上驗證進階（_VerifyWidget._vf_adv_container）

展開只調整呈現；測試同時鎖住「不改 step.params、不發 steps_changed」。
"""

import copy
import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from _loader import load_sibling  # noqa: E402

_gui = load_sibling("gui_main", "gui/06_gui_main.py")
Step = _gui.Step
RuleConfigController = _gui.RuleConfigController


@pytest.fixture(scope="module")
def qapp():
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def step_list(qapp):
    lst = _gui._StepListWidget()
    lst.set_rules_provider(lambda: [])
    lst.set_groups_provider(lambda: [])
    lst.set_rule_id("r1")
    yield lst
    lst.deleteLater()
    qapp.processEvents()


def _policy(lst, enabled: bool, depth: str = "1"):
    lst.set_expand_policy_provider(lambda: (enabled, depth))


def _form(lst, step_type: str, params=None):
    return lst._build_form(0, Step(type=step_type, params=dict(params or {})))


_VERIFY = {
    "type": "detect",
    "text": "戰鬥",
    "preset": "medium",
    "expect": "present",
    "timeout_ms": 5000,
    "poll_interval_ms": 300,
    "delay_before_ms": 0,
    "retries": 1,
    "retry_delay_ms": 500,
    "match_mode": "fuzzy",
    "fuzzy_threshold": 0.8,
    "roi": {"x": 0, "y": 0, "w": 0, "h": 0},
    "on_fail": {"action": "advance"},
}


def _click_params(with_verify=True):
    p = {"target": "custom", "x": 0.25, "y": 0.5}
    if with_verify:
        p["verify"] = copy.deepcopy(_VERIFY)
    return p


# ── 1. 關閉時維持既有行為 ─────────────────────────────────────────────────


def test_off_keeps_legacy_collapsed_behavior(step_list, qapp):
    _policy(step_list, False)
    cases = [
        ("match_image", {}, ("_adv_container", "_on_fail_container")),
        ("detect", {"text": "X"}, ("_on_fail_container",)),
        ("click", _click_params(), ("_adv_container",)),
    ]
    for step_type, params, containers in cases:
        form = _form(step_list, step_type, params)
        try:
            step_list._expand_advanced(form)
            for name in containers:
                assert getattr(form, name).isHidden(), f"{step_type}.{name} 應維持收合"
            if hasattr(form, "_verify"):
                assert form._verify._verify_expanded is False
                assert form._verify._container.isHidden()
        finally:
            form.deleteLater()
            qapp.processEvents()


def test_off_keeps_legacy_compare_advanced_expanded(step_list, qapp):
    """Compare 既有行為：_on_fail_container 是 _adv_container 的別名，開表單即展開。"""
    _policy(step_list, False)
    form = _form(step_list, "compare", {})
    try:
        step_list._expand_advanced(form)
        assert form._on_fail_container is form._adv_container
        assert not form._adv_container.isHidden()
    finally:
        form.deleteLater()
        qapp.processEvents()


# ── 2~4. 展開層級 ──────────────────────────────────────────────────────────


def test_level1_expands_main_advanced_only(step_list, qapp):
    _policy(step_list, True, "1")
    for step_type, params in (("match_image", {}), ("click", _click_params()), ("compare", {})):
        form = _form(step_list, step_type, params)
        try:
            step_list._expand_advanced(form)
            assert not form._adv_container.isHidden(), f"{step_type} 進階區應展開"
            assert getattr(form, "_adv_expanded", True) is True
            of = getattr(form, "_on_fail_container", None)
            if of is not None and of is not form._adv_container:
                assert of.isHidden(), "第 1 層不應展開失敗處理"
            if hasattr(form, "_verify"):
                assert form._verify._container.isHidden()
        finally:
            form.deleteLater()
            qapp.processEvents()


def test_level2_expands_failure_handling(step_list, qapp):
    _policy(step_list, True, "2")
    form = _form(step_list, "match_image", {})
    try:
        step_list._expand_advanced(form)
        assert not form._adv_container.isHidden()
        assert not form._on_fail_container.isHidden()
    finally:
        form.deleteLater()
        qapp.processEvents()

    detect = _form(step_list, "detect", {"text": "X"})
    try:
        step_list._expand_advanced(detect)
        assert not detect._on_fail_container.isHidden(), "detect 的失敗處理應展開"
        assert "▼" in detect._toggle_btn.text()
    finally:
        detect.deleteLater()
        qapp.processEvents()


def test_level3_expands_step_verification(step_list, qapp):
    _policy(step_list, True, "3")
    step = Step(type="click", params=_click_params())
    form = step_list._build_form(0, step)
    try:
        step_list._expand_advanced(form)
        verify = form._verify
        assert verify._verify_expanded is True
        assert not verify._container.isHidden()
        assert verify._vf_adv_container.isHidden(), "第 3 層不應展開驗證進階"
    finally:
        form.deleteLater()
        qapp.processEvents()


def test_level3_does_not_enable_verification_or_mutate_data(step_list, qapp):
    _policy(step_list, True, "3")
    step = Step(type="click", params=_click_params(with_verify=False))
    form = step_list._build_form(0, step)
    try:
        before = copy.deepcopy(step.params)
        step_list._expand_advanced(form)
        assert "verify" not in step.params
        assert step.params == before
        assert form._verify._enable.isChecked() is False
        assert form._verify._container.isHidden()
    finally:
        form.deleteLater()
        qapp.processEvents()


def test_all_expands_verification_advanced(step_list, qapp):
    _policy(step_list, True, "all")
    step = Step(type="click", params=_click_params())
    form = step_list._build_form(0, step)
    try:
        step_list._expand_advanced(form)
        verify = form._verify
        assert verify._vf_adv_expanded is True
        assert not verify._vf_adv_container.isHidden()
        assert "▼" in verify._vf_adv_btn.text()
    finally:
        form.deleteLater()
        qapp.processEvents()


def test_unknown_depth_falls_back_to_no_expansion(step_list, qapp):
    _policy(step_list, True, "typo")
    form = _form(step_list, "match_image", {})
    try:
        step_list._expand_advanced(form)
        assert form._adv_container.isHidden()
        assert form._on_fail_container.isHidden()
    finally:
        form.deleteLater()
        qapp.processEvents()


# ── 5. 自動展開後仍可手動收合，且無副作用 ──────────────────────────────────


def test_manual_collapse_after_auto_expand_has_no_side_effects(step_list, qapp):
    _policy(step_list, True, "all")
    step = Step(type="click", params=_click_params())
    form = step_list._build_form(0, step)
    emitted = []
    step_list.steps_changed.connect(lambda: emitted.append(True))
    try:
        step_list._expand_advanced(form)
        before = copy.deepcopy(step.params)
        form._toggle_advanced()
        form._verify._toggle_verify()
        form._verify._toggle_vf_adv()
        assert form._adv_expanded is False
        assert form._adv_container.isHidden()
        assert form._verify._verify_expanded is False
        assert form._verify._vf_adv_expanded is False
        assert step.params == before, "展開/收合不得改寫步驟資料"
        assert emitted == [], "展開/收合不得觸發 steps_changed"
    finally:
        form.deleteLater()
        qapp.processEvents()


# ── 6. 切換步驟重新套用展開規則 ────────────────────────────────────────────


def test_switching_steps_reapplies_policy(step_list, qapp):
    steps = [
        Step(type="match_image", params={}),
        Step(type="detect", params={"text": "X"}),
    ]
    assert step_list.set_steps(steps)
    _policy(step_list, True, "2")

    step_list._toggle_expand(0)
    assert step_list._expanded_idx == 0
    assert not step_list._expanded_form._adv_container.isHidden()
    assert not step_list._expanded_form._on_fail_container.isHidden()

    step_list._toggle_expand(1)
    assert step_list._expanded_idx == 1
    assert not step_list._expanded_form._on_fail_container.isHidden()
    assert "▼" in step_list._expanded_form._toggle_btn.text()


# ── 7. 不同步驟類型不展開異常 ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "step_type,params",
    [
        ("wait", {"ms": 500}),
        ("notify", {"message": "hi"}),
        ("jump", {"rule_id": "r2"}),
        ("drag", {}),
        ("scroll", {}),
        ("key", {"key": "a"}),
        ("sum", {}),
    ],
)
def test_all_level_is_safe_for_every_step_type(step_list, qapp, step_type, params):
    _policy(step_list, True, "all")
    form = _form(step_list, step_type, params)
    try:
        step_list._expand_advanced(form)  # 不得拋例外
        if hasattr(form, "_verify"):
            assert form._verify._verify_expanded is False  # 未啟用驗證
    finally:
        form.deleteLater()
        qapp.processEvents()


# ── 8. 設定持久化 ──────────────────────────────────────────────────────────


def test_settings_persist_across_controller_instances(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"language": "zh_TW"}), encoding="utf-8")
    win = SimpleNamespace(_config_path=str(path))

    ctrl = RuleConfigController()
    assert ctrl.get_setting(win, "auto_expand_advanced", False) is False
    assert ctrl.get_setting(win, "auto_expand_depth", "1") == "1"

    assert ctrl.set_setting(win, "auto_expand_advanced", True)
    assert ctrl.set_setting(win, "auto_expand_depth", "all")

    # 新實例＝重啟後重新讀檔
    fresh = RuleConfigController()
    assert fresh.get_setting(win, "auto_expand_advanced", False) is True
    assert fresh.get_setting(win, "auto_expand_depth", "1") == "all"
    assert json.loads(path.read_text(encoding="utf-8"))["auto_expand_depth"] == "all"


def test_settings_dialog_saves_new_keys(real_mainwindow):
    win = real_mainwindow
    dlg = _gui.SettingsDialog(win)
    try:
        assert dlg._auto_expand.isChecked() is False
        assert dlg._auto_expand_depth.currentData() == "1"
        assert dlg._auto_expand_depth.isEnabled() is False
        dlg._auto_expand.setChecked(True)
        assert dlg._auto_expand_depth.isEnabled() is True
        dlg._auto_expand_depth.setCurrentIndex(3)
        dlg._on_accept()
    finally:
        dlg.deleteLater()

    ctrl = RuleConfigController()
    assert ctrl.get_setting(win, "auto_expand_advanced", False) is True
    assert ctrl.get_setting(win, "auto_expand_depth", "1") == "all"


def test_main_window_wires_expand_policy_from_config(real_mainwindow):
    win = real_mainwindow
    ctrl = RuleConfigController()
    assert ctrl.set_setting(win, "auto_expand_advanced", True)
    assert ctrl.set_setting(win, "auto_expand_depth", "2")
    win._rule_config_ctrl.reset_cache()

    # 直接走 MainWindow 裝在 _step_list 上的 provider（真實呼叫鏈）
    step_list = win._step_list
    assert step_list._expand_policy_provider is not None
    assert step_list._expand_policy_provider() == (True, "2")
