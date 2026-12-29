import json
import logging
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from conftest import make_main_loop as _make_ml  # noqa: E402

from _loader import load_sibling  # noqa: E402

# 正式產品路徑的 Rule/Step class object（load_sibling 的共用 rule_models 模組實例）。
# Preflight 與 fingerprint 都以這個 class object 判定；測試必須用同一份建構，
# 否則規則會被判 invalid_step、fingerprint 回 None。
_models = load_sibling("rule_models", "core/rule_models.py")
Rule = _models.Rule
RuleGroup = _models.RuleGroup
Step = _models.Step

_tmpl = load_sibling("template_matching", "core/11_template_matching.py")
img_to_b64 = _tmpl.img_to_b64


# Import the MainLoop module using _loader (module name starts with digit)
_ml_mod = load_sibling("main_loop", "core/05_main_loop.py")
StepContext = _ml_mod.StepContext
StepResult = _ml_mod.StepResult


# ── StepResult / StepContext ──


def test_step_result():
    sr = StepResult("continue")
    assert sr.action == "continue"
    assert sr.step_index == -1
    sr2 = StepResult("stop")
    assert sr2.action == "stop"
    sr3 = StepResult("jump_step", step_index=4)
    assert sr3.action == "jump_step"
    assert sr3.step_index == 4


def test_step_context():
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    assert ctx.matched_text is None
    _ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
    ocr = _ocr.OcrResult(text="test", x=0, y=0, w=10, h=10, confidence=0.9)
    ctx.matched_text = ocr
    assert ctx.matched_text.text == "test"


# ── _to_screen_coords ──


def test_to_screen_coords():
    ml = _make_ml()
    sx, sy = ml._to_screen_coords({"x": 100, "y": 200, "w": 800, "h": 600}, 50, 60)
    assert sx == 150 and sy == 260


# ── resolve_drag_end (Drag 終點) ──


def _noop_resolve(_px, _py, _roi):
    return (_px, _py)


def test_resolve_drag_end_unset_rejected():
    """終點未設定時必須報錯，不得退回舊版 start + dx/dy 推算。"""
    p = {"end_x": None, "end_y": None, "dx": 30, "dy": 40}
    with pytest.raises(ValueError):
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)


def test_resolve_drag_end_zero_end_is_valid():
    p = {"end_x": 0, "end_y": 0, "dx": 30, "dy": 40}
    assert _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve) == (0, 0)


def test_resolve_drag_end_picked_end_wins():
    p = {"end_x": 0.5, "end_y": 0.8, "dx": 30, "dy": 40}
    assert _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve) == (0.5, 0.8)


def test_resolve_drag_end_incomplete_rejected():
    p = {"end_x": 0.5, "end_y": None, "dx": 30, "dy": 40}
    try:
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)
        raise AssertionError("incomplete drag end must raise")
    except ValueError:
        pass


def test_resolve_drag_end_invalid_nan_rejected():
    p = {"end_x": float("nan"), "end_y": 0.8, "dx": 30, "dy": 40}
    try:
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)
        raise AssertionError("nan drag end must raise")
    except ValueError:
        pass


def test_resolve_drag_end_huge_int_rejected():
    p = {"end_x": 10**400, "end_y": 10**400, "dx": 30, "dy": 40}
    try:
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)
        raise AssertionError("huge drag end must raise")
    except ValueError:
        pass


def test_resolve_drag_end_bool_rejected():
    p = {"end_x": True, "end_y": False, "dx": 30, "dy": 40}
    try:
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)
        raise AssertionError("bool drag end must raise")
    except ValueError:
        pass


def test_resolve_drag_end_infinity_rejected():
    p = {"end_x": float("inf"), "end_y": float("inf"), "dx": 30, "dy": 40}
    try:
        _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve)
        raise AssertionError("inf drag end must raise")
    except ValueError:
        pass


def test_resolve_drag_end_normal_int_float_accepted():
    p = {"end_x": 3, "end_y": 4, "dx": 30, "dy": 40}
    assert _ml_mod.resolve_drag_end(p, (100, 200), _noop_resolve) == (3, 4)


# ── 終點座標系（end_roi_coord）與實際像素落點 ──
#
# 實機案例：1920×1080 視窗、client 1912×1041、chrome offset (4,31)。
# 拾取器回傳 client 比例，若被當成全視窗比例解讀，垂直會偏 12px。


def _ml_with_chrome():
    ml = _make_ml()
    ml._frame_chrome = (4, 31)
    ml._frame_client_size = (1912, 1041)
    return ml


def _resolve_with_ml(ml, params, start=(0, 0), size=(1920, 1080)):
    rect = {"x": 0, "y": 0, "w": size[0], "h": size[1]}
    return _ml_mod.resolve_drag_end(
        params, start, lambda px, py, roi: ml._resolve_point(px, py, rect, roi)
    )


def test_picked_end_uses_client_space():
    """client 中心拾取必須落在 client 中心，而不是全視窗中心。"""
    ml = _ml_with_chrome()
    params = {"end_x": 0.5, "end_y": 0.5, "end_roi_coord": "client"}
    assert _resolve_with_ml(ml, params) == (960, 551)


def test_end_without_marker_keeps_legacy_space():
    """舊資料（無 end_roi_coord）沿用 roi_coord；無起點 roi_coord 時是全視窗比例。"""
    ml = _ml_with_chrome()
    params = {"end_x": 0.5, "end_y": 0.5}
    assert _resolve_with_ml(ml, params) == (960, 540)


def test_end_roi_coord_overrides_start_space():
    ml = _ml_with_chrome()
    params = {"end_x": 0.5, "end_y": 0.5, "end_roi_coord": "window", "roi_coord": "client"}
    assert _resolve_with_ml(ml, params) == (960, 540)


def test_client_end_corners_map_to_client_bounds():
    ml = _ml_with_chrome()
    assert _resolve_with_ml(ml, {"end_x": 0.0, "end_y": 0.0, "end_roi_coord": "client"}) == (
        4,
        31,
    )
    assert _resolve_with_ml(ml, {"end_x": 1.0, "end_y": 1.0, "end_roi_coord": "client"}) == (
        4 + 1912,
        31 + 1041,
    )


def test_borderless_window_client_and_window_space_agree():
    ml = _make_ml()
    ml._frame_chrome = (0, 0)
    ml._frame_client_size = (1920, 1080)
    params = {"end_x": 0.5, "end_y": 0.5, "end_roi_coord": "client"}
    assert _resolve_with_ml(ml, params) == (960, 540)


def test_picking_end_does_not_change_start_space():
    """起點 text_center 沒有 roi_coord；設定端點後起點解析必須完全不變。"""
    ml = _ml_with_chrome()
    start_params = {"target": "text_center", "x": 0.2, "y": 0.3, "roi_coord": None}
    before = ml._resolve_point(
        start_params["x"], start_params["y"], {"x": 0, "y": 0, "w": 1920, "h": 1080}, None
    )
    start_params.update({"end_x": 0.5, "end_y": 0.5, "end_roi_coord": "client"})
    after = ml._resolve_point(
        start_params["x"], start_params["y"], {"x": 0, "y": 0, "w": 1920, "h": 1080}, None
    )
    assert before == after == (384, 324)


# ── _handle_drag：非法終點不得送出任何輸入 ──


def _drag_ctx():
    return StepContext(
        img=np.zeros((1080, 1920, 3), dtype=np.uint8),
        rect={"x": 0, "y": 0, "w": 1920, "h": 1080},
    )


def _drag_loop(monkeypatch):
    ml = _ml_with_chrome()
    ml._config_store = type(
        "FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "pynput"}
    )()
    sent = []
    monkeypatch.setattr(
        _ml_mod._input_mod, "send_drag", lambda *a, **k: sent.append(("pynput", a)) or True
    )
    monkeypatch.setattr(
        _ml_mod._bg_input, "drag", lambda *a, **k: sent.append(("frida", a)) or True
    )
    clicks = []
    monkeypatch.setattr(ml._perf, "record_click", lambda *a, **k: clicks.append(1))
    return ml, sent, clicks


def test_handle_drag_invalid_end_sends_no_input(monkeypatch):
    ml, sent, clicks = _drag_loop(monkeypatch)
    rule = Rule(id="r-drag", name="Drag", enabled=True, steps=[])
    bad_ends = (
        {"end_x": 0.5, "end_y": None},
        {"end_x": None, "end_y": 0.5},
        {"end_x": float("nan"), "end_y": 0.5},
        {"end_x": float("inf"), "end_y": -float("inf")},
        {"end_x": 10**400, "end_y": 10**400},
        {"end_x": "bad", "end_y": 0.5},
        {"end_x": True, "end_y": False},
    )
    for bad in bad_ends:
        params = {"target": "custom", "x": 0.2, "y": 0.3, "dx": 10, "dy": 20, **bad}
        result = ml._handle_drag(params, _drag_ctx(), rule)
        assert result.action == "stop", (bad, result)
        assert result.detail == _ml_mod.T("exec_log.detail.drag_end_invalid"), bad
    assert sent == []
    assert clicks == []


def test_handle_drag_valid_picked_end_sends_client_coords(monkeypatch):
    ml, sent, clicks = _drag_loop(monkeypatch)
    rule = Rule(id="r-drag", name="Drag", enabled=True, steps=[])
    params = {
        "target": "custom",
        "x": 0.25,
        "y": 0.3,
        "roi_coord": "client",
        "end_x": 0.5,
        "end_y": 0.5,
        "end_roi_coord": "client",
    }
    result = ml._handle_drag(params, _drag_ctx(), rule)
    assert result.action == "continue"
    assert len(sent) == 1 and len(clicks) == 1
    mode, args = sent[0]
    assert mode == "pynput"
    # 起點 (4+478, 31+312) → (4+956, 31+520)
    assert args[:4] == (482, 343, 960, 551), args


def test_handle_drag_unset_end_rejected_no_dxdy_fallback(monkeypatch):
    """終點未設定時步驟必須停止，不得退回舊版 dx/dy 送出拖曳。"""
    ml, sent, clicks = _drag_loop(monkeypatch)
    rule = Rule(id="r-drag", name="Drag", enabled=True, steps=[])
    params = {"target": "custom", "x": 0.25, "y": 0.3, "roi_coord": "client", "dx": 10, "dy": 20}
    result = ml._handle_drag(params, _drag_ctx(), rule)
    assert result.action == "stop"
    assert result.detail == _ml_mod.T("exec_log.detail.drag_end_invalid")
    assert sent == [] and clicks == []


# ── 刻意等待不觸發過慢誤報 ──


def test_intentional_wait_accumulates_for_slow_loop_exclusion():
    # wait 步驟與 after_delay 都算「刻意等待」，_loop 過慢判定需扣除
    ml = _make_ml()
    ml._frame_waited_ms = 0.0
    rule = Rule(
        id="rule_wait",
        name="等待測試",
        enabled=True,
        steps=[
            Step("wait", {"ms": 150}),
            Step("click", {"target": "custom", "x": 10, "y": 10, "after_delay_ms": 100}),
        ],
    )
    ml._send_click = lambda x, y, button="left", hold_ms=0: True
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    t0 = time.monotonic()
    ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    real_ms = (time.monotonic() - t0) * 1000
    waited = ml._frame_waited_ms
    # 兩段刻意等待（150+100ms）都被計入
    assert waited >= 200, f"刻意等待未被完整累加: {waited:.0f}ms / 實際 {real_ms:.0f}ms"
    # 且不超過實際經過時間（不會把偵測時間也算成等待）
    assert waited <= real_ms + 1


# ── _run_step dispatcher ──


def test_run_step_dispatcher():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._send_click = lambda x, y, button="left", hold_ms=0: True  # 防止測試送出真實輸入
    ml._send_key = lambda key: True
    ml._send_scroll = lambda direction: True
    for hn in [
        "detect",
        "click",
        "key",
        "wait",
        "jump",
        "drag",
        "scroll",
        "match_image",
        "compare",
        "notify",
    ]:
        step = Step(type=hn, params={})
        result = ml._run_step(step, ctx, test_rule)
        assert isinstance(result, StepResult), f"{hn} should return StepResult"
    unknown_step = Step(type="nonexistent", params={})
    result = ml._run_step(unknown_step, ctx, test_rule)
    assert result.action == "stop"


# ── _handle_jump with group restriction ──


def test_handle_jump_group_restriction():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._rules = [
        Rule(id="rule_a", name="A", enabled=True, steps=[]),
        Rule(id="rule_b", name="B", enabled=True, steps=[]),
        Rule(id="rule_c", name="C", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="g1", name="G1", rule_ids=["rule_a", "rule_b"]),
    ]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "rule_b"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 1
    assert ctx.jumped is True  # 成功跳轉要設旗標
    ml._rule_in_group_ptr = 0
    ctx.jumped = False
    result = ml._handle_jump({"rule_id": "rule_c"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0
    assert ctx.jumped is False  # 跨群組被拒 → 不設旗標
    result = ml._handle_jump({"rule_id": "ghost"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0
    assert ctx.jumped is False  # 幽靈目標 → 不設旗標


# ── _handle_detect empty text ──


def test_handle_detect_empty_text():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    result = ml._handle_detect({"text": "", "roi": None}, ctx, test_rule)
    assert result.action == "stop"


# ── _ocr_region cache-hit marker ──


def test_ocr_region_cache_hit_marker():
    """Second detect on a ROI served by _ocr_region superset cache must flag
    ocr_cache_hit and _build_ok_detail must render the shared-cache marker."""
    ml = _make_ml()
    ml._frame_ocr_cache = {}
    ml._ocr_cache_hits = 0
    calls = []

    OrigResult = _ml_mod.OcrResult

    def fake_recognize(img, **kw):
        calls.append(int(img.shape[1]))
        # Result at (0,0) in sub-image; after shift by roi1's x1=10,y=10
        # lands at (10,10,10,10) — well inside roi2 at (10,10,30,30).
        return [OrigResult(text="對話", x=0, y=0, w=10, h=10, confidence=0.9)]

    orig = _ml_mod.recognize
    _ml_mod.recognize = fake_recognize
    try:
        img = np.zeros((400, 400, 3), dtype=np.uint8)
        # roi1 is large, roi2 is a strict subset fully containing the shifted result
        roi1 = {"x": 10, "y": 10, "w": 100, "h": 60}
        roi2 = {"x": 10, "y": 10, "w": 30, "h": 30}

        hits_before = ml._ocr_cache_hits
        ml._ocr_region(img, roi1)
        assert len(calls) == 1, "first call should run recognize"
        assert ml._ocr_cache_hits == hits_before, "first call is a miss"

        hits_before = ml._ocr_cache_hits
        r2 = ml._ocr_region(img, roi2)
        assert ml._ocr_cache_hits > hits_before, "nested ROI must be flagged as cache hit"
        assert len(calls) == 1, "nested ROI should reuse cache, no extra recognize"

        # Verify the detail renderer shows the marker
        ctx = StepContext(img=img, rect={"x": 0, "y": 0, "w": 400, "h": 400})
        ctx.matched_text = r2[0]
        ctx.ocr_cache_hit = True
        ctx.ocr_elapsed_ms = 0
        detail = ml._build_ok_detail(Step(type="detect", params={}), ctx)
        assert "共用快取" in detail, f"renderer should show shared-cache marker, got: {detail}"
        assert "0ms" in detail
    finally:
        _ml_mod.recognize = orig


def test_ocr_region_full_frame_cross_frame_cache():
    """全窗 OCR 跨幀快取：相同畫面跨幀不重跑 recognize，畫面一變立即失效。"""
    from collections import OrderedDict

    ml = _make_ml()
    ml._frame_ocr_cache = {}
    ml._xframe_ocr_cache = OrderedDict()
    calls = []

    def fake(img, **kw):
        calls.append(1)
        return [_ml_mod.OcrResult(text="t", x=0, y=0, w=1, h=1, confidence=0.9)]

    orig = _ml_mod.recognize
    _ml_mod.recognize = fake
    try:
        img = np.zeros((50, 50, 3), dtype=np.uint8)
        ml._ocr_region(img, None)
        assert len(calls) == 1, "first frame must run recognize"
        ml._frame_ocr_cache.clear()  # 模擬下一幀
        ml._ocr_region(img, None)
        assert len(calls) == 1, "identical frame must hit cross-frame cache"
        img2 = img.copy()
        img2[0, 0, 0] = 255
        ml._frame_ocr_cache.clear()
        ml._ocr_region(img2, None)
        assert len(calls) == 2, "changed frame must invalidate cache"
    finally:
        _ml_mod.recognize = orig


def test_match_image_search_region_cross_frame_cache():
    """match_image 搜尋區跨幀快取：同區＋同模板＋同參數不重跑；模板/參數/區域變了要重算。"""
    from collections import OrderedDict

    ml = _make_ml()
    ml._tmpl_cache = OrderedDict()
    calls = []

    def fake_match_template(img, template_path, roi, threshold, **kw):
        calls.append((template_path, threshold))
        return ([_ml_mod.OcrResult(text="m", x=1, y=1, w=2, h=2, confidence=0.9)], -1.0)

    orig = _ml_mod.match_template
    _ml_mod.match_template = fake_match_template
    try:
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        params = {
            "template": "t.png",
            "roi": {"x": 10, "y": 10, "w": 40, "h": 40},
            "threshold": 0.8,
        }
        rule = Rule(id="r1", name="r1", enabled=True, steps=[])

        ctx = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
        r1 = ml._handle_match_image(dict(params), ctx, rule)
        assert r1.action == "continue" and len(calls) == 1

        ctx2 = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
        ml._handle_match_image(dict(params), ctx2, rule)
        assert len(calls) == 1, "same region+template+params must hit cache"

        ml._handle_match_image({**params, "template": "t2.png"}, ctx2, rule)
        assert len(calls) == 2, "different template must recompute"

        ml._handle_match_image({**params, "threshold": 0.9}, ctx2, rule)
        assert len(calls) == 3, "different threshold must recompute"

        img3 = img.copy()
        img3[20, 20, 0] = 255
        ctx3 = StepContext(img=img3, rect={"x": 0, "y": 0, "w": 100, "h": 100})
        ml._handle_match_image(dict(params), ctx3, rule)
        assert len(calls) == 4, "changed region pixels must recompute"
    finally:
        _ml_mod.match_template = orig


def test_color_mask_key_normalizes_and_rejects_invalid():
    key = _ml_mod._color_mask_key(
        {
            "colors": [[10, 20, 30], [300, -5, 999], ["bad"], [1, 2, 3]],
            "tolerance": 300,
            "mode": "KEEP",
        }
    )
    assert key == (((10, 20, 30), (255, 0, 255), (1, 2, 3)), 255, "keep")
    assert _ml_mod._color_mask_key({"colors": [], "tolerance": 10}) is None
    assert _ml_mod._color_mask_key({"colors": [[1, 2]], "tolerance": 10}) is None
    assert _ml_mod._color_mask_key({"colors": [[1, 2, 3]], "tolerance": "x"}) is None
    assert _ml_mod._color_mask_key({"colors": [[1, 2, 3]], "tolerance": 10, "mode": "bad"}) is None


def test_match_image_color_mask_cache_key_and_passthrough():
    from collections import OrderedDict

    ml = _make_ml()
    ml._tmpl_cache = OrderedDict()
    calls = []

    def fake_match_template(img, template_path, roi, threshold, **kw):
        calls.append(kw.get("color_mask"))
        return ([_ml_mod.OcrResult(text="m", x=1, y=1, w=2, h=2, confidence=0.9)], -1.0)

    orig = _ml_mod.match_template
    _ml_mod.match_template = fake_match_template
    try:
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        base = {
            "template": "t.png",
            "match_color": True,
            "color_tolerance": 10,
            "color_mask": {"colors": [[10, 20, 30]], "tolerance": 10, "mode": "ignore"},
        }
        rule = Rule(id="r1", name="r1", enabled=True, steps=[])
        ctx = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})

        ml._handle_match_image(dict(base), ctx, rule)
        assert calls[-1] == base["color_mask"], "color_mask 應原樣傳入 match_template"

        ml._handle_match_image(dict(base), ctx, rule)
        assert len(calls) == 1, "同 color_mask 應命中快取"

        changed = {
            **base,
            "color_mask": {"colors": [[10, 20, 30]], "tolerance": 20, "mode": "ignore"},
        }
        ml._handle_match_image(changed, ctx, rule)
        assert len(calls) == 2, "不同容差必須重算"

        ml._handle_match_image({**base, "color_mask": None}, ctx, rule)
        assert len(calls) == 3, "移除遮罩必須重算"
    finally:
        _ml_mod.match_template = orig


def test_match_image_step_capture_size_and_cache(monkeypatch):
    """模板來源尺寸逐步驟覆寫，且尺寸不同不得共用跨幀快取。"""
    ml = _make_ml()
    calls = []

    def fake_match_template(img, template_path, roi, threshold, **kw):
        calls.append(kw.get("capture_size"))
        return ([_ml_mod.OcrResult(text="m", x=1, y=1, w=2, h=2, confidence=0.9)], -1.0)

    monkeypatch.setattr(_ml_mod, "match_template", fake_match_template)
    rule = Rule(id="r1", name="r1", enabled=True, steps=[])
    img = np.zeros((100, 100, 3), dtype=np.uint8)

    ctx = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    params = {"template": "t.png", "capture_size": [1616, 939]}
    ml._handle_match_image(dict(params), ctx, rule)
    assert calls[-1] == [1616, 939]

    ctx2 = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    ml._handle_match_image(dict(params), ctx2, rule)
    assert len(calls) == 1, "同尺寸應命中跨幀快取"

    ctx3 = StepContext(img=img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    ml._handle_match_image({**params, "capture_size": [1920, 1080]}, ctx3, rule)
    assert calls[-1] == [1920, 1080]
    assert len(calls) == 2, "不同來源尺寸不得共用快取"


# ── _handle_click without matched_text ──


def test_handle_click_no_match():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ctx.matched_text = None
    result = ml._handle_click({"target": "text_center"}, ctx, test_rule)
    assert result.action == "stop"


# ── _handle_click cursor target (background = window center) ──


def test_handle_click_cursor_bg():
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._client_center_offset = lambda _rect: (398, 300)
    ml._config_store = type(
        "FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "frida"}
    )()
    captured = {}
    ml._send_click = lambda x, y, button="left", hold_ms=0: (
        captured.update(x=x, y=y, button=button, hold_ms=hold_ms) or True
    )
    ml._activate_window = lambda: True
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8),
        rect={"x": 100, "y": 200, "w": 800, "h": 600},
    )
    result = ml._handle_click(
        {"target": "cursor", "button": "right", "hold_ms": 150}, ctx, test_rule
    )
    assert result.action == "continue"
    assert captured["x"] == 100 + 398
    assert captured["y"] == 200 + 300
    assert captured["button"] == "right"
    assert captured["hold_ms"] == 150
    assert ctx.triggered


# ── 動作後延遲 after_delay_ms（_run_rule 單一 choke point）──


def test_after_delay_waits_timeout_after_click():
    ml = _make_ml()
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    captured = {}
    ml._stop_event.wait = lambda timeout: captured.update(timeout=timeout) or False
    step = Step(type="click", params={"target": "custom", "x": 10, "y": 10, "after_delay_ms": 750})
    rule = Rule(id="ad-wait", name="ad-wait", enabled=True, steps=[step])
    ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    assert captured == {"timeout": 0.75}


def test_after_delay_interrupt_skips_rest():
    ml = _make_ml()
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._stop_event.wait = lambda timeout: True  # 模擬暫停/停止中斷
    step = Step(type="click", params={"target": "custom", "x": 10, "y": 10, "after_delay_ms": 500})
    rule = Rule(
        id="ad-int",
        name="ad-int",
        enabled=True,
        steps=[step, Step(type="wait", params={"ms": 10})],
    )
    ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    # 中斷 → 動作後延遲回 stop，尾隨的 wait 步驟不應執行（不打「ok」log）
    assert f"{rule.name}:1" not in ml._last_exec_log


def test_after_delay_zero_skips_wait():
    ml = _make_ml()
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    captured = {}
    ml._stop_event.wait = lambda timeout: captured.update(timeout=timeout) or False
    step = Step(type="click", params={"target": "custom", "x": 10, "y": 10, "after_delay_ms": 0})
    rule = Rule(id="ad-zero", name="ad-zero", enabled=True, steps=[step])
    ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    assert captured == {}  # 0 → 不等待


# ── 偵測後延時 detect/match_image after_delay_ms ──


def _detect_hit_ctx():
    return StepContext(
        img=np.zeros((40, 40, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 40, "h": 40}
    )


def test_detect_after_delay_waits_on_success():
    """detect 偵測成功 + after_delay_ms>0 → 等待（與動作後延遲同款 choke point）。"""
    ml = _make_ml()
    ctx = _detect_hit_ctx()
    captured = {}
    ml._stop_event.wait = lambda timeout: captured.update(timeout=timeout) or False
    orig = _ml_mod.recognize
    _ml_mod.recognize = lambda img, **kw: [
        _ml_mod.OcrResult(text="確定", x=0, y=0, w=10, h=10, confidence=0.9)
    ]
    try:
        step = Step(type="detect", params={"text": "確定", "after_delay_ms": 400})
        rule = Rule(id="ad-detect", name="ad-detect", enabled=True, steps=[step])
        ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    finally:
        _ml_mod.recognize = orig
    assert captured == {"timeout": 0.4}, f"detect 成功後應等待，got {captured}"


def test_detect_after_delay_not_wait_on_fail_key_continue():
    """detect 未命中 + on_fail=key（失敗但繼續）→ 不算成功，不等待。"""
    ml = _make_ml()
    ctx = _detect_hit_ctx()
    captured = {}
    ml._stop_event.wait = lambda timeout: captured.update(timeout=timeout) or False
    ml._send_key = lambda k: True
    orig = _ml_mod.recognize
    _ml_mod.recognize = lambda img, **kw: []  # 未命中
    try:
        step = Step(
            type="detect",
            params={
                "text": "確定",
                "on_fail": {"action": "key", "key": "Escape"},
                "after_delay_ms": 400,
            },
        )
        rule = Rule(id="ad-fail", name="ad-fail", enabled=True, steps=[step])
        ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    finally:
        _ml_mod.recognize = orig
    assert captured == {}, f"未命中的 key+continue 不應觸發偵測後延時，got {captured}"
    assert ctx.on_fail_fired


def test_detect_after_delay_resets_flag_per_step():
    """on_fail_fired 每步重設：前一步 key+continue 不污染下一步成功的延時判斷。"""
    ml = _make_ml()
    ctx = _detect_hit_ctx()
    captured = {}
    ml._stop_event.wait = lambda timeout: captured.update(timeout=timeout) or False
    ml._send_key = lambda k: True
    calls = []
    # 直接 stub _ocr_region 繞過幀 OCR 快取（同 ROI 第二步會命中快取的空結果）
    orig_ocr = ml._ocr_region

    def fake_ocr(img, roi):
        calls.append(1)
        if len(calls) <= 1:  # 第一步未命中
            return []
        return [_ml_mod.OcrResult(text="確定", x=0, y=0, w=10, h=10, confidence=0.9)]

    ml._ocr_region = fake_ocr
    try:
        steps = [
            Step(
                type="detect",
                params={"text": "確定", "on_fail": {"action": "key", "key": "Escape"}},
            ),
            Step(type="detect", params={"text": "確定", "after_delay_ms": 300}),
        ]
        rule = Rule(id="ad-reset", name="ad-reset", enabled=True, steps=steps)
        ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    finally:
        ml._ocr_region = orig_ocr
    # 第二步成功 → 其 own on_fail_fired=False → 應等待
    assert captured == {"timeout": 0.3}, f"旗標重置後第二步應等待，got {captured}"


def test_on_fail_key_logs_stop_not_ok():
    """on_fail=key 是步驟失敗後的復原動作 → 執行日誌記 stop 而非 ok。"""
    ml = _make_ml()
    ctx = _detect_hit_ctx()
    ml._send_key = lambda k: True
    orig = _ml_mod.recognize
    _ml_mod.recognize = lambda img, **kw: []  # 未命中
    try:
        step = Step(
            type="detect",
            params={"text": "確定", "on_fail": {"action": "key", "key": "Escape"}},
        )
        rule = Rule(id="ofl-key", name="ofl-key", enabled=True, steps=[step])
        ml._run_rule(rule, ctx.img, ctx.rect, ctx)
    finally:
        _ml_mod.recognize = orig
    assert ctx.on_fail_fired
    assert len(ml._execution_log) == 1
    assert ml._execution_log[0]["result"] == "stop"
    assert "Escape" in ml._execution_log[0]["detail"]


def test_quiet_rule_suppresses_success_logs():
    """靜音規則：成功/觸發/完成不進日誌；失敗仍進；其他規則不受影響。"""
    ml = _make_ml()
    ml._quiet_names = {"Q"}
    ml._log_exec("Q", 0, "detect", "ok")
    ml._log_exec("Q", -1, "completed", "completed")
    ml._log_exec("Q", 0, "background", "triggered")
    assert len(ml._execution_log) == 0
    ml._log_exec("Q", 0, "detect", "stop", "no match")
    assert len(ml._execution_log) == 1
    assert ml._execution_log[0]["result"] == "stop"
    ml._log_exec("Loud", 0, "detect", "ok")
    assert len(ml._execution_log) == 2


def test_quiet_rule_skips_key_action_log():
    """靜音規則連成功動作列也不寫（洗版主因），非靜音規則照寫。"""
    ml = _make_ml()
    logged = []
    ml._log = lambda msg, dedup_key=None: logged.append(msg)
    ml._send_key = lambda k: True
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    quiet_rule = Rule(id="q", name="Q", enabled=True, steps=[], quiet=True)
    ml._handle_key({"key": "Tab"}, ctx, quiet_rule)
    assert logged == []
    loud_rule = Rule(id="l", name="L", enabled=True, steps=[], quiet=False)
    ml._handle_key({"key": "Tab"}, ctx, loud_rule)
    assert len(logged) == 1


def test_load_rules_corrupt_preserves_current_rules(tmp_path):
    p = tmp_path / "task.json"
    p.write_text('{"rules": [', encoding="utf-8")
    ml = _make_ml()
    keep = Rule(id="keep", name="Keep", enabled=True, steps=[])
    ml._rules = [keep]
    ml._rule_map = {keep.id: keep}
    ml._quiet_names = {"Keep"}
    ml._rules_path = str(p)
    warnings = []
    ml.on_warning = warnings.append
    ml._load_rules()
    assert [r.id for r in ml._rules] == ["keep"]
    assert ml._rule_map == {"keep": keep}
    assert ml._quiet_names == {"Keep"}
    assert warnings and "保留目前規則" in warnings[0]


def test_load_rules_nested_type_error_preserves_current_rules(tmp_path):
    p = tmp_path / "task.json"
    p.write_text(
        '{"rules": [{"id": "bad", "name": "Bad", "steps": 5}], "groups": []}',
        encoding="utf-8",
    )
    ml = _make_ml()
    keep = Rule(id="keep", name="Keep", enabled=True, steps=[])
    ml._rules = [keep]
    ml._rule_map = {keep.id: keep}
    ml._groups = ["sentinel"]
    ml._rules_path = str(p)
    warnings = []
    ml.on_warning = warnings.append
    ml._load_rules()
    assert [r.id for r in ml._rules] == ["keep"]
    assert ml._rule_map == {"keep": keep}
    assert ml._groups == ["sentinel"]
    assert warnings and "保留目前規則" in warnings[0]


def test_load_rules_collects_quiet_names(tmp_path):
    p = tmp_path / "task.json"
    p.write_text(
        json.dumps(
            {
                "rules": [
                    {"id": "q1", "name": "Q1", "enabled": True, "steps": [], "quiet": True},
                    {"id": "l1", "name": "L1", "enabled": True, "steps": []},
                ],
                "groups": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ml = _make_ml()
    ml._rules_path = str(p)
    ml._load_rules()
    assert ml._quiet_names == {"Q1"}


# ── _send_click frida 模式派發 ──


def test_send_click_frida_dispatch(monkeypatch):
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._config_store = type(
        "FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "frida"}
    )()
    _bg = load_sibling("bg_input", "core/16_bg_input.py")
    captured = {}
    cancel_seen = {}

    def _fake_click(hwnd, x, y, button="left", hold_ms=0, cancel=None):
        captured.update(hwnd=hwnd, x=x, y=y, button=button, hold_ms=hold_ms)
        cancel_seen["cancel"] = cancel
        return True

    monkeypatch.setattr(_bg, "click", _fake_click)
    try:
        ok = _ml_mod.MainLoop._send_click(ml, 150, 250, "left", 0)
    finally:
        _bg.set_method("pynput")
    assert ok
    assert captured == {"hwnd": 12345, "x": 150, "y": 250, "button": "left", "hold_ms": 0}


def test_send_click_hybrid_dispatch(monkeypatch):
    """hybrid 模式：點擊走 pynput 物理路徑，絕不可觸碰 bg_input（set_method 會炸）。"""
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._config_store = type(
        "FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "hybrid"}
    )()
    _bg = load_sibling("bg_input", "core/16_bg_input.py")
    _input_mod = load_sibling("pynput_input", "core/03_pynput_input.py")
    calls = []

    def _boom(*a, **k):
        raise AssertionError("hybrid 不得呼叫 bg_input")

    monkeypatch.setattr(_bg, "click", _boom)
    monkeypatch.setattr(_bg, "set_method", _boom)

    def _fake_send_click(x, y, button="left", hold_ms=0, cancel=None):
        calls.append((x, y))
        return True

    monkeypatch.setattr(_input_mod, "send_click", _fake_send_click)
    ok = _ml_mod.MainLoop._send_click(ml, 150, 250, "left", 0)
    assert ok
    assert calls == [(150, 250)]


def test_is_tool_foreground_hybrid_keeps_protection():
    """hybrid 依賴前景物理輸入：工具在前景的保護必須保留（僅 frida 跳過）。"""
    import ctypes

    ml = _make_ml()
    ml._tool_hwnd = 999

    def _make(mode):
        return type("FakeConfigStore", (), {"get": lambda self, key="interaction_mode": mode})()

    orig = ctypes.windll.user32.GetForegroundWindow
    try:
        ctypes.windll.user32.GetForegroundWindow = lambda: 999  # 模擬工具在前景
        ml._config_store = _make("frida")
        assert _ml_mod.MainLoop._is_tool_foreground(ml) is False  # frida 跳過保護
        ml._config_store = _make("hybrid")
        assert _ml_mod.MainLoop._is_tool_foreground(ml) is True  # hybrid 保留保護
    finally:
        ctypes.windll.user32.GetForegroundWindow = orig


# ── hybrid 前景動作節流 ──


def _hybrid_config():
    return type("FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "hybrid"})()


class _NoWait:
    def wait(self, _timeout):
        raise AssertionError("不應等待")


class _StopWait:
    def wait(self, _timeout):
        return True


def test_can_perform_action_hybrid_foreground_paces(monkeypatch):
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._config_store = _hybrid_config()
    ml._perf = _ml_mod.PerformanceMonitor(max_cps=50)
    ml._perf.record_click()
    ml._frame_waited_ms = 0.0
    monkeypatch.setattr(_ml_mod, "is_window_foreground", lambda hwnd: True)
    monkeypatch.setattr(_ml_mod, "is_window_minimized", lambda hwnd: False)

    assert _ml_mod.MainLoop._can_perform_action(ml) is True
    assert ml._frame_waited_ms >= 10


def test_can_perform_action_hybrid_background_does_not_pace(monkeypatch):
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._config_store = _hybrid_config()
    ml._perf.record_click()
    ml._stop_event = _NoWait()
    monkeypatch.setattr(_ml_mod, "is_window_foreground", lambda hwnd: False)

    assert _ml_mod.MainLoop._can_perform_action(ml) is True


def test_can_perform_action_pynput_does_not_pace():
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._perf.record_click()
    ml._stop_event = _NoWait()

    assert _ml_mod.MainLoop._can_perform_action(ml) is True


def test_can_perform_action_stop_event_aborts_pacing(monkeypatch):
    ml = _make_ml()
    ml._window_hwnd = 12345
    ml._config_store = _hybrid_config()
    ml._perf.click_interval_delay = lambda: 0.05
    ml._perf.check_rate_limit = lambda: (_ for _ in ()).throw(
        AssertionError("停止事件打斷後不應再檢查速率")
    )
    ml._stop_event = _StopWait()
    monkeypatch.setattr(_ml_mod, "is_window_foreground", lambda hwnd: True)
    monkeypatch.setattr(_ml_mod, "is_window_minimized", lambda hwnd: False)

    assert _ml_mod.MainLoop._can_perform_action(ml) is False


def test_click_interval_delay_edges():
    mon = _ml_mod.PerformanceMonitor(max_cps=50)
    assert mon.click_interval_delay() == 0.0
    mon.record_click()
    delay = mon.click_interval_delay()
    assert 0.0 < delay <= 0.03
    mon._penalty_until = time.monotonic() + 10
    assert mon.click_interval_delay() == 0.0


# ── _handle_on_fail (stop/key) ──


def test_handle_on_fail_stop_key():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    result = ml._handle_on_fail({"on_fail": "stop"}, ctx, test_rule)
    assert result.action == "stop"

    mock_called = []
    _orig_k = ml._send_key
    ml._send_key = lambda k: mock_called.append(k) or True
    result = ml._handle_on_fail({"on_fail": {"action": "key", "key": "Escape"}}, ctx, test_rule)
    ml._send_key = _orig_k
    assert result.action == "continue"
    assert mock_called == ["Escape"]


# ── _handle_on_fail notify (stop_groups) ──


def test_handle_on_fail_notify_stop_groups():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ctx.triggered = False
    ml._stop_event.clear()
    ml._active_group_ids = ["group_A", "group_B", "group_C"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_A", name="A", rule_ids=[]),
        RuleGroup(id="group_B", name="B", rule_ids=[]),
        RuleGroup(id="group_C", name="C", rule_ids=[]),
    ]
    notify_result = ml._handle_on_fail(
        {
            "on_fail": {
                "action": "notify",
                "message": "測試通知",
                "stop_groups": ["group_A", "group_B"],
            }
        },
        ctx,
        test_rule,
    )
    assert notify_result.action == "stop"
    assert not ctx.triggered
    assert "group_A" not in ml._active_group_ids
    assert "group_B" not in ml._active_group_ids
    assert "group_C" in ml._active_group_ids
    assert ml._group_queue_idx == 0
    assert ml._rule_in_group_ptr == 0
    assert not ml._stop_event.is_set()


def test_handle_on_fail_notify_current_group():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._active_group_ids = ["group_X", "group_Y"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_X", name="X", rule_ids=[]),
        RuleGroup(id="group_Y", name="Y", rule_ids=[]),
    ]
    ctx.triggered = False
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": "單組停止"}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert not ctx.triggered
    assert "group_X" not in ml._active_group_ids
    assert "group_Y" in ml._active_group_ids
    assert not ml._stop_event.is_set()


def test_handle_on_fail_notify_not_current_group():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._active_group_ids = ["group_P", "group_Q"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_P", name="P", rule_ids=[]),
        RuleGroup(id="group_Q", name="Q", rule_ids=[]),
    ]
    ctx.triggered = False
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "stop_groups": ["group_Q"], "message": "stop Q"}},
        ctx,
        test_rule,
    )
    assert notify_result.action == "stop"
    assert ctx.triggered
    assert "group_P" in ml._active_group_ids
    assert "group_Q" not in ml._active_group_ids
    assert not ml._stop_event.is_set()


def test_handle_on_fail_notify_default_message_with_group():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = ["group_A", "group_B"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_A", name="A", rule_ids=[]),
        RuleGroup(id="group_B", name="B", rule_ids=[]),
    ]
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "stop_groups": ["group_B"]}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert ctx.triggered
    assert warned, "預設訊息應觸發 on_warning"
    assert "分派測試" in warned[0]
    assert "B" in warned[0]
    assert "group_B" not in ml._active_group_ids
    assert "group_A" in ml._active_group_ids


def test_handle_on_fail_notify_default_message_current_group():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = ["group_X", "group_Y"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_X", name="X", rule_ids=[]),
        RuleGroup(id="group_Y", name="Y", rule_ids=[]),
    ]
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": ""}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert not ctx.triggered
    assert warned
    assert "分派測試" in warned[0]
    assert "X" in warned[0]
    assert "group_X" not in ml._active_group_ids


def test_handle_on_fail_notify_default_no_groups_stopped():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = []
    ml._groups = []
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": "   "}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert warned
    assert "分派測試" in warned[0]
    assert "未停止任何群組" in warned[0]


def test_handle_on_fail_notify_placeholder_replacement():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = ["group_A", "group_B"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_A", name="A", rule_ids=[]),
        RuleGroup(id="group_B", name="B", rule_ids=[]),
    ]
    notify_result = ml._handle_on_fail(
        {
            "on_fail": {
                "action": "notify",
                "stop_groups": ["group_A", "group_B"],
                "message": "警告：{rule} 失敗，已停 {group}",
            }
        },
        ctx,
        test_rule,
    )
    assert notify_result.action == "stop"
    assert warned
    assert "警告：分派測試 失敗，已停 A、B" in warned[0]
    assert "group_A" not in ml._active_group_ids
    assert "group_B" not in ml._active_group_ids


def test_handle_on_fail_notify_plain_custom_message():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = ["group_A"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [RuleGroup(id="group_A", name="A", rule_ids=[])]
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": "直接自訂文字"}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert warned
    assert warned[0] == "[通知] 直接自訂文字"


def test_handle_on_fail_notify_brace_in_message_no_crash():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    warned = []
    ml.on_warning = warned.append
    ml._active_group_ids = ["group_A"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [RuleGroup(id="group_A", name="A", rule_ids=[])]
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": "含 {foo} 大括號"}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert warned
    assert warned[0] == "[通知] 含 {foo} 大括號"


# ── _process_rules wait-only does not advance ──


def test_process_rules_wait_no_advance():
    ml = _make_ml()
    ml._stop_event.clear()
    ml._rules = [
        Rule(
            id="r0",
            name="規則0",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(
            id="r1",
            name="規則1",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(
            id="r_bg",
            name="背景",
            enabled=True,
            background=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r0", "r1"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    ml._process_rules(img, rect)
    assert ml._rule_in_group_ptr == 0


# ── _process_rules skips disabled ──


def test_process_rules_skips_disabled():
    ml = _make_ml()
    ml._rules = [
        Rule(
            id="r0",
            name="規則0",
            enabled=False,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(
            id="r1",
            name="規則1",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r0", "r1"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    ml._process_rules(img, rect)
    assert ml._rule_in_group_ptr == 1


# ── _should_process_static_frame ──


def test_should_process_static_frame():
    ml = _make_ml()

    ml._rules = [
        Rule(
            id="r_detect",
            name="有detect",
            enabled=True,
            steps=[Step(type="detect", params={"text": "hi"})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_detect"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert ml._should_process_static_frame()

    ml._rules = [
        Rule(
            id="r_no_detect",
            name="無detect",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 100})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_no_detect"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert not ml._should_process_static_frame()

    ml._rules = [
        Rule(
            id="r_disabled",
            name="禁用",
            enabled=False,
            steps=[Step(type="detect", params={"text": "hi"})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_disabled"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert not ml._should_process_static_frame()


@pytest.mark.parametrize(
    ("step_type", "params", "expected"),
    [
        ("compare", {}, True),
        ("color_detect", {}, True),
        ("sum", {"gate": True}, True),
        ("sum", {}, False),
    ],
)
def test_should_process_static_frame_step_types(step_type, params, expected):
    ml = _make_ml()
    ml._rules = [
        Rule(
            id="r_x",
            name="x",
            enabled=True,
            steps=[Step(type=step_type, params=params)],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_x"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert ml._should_process_static_frame() is expected


def test_loop_processes_static_frame_for_color_detect_only_rule(monkeypatch):
    """H1 迴圈級回歸：只有 color_detect 的規則在畫面靜止時仍必須逐幀判斷。"""
    frame = np.full((100, 100, 3), 60, dtype=np.uint8)  # 非黑、非目標紅

    ml = _make_ml()
    rule = Rule(
        id="color_only",
        name="顏色規則",
        enabled=True,
        steps=[
            Step(
                type="color_detect",
                params={
                    "color": "#FF0000",
                    "tolerance": 10,
                    "min_percent": 50,
                    "roi": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0},
                },
            ),
        ],
    )
    ml._rules = [rule]
    ml._rule_map = {rule.id: rule}
    ml._groups = [RuleGroup(id="g", name="G", mode="loop", rule_ids=[rule.id])]
    ml.set_active_groups(["g"])
    ml._update_has_detect()
    ml._window_hwnd = 1
    ml._foreground_only = False
    ml._config_store = type(
        "FakeConfigStore",
        (),
        {
            "get": lambda self, key: {
                "scan_interval_ms": 10,
                "interaction_mode": "pynput",
            }[key]
        },
    )()
    ml._prewarm_ocr_clusters = lambda _img, _rect: None
    ml.on_finished = None
    errors = []
    ml.on_error = errors.append

    processed = []
    orig_process = ml._process_rules

    def counting_process(img, rect):
        processed.append(1)
        return orig_process(img, rect)

    ml._process_rules = counting_process

    captures = []

    def fake_capture(*_a, **_k):
        captures.append(1)
        if len(captures) >= 3:
            ml._stop_event.set()
        return frame

    monkeypatch.setattr(
        _ml_mod, "get_window_rect", lambda _title: {"x": 0, "y": 0, "w": 100, "h": 100}
    )
    monkeypatch.setattr(_ml_mod, "is_window_minimized", lambda _hwnd: False)
    monkeypatch.setattr(_ml_mod, "capture_frame", fake_capture)

    ml._loop()

    assert len(processed) >= 2, "靜止畫面仍須逐幀處理 color_detect 規則"
    assert errors == [], f"main loop reported an error: {errors}"


def test_loop_triggers_rule_on_second_static_game_frame(monkeypatch):
    frame_path = Path(__file__).parent / "data" / "starsavior_training_live.png"
    frame = cv2.imread(str(frame_path))
    assert frame is not None, f"missing captured game frame: {frame_path}"

    ml = _make_ml()
    rule = Rule(
        id="live_frame",
        name="畫面命中",
        enabled=True,
        steps=[
            Step(
                type="detect",
                params={
                    "text": "55%",
                    "match_mode": "exact",
                    "roi": {"x": 0.85, "y": 0.25, "w": 0.12, "h": 0.08},
                },
            ),
            Step(type="notify", params={"message": "game-frame-triggered"}),
        ],
    )
    ml._rules = [rule]
    ml._rule_map = {rule.id: rule}
    ml._groups = [RuleGroup(id="live", name="Live", mode="loop", rule_ids=[rule.id])]
    ml.set_active_groups(["live"])
    ml._update_has_detect()
    ml._window_hwnd = 1
    ml._foreground_only = False
    ml._config_store = type(
        "FakeConfigStore",
        (),
        {
            "get": lambda self, key: {
                "scan_interval_ms": 10,
                "interaction_mode": "pynput",
            }[key]
        },
    )()
    ml._prewarm_ocr_clusters = lambda _img, _rect: None
    ml.on_finished = None
    errors = []
    ml.on_error = errors.append

    captured = []
    monkeypatch.setattr(
        _ml_mod, "get_window_rect", lambda _title: {"x": 0, "y": 0, "w": 1920, "h": 1080}
    )
    monkeypatch.setattr(_ml_mod, "is_window_minimized", lambda _hwnd: False)
    monkeypatch.setattr(
        _ml_mod,
        "capture_frame",
        lambda *_args, **_kwargs: captured.append(frame) or frame,
    )

    ocr_calls = []

    def fake_ocr(img, _roi):
        assert img is frame
        ocr_calls.append(1)
        if len(ocr_calls) == 1:
            return []
        return [_ml_mod.OcrResult(text="55%", x=1680, y=300, w=60, h=30, confidence=1.0)]

    ml._ocr_region = fake_ocr
    notifications = []

    def on_warning(message):
        notifications.append(message)
        if message == "game-frame-triggered":
            ml._stop_event.set()

    ml.on_warning = on_warning
    ml._loop()

    assert len(captured) == 2, "loop should inspect the unchanged game frame again"
    assert len(ocr_calls) == 2, "detect rules must be rechecked on static frames"
    assert notifications == ["game-frame-triggered"]
    assert errors == [], f"main loop reported an error: {errors}"


# ── _handle_wait stop-event interrupt ──


def test_handle_wait_interrupt():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._stop_event.set()
    result = ml._handle_wait({"ms": 10000}, ctx, test_rule)
    ml._stop_event.clear()
    assert result.action == "stop"


# ── _handle_match_image ──


def test_handle_match_image():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])

    _mi_img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.rectangle(_mi_img, (10, 10), (30, 30), (180, 200, 220), -1)
    cv2.rectangle(_mi_img, (15, 15), (25, 25), (50, 60, 70), -1)
    _mi_tpl = _mi_img[10:31, 10:31].copy()
    _mi_tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    _mi_tmp.close()
    cv2.imwrite(_mi_tmp.name, _mi_tpl)
    _mi_ctx = StepContext(img=_mi_img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    result = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.5}, _mi_ctx, test_rule
    )
    assert result.action == "continue"
    assert _mi_ctx.matched_text is not None
    assert _mi_ctx.matched_text.center_x == 10 + 21 // 2

    _blank = np.zeros((100, 100, 3), dtype=np.uint8)
    _blank_ctx = StepContext(img=_blank, rect=_mi_ctx.rect)
    result2 = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.8}, _blank_ctx, test_rule
    )
    assert result2.action == "stop"

    result3 = ml._handle_match_image({"template": ""}, _mi_ctx, test_rule)
    assert result3.action == "stop"

    _mi_ctx2 = StepContext(img=_mi_img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    _b64_data = img_to_b64(_mi_tpl)
    result4 = ml._handle_match_image(
        {"template_data": _b64_data, "threshold": 0.5}, _mi_ctx2, test_rule
    )
    assert result4.action == "continue"
    assert _mi_ctx2.matched_text.center_x == 10 + 21 // 2

    _skip_ctx = StepContext(img=_blank, rect=_mi_ctx.rect)
    result5 = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.8, "on_fail": {"action": "skip", "skip_to": 5}},
        _skip_ctx,
        test_rule,
    )
    assert result5.action == "jump_step"
    assert result5.step_index == 5
    Path(_mi_tmp.name).unlink(missing_ok=True)


# ── _handle_on_fail skip ──


def test_handle_on_fail_skip():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    _skip_result = ml._handle_on_fail({"on_fail": {"action": "skip", "skip_to": 3}}, ctx, test_rule)
    assert _skip_result.action == "jump_step"
    assert _skip_result.step_index == 3
    _stop_result = ml._handle_on_fail({"on_fail": "stop"}, ctx, test_rule)
    assert _stop_result.action == "stop"
    ml._send_key = lambda key: True  # 防止測試送出真實按鍵
    _key_result = ml._handle_on_fail({"on_fail": {"action": "key", "key": "F5"}}, ctx, test_rule)
    assert _key_result.action == "continue"


# ── Single group once mode ──


def test_single_group_once_mode():
    ml = _make_ml()
    ml._rules = [
        Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
        Rule(id="r2", name="R2", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1", "r2"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 1
    assert not ml._stop_event.is_set()
    ml._advance_rule_in_group()
    assert ml._group_queue_idx == 1
    assert ml._stop_event.is_set()


# ── Multiple groups sequential ──


def test_multiple_groups_sequential():
    ml = _make_ml()
    ml._rules = [
        Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
        Rule(id="r2", name="R2", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="ga", name="Group A", mode="once", rule_ids=["r1"]),
        RuleGroup(id="gb", name="Group B", mode="once", rule_ids=["r2"]),
    ]
    ml.set_active_groups(["ga", "gb"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    assert ml._current_group() is not None
    assert ml._current_group().id == "ga"
    ml._advance_group_queue()
    assert ml._group_queue_idx == 1
    assert ml._current_group().id == "gb"
    assert not ml._stop_event.is_set()
    ml._advance_group_queue()
    assert ml._group_queue_idx == 2
    assert ml._stop_event.is_set()


# ── Loop+parallel groups ──


def test_loop_parallel_groups():
    ml = _make_ml()
    ml._rules = [
        Rule(id="ra", name="A", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
        Rule(id="rb", name="B", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
        Rule(id="rc", name="C", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
        Rule(id="rd", name="D", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="gp1", name="P1", mode="loop", order="parallel", rule_ids=["ra", "rb"]),
        RuleGroup(id="gp2", name="P2", mode="loop", order="parallel", rule_ids=["rc", "rd"]),
    ]
    ml._active_group_ids = ["gp1", "gp2"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    n_ok = 0
    for _ in range(10):
        ml._process_rules(img, rect)
        n_ok += 1
    assert "gp1" in ml._active_group_ids
    assert "gp2" in ml._active_group_ids

    ml._groups.append(RuleGroup(id="g_once", name="Once", mode="once", rule_ids=["ra"]))
    ml._active_group_ids = ["gp1", "gp2", "g_once"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._group_rounds_completed.clear()
    ml._process_rules(img, rect)
    current = ml._current_group()
    assert current and current.id == "g_once"


# ── Jump within same group ──


def test_jump_within_group():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._rules = [
        Rule(
            id="j1",
            name="J1",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(
            id="j2",
            name="J2",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="gj", name="GJ", rule_ids=["j1", "j2"])]
    ml.set_active_groups(["gj"])
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "j2"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 1
    assert ctx.jumped is True


# ── Jump after triggered step (the regression this fix prevents) ──
# 前一步 click 設 ctx.triggered=True，jump 設 ptr=2 且 ctx.jumped=True，
# _process_rules 的推進分支必須因 not ctx.jumped 而略過 _advance_rule_in_group()，
# 否則 ptr 會被 +1 蓋掉跳轉目標 → 目標規則從未執行。
def test_jump_after_triggered_step():
    ml = _make_ml()
    ml._rules = [
        Rule(id="r_click", name="Click", enabled=True, steps=[]),
        Rule(id="r_other", name="Other", enabled=True, steps=[]),
        Rule(id="r_target", name="Target", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g", name="G", rule_ids=["r_click", "r_other", "r_target"])]
    ml.set_active_groups(["g"])
    ml._rule_in_group_ptr = 0  # 目前執行 r_click

    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    # 模擬 click 成功 + jump 成功（_process_rules 看到的同一幀 ctx 狀態）
    ctx.triggered = True
    jump_rule = ml._rules[0]
    result = ml._handle_jump({"rule_id": "r_target"}, ctx, jump_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 2  # ptr 指向 r_target
    assert ctx.jumped is True

    # 重現 _process_rules L1241 的推進檢查：triggered 且 jumped → 不應 advance
    if (ctx.triggered or ctx.force_advance) and not ctx.jumped:
        ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 2, "jumped=True 時不應推進 ptr，否則目標規則被覆蓋"


# ── on_fail: jump after triggered step (same root cause, second path) ──
# _handle_on_fail 的 jump 分支同樣必須設 ctx.jumped=True，
# 否則 on_fail: key（L712 也會設 triggered=True）後再 on_fail: jump 會觸發同樣 bug。
def test_on_fail_jump_after_triggered():
    ml = _make_ml()
    ml._rules = [
        Rule(id="f_click", name="Click", enabled=True, steps=[]),
        Rule(id="f_mid", name="Mid", enabled=True, steps=[]),
        Rule(id="f_target", name="Target", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="gf", name="GF", rule_ids=["f_click", "f_mid", "f_target"])]
    ml.set_active_groups(["gf"])
    ml._rule_in_group_ptr = 0

    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ctx.triggered = True  # 前一步 on_fail: key 設的（L712）
    ctx.step_idx = 0
    rule = ml._rules[0]
    result = ml._handle_on_fail({"on_fail": {"action": "jump", "rule_id": "f_target"}}, ctx, rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 2  # ptr 指向 f_target
    assert ctx.jumped is True

    if (ctx.triggered or ctx.force_advance) and not ctx.jumped:
        ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 2, "on_fail jump 後 triggered+jumped 不應推進 ptr"


# ── Jump across groups ──


def test_jump_across_groups():
    ml = _make_ml()
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._rules = [
        Rule(
            id="xa",
            name="XA",
            enabled=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(id="xb", name="XB", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="gxa", name="GXA", rule_ids=["xa"]),
        RuleGroup(id="gxb", name="GXB", rule_ids=["xb"]),
    ]
    ml.set_active_groups(["gxa"])
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "xb"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0


# ── Background rule prevents stop ──


def test_background_prevents_stop():
    ml = _make_ml()
    ml._rules = [
        Rule(
            id="bg1",
            name="常駐",
            enabled=True,
            background=True,
            steps=[Step(type="wait", params={"ms": 0})],
        ),
        Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._advance_rule_in_group()
    assert not ml._stop_event.is_set()

    ml._rules[0].enabled = False
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._advance_rule_in_group()
    assert ml._stop_event.is_set()


# ── _resolve_roi ──


def test_resolve_roi():
    ml = _make_ml()
    rect = {"w": 1920, "h": 1080}
    r = ml._resolve_roi({"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3}, rect)
    assert r == {"x": 192, "y": 216, "w": 960, "h": 324}
    r = ml._resolve_roi({"x": 0, "y": 0, "w": 0, "h": 0}, rect)
    assert r == {"x": 0, "y": 0, "w": 0, "h": 0}
    r = ml._resolve_roi({"x": 100, "y": 200, "w": 300, "h": 400}, rect)
    assert r == {"x": 100, "y": 200, "w": 300, "h": 400}


# ── _resolve_point ──


def test_resolve_point():
    ml = _make_ml()
    rect = {"w": 1920, "h": 1080}
    px, py = ml._resolve_point(0.5, 0.25, rect)
    assert (px, py) == (960, 270)
    px, py = ml._resolve_point(123, 456, rect)
    assert (px, py) == (123, 456)


# ── fail_duration_sec ──


def test_fail_duration_sec():
    ml = _make_ml()

    _fd25_tpl = np.zeros((20, 20, 3), dtype=np.uint8)
    cv2.rectangle(_fd25_tpl, (5, 5), (15, 15), (200, 200, 200), -1)
    _fd25_b64 = img_to_b64(_fd25_tpl)

    _fd25_rule = Rule(
        id="rule_fd25",
        name="FD測試",
        enabled=True,
        steps=[
            Step(
                type="match_image",
                params={
                    "template": "",
                    "template_data": _fd25_b64,
                    "threshold": 0.99,
                    "on_fail": {
                        "action": "notify",
                        "message": "FD timeout expired",
                        "fail_duration_sec": 5.0,
                    },
                },
            ),
            Step(
                type="detect",
                params={
                    "text": "不該執行",
                    "match_mode": "fuzzy",
                    "on_fail": "stop",
                },
            ),
        ],
    )

    _fd25_blank = np.zeros((100, 100, 3), dtype=np.uint8)
    _fd25_rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    _fd25_ctx = StepContext(img=_fd25_blank, rect=_fd25_rect)

    _fd25_detect_calls = [0]
    _fd25_orig_ocr = ml._ocr_region

    def _fd25_count_ocr(*a, **kw):
        _fd25_detect_calls[0] += 1
        return []

    ml._ocr_region = _fd25_count_ocr

    _fd25_warn_calls = [0]
    _fd25_orig_warn = ml.on_warning

    def _fd25_count_warn(msg):
        _fd25_warn_calls[0] += 1

    ml.on_warning = _fd25_count_warn

    ml._groups = [RuleGroup(id="fd_dummy", name="FD測試群組", rule_ids=["rule_fd25"])]
    ml._fail_since.clear()
    ml._active_group_ids = ["fd_dummy"]
    ml._group_queue_idx = 0
    ml._stop_event.clear()

    ml._run_rule(_fd25_rule, _fd25_blank, _fd25_rect, _fd25_ctx)

    assert _fd25_detect_calls[0] == 0
    assert "rule_fd25:0" in ml._fail_since
    assert not _fd25_ctx.triggered

    _fd25_ctx2 = StepContext(img=_fd25_blank, rect=_fd25_rect)
    ml._fail_since["rule_fd25:0"] = time.monotonic() - 10.0

    ml._run_rule(_fd25_rule, _fd25_blank, _fd25_rect, _fd25_ctx2)

    assert "rule_fd25:0" not in ml._fail_since
    assert _fd25_warn_calls[0] > 0
    assert "fd_dummy" not in ml._active_group_ids
    assert ml._stop_event.is_set()
    assert not _fd25_ctx2.triggered

    ml._ocr_region = _fd25_orig_ocr
    ml.on_warning = _fd25_orig_warn
    ml._stop_event.clear()
    ml._active_group_ids = []
    ml._groups = []


# ── on_fail advance ──


def test_on_fail_advance():
    ml = _make_ml()

    _adv_rule_A = Rule(
        id="rule_adv_A",
        name="Advance A",
        enabled=True,
        steps=[
            Step(
                type="detect",
                params={
                    "text": "GHOST",
                    "on_fail": {"action": "advance", "fail_duration_sec": 1.5},
                },
            ),
        ],
    )
    _adv_rule_B = Rule(
        id="rule_adv_B",
        name="Advance B",
        enabled=True,
        steps=[Step(type="wait", params={"ms": 0})],
    )
    ml._rules = [_adv_rule_A, _adv_rule_B]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="adv_group", name="ADV", rule_ids=["rule_adv_A", "rule_adv_B"], mode="loop")
    ]
    ml._active_group_ids = ["adv_group"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._fail_since.clear()
    ml._stop_event.clear()
    _adv_img = np.zeros((100, 100, 3), dtype=np.uint8)
    _adv_rect = {"x": 0, "y": 0, "w": 100, "h": 100}

    ml._ocr_region = lambda img, roi: []
    _adv_ctx = StepContext(img=_adv_img, rect=_adv_rect)
    ml._process_rules(_adv_img, _adv_rect)
    assert "rule_adv_A:0" in ml._fail_since
    assert ml._rule_in_group_ptr == 0

    ml._fail_since["rule_adv_A:0"] = time.monotonic() - 10.0
    ml._process_rules(_adv_img, _adv_rect)
    assert "rule_adv_A:0" not in ml._fail_since
    assert ml._rule_in_group_ptr == 1

    assert ml._rule_in_group_ptr == 1

    ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 0
    assert "rule_adv_A:0" not in ml._fail_since

    ml._process_rules(_adv_img, _adv_rect)
    assert "rule_adv_A:0" in ml._fail_since
    assert ml._rule_in_group_ptr == 0

    ml._active_group_ids = []


def test_log_sliding_window_rate_limit():
    ml = _make_ml()
    ml._action_log_ts = {}
    ml._logger.setLevel(logging.INFO)  # pytest 環境 root 預設 WARNING，需明確放行 INFO
    seen = []

    class _Probe(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    probe = _Probe()
    ml._logger.addHandler(probe)
    try:
        ml._log("規則 A 點擊 (1,2) 匹配「X」", dedup_key="a:click")
        ml._log("規則 A 點擊 (3,4) 匹配「Y」", dedup_key="a:click")
        assert seen == ["規則 A 點擊 (1,2) 匹配「X」"], "窗內不同內容同 key 應只留首筆"
        ml._action_log_ts["a:click"] = time.monotonic() - 5.0
        ml._log("規則 A 點擊 (5,6) 匹配「Z」", dedup_key="a:click")
        assert seen.count("規則 A 點擊 (5,6) 匹配「Z」") == 1, "超窗後應重新印出"
        ml._log("規則 B 按鍵「1」", dedup_key="b:key:1")
        assert seen.count("規則 B 按鍵「1」") == 1, "不同 key 互不干擾"
        ml._log("群組完成")
        assert seen.count("群組完成") == 1, "無 dedup_key 一律印出"
    finally:
        ml._logger.removeHandler(probe)


# ── _wait_window_recover（視窗遺失 → hwnd 重置）──


def test_wait_window_recover_resets_hwnd(monkeypatch):
    ml = _make_ml()
    ml._window_hwnd = 99999  # 模擬 stale hwnd（遊戲重啟前的舊 handle）
    lost = []
    recovered = []
    ml.on_window_lost = lambda: lost.append(True)
    ml.on_window_recovered = lambda: recovered.append(1)
    rects = iter([None, {"x": 0, "y": 0, "w": 100, "h": 100}])
    monkeypatch.setattr(_ml_mod, "get_window_rect", lambda title: next(rects))
    monkeypatch.setattr(_ml_mod.time, "sleep", lambda s: None)
    ml._wait_window_recover("測試視窗")
    # 進入輪詢前即重置，恢復後由 _loop 延遲解析取得新 hwnd
    assert ml._window_hwnd is None
    assert lost == [True], "應通知 GUI 視窗遺失"
    assert recovered == [1], "偵測到視窗重現應通知恢復"
    assert not ml._pause_event.is_set(), "偵測到視窗重現後應清除暫停"


def test_wait_window_recover_stops_on_stop_event(monkeypatch):
    ml = _make_ml()
    recovered = []
    ml.on_window_recovered = lambda: recovered.append(1)
    ml._stop_event.set()  # 已在停止流程，不應進入輪詢
    calls = []

    def _fail(title):
        calls.append(title)
        return None

    monkeypatch.setattr(_ml_mod, "get_window_rect", _fail)
    ml._wait_window_recover("測試視窗")
    assert calls == [], "stop 已設時不應再輪詢視窗"
    assert ml._window_hwnd is None
    assert recovered == [], "未恢復不應通知"


# ── _check_black_frame（後台全黑偵測）──


def _stub_screen_content(monkeypatch, results):
    _pipe = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
    assert _ml_mod._capture_pipeline is _pipe, "必須 patch 主循環引用的同一模組物件"
    calls = []

    def fake(title, hwnd):
        calls.append((title, hwnd))
        return results.pop(0) if results else None

    monkeypatch.setattr(_pipe, "screen_has_content", fake)
    return calls


def test_check_black_frame_verifies_only_after_sustained_black(monkeypatch):
    ml = _make_ml()
    now = [1000.0]
    monkeypatch.setattr(_ml_mod.time, "monotonic", lambda: now[0])
    calls = []
    ml.on_black_fail = lambda: calls.append(1)
    verified = _stub_screen_content(monkeypatch, [True])
    black = np.zeros((10, 10, 3), dtype=np.uint8)
    normal = np.full((10, 10, 3), 128, dtype=np.uint8)

    assert ml._check_black_frame(black, True) is True
    now[0] += _ml_mod._BLACK_VERIFY_SEC - 0.1
    assert ml._check_black_frame(black, True) is True
    assert verified == [], "未滿驗證時間不應交叉驗證"
    assert calls == []

    now[0] += 0.2
    assert ml._check_black_frame(black, True) is True
    assert len(verified) == 1, "滿 _BLACK_VERIFY_SEC 應驗證一次"
    assert calls == [1], "螢幕有畫面才通知（呈現由 GUI 層決定）"

    now[0] += _ml_mod._BLACK_VERIFY_SEC * 2
    assert ml._check_black_frame(black, True) is True
    assert len(verified) == 1, "同一黑幕期不重複驗證"
    assert calls == [1], "黑幕期內不重複通知"

    assert ml._check_black_frame(normal, True) is False
    assert ml._black_since is None and ml._black_warned is False, "正常幀應歸零"


def test_check_black_frame_retries_until_screen_has_content(monkeypatch):
    ml = _make_ml()
    now = [1000.0]
    monkeypatch.setattr(_ml_mod.time, "monotonic", lambda: now[0])
    calls = []
    ml.on_black_fail = lambda: calls.append(1)
    verified = _stub_screen_content(monkeypatch, [False, None, True])
    black = np.zeros((10, 10, 3), dtype=np.uint8)

    ml._check_black_frame(black, True)
    now[0] += _ml_mod._BLACK_VERIFY_SEC
    ml._check_black_frame(black, True)
    assert calls == [], "螢幕也黑（黑幕過場）不應通知"
    now[0] += _ml_mod._BLACK_VERIFY_SEC
    ml._check_black_frame(black, True)
    assert calls == [], "無法判定不應通知"
    now[0] += _ml_mod._BLACK_VERIFY_SEC
    ml._check_black_frame(black, True)
    assert calls == [1], "後續驗證到畫面才通知"
    assert len(verified) == 3


def test_check_black_frame_skips_foreground():
    ml = _make_ml()
    black = np.zeros((10, 10, 3), dtype=np.uint8)
    ml._black_since = 123.0
    assert ml._check_black_frame(black, False) is False
    assert ml._black_since is None, "前景模式不掃描、不累計"


def test_set_window_resets_black_state(monkeypatch):
    ml = _make_ml()
    ml._black_since = 123.0
    ml._black_warned = True
    ml._black_next_verify = 456.0
    ml._black_logged = True
    monkeypatch.setattr(
        _ml_mod, "get_window_rect", lambda title: {"x": 0, "y": 0, "w": 10, "h": 10}
    )
    monkeypatch.setattr(_ml_mod, "get_window_hwnd_orig", lambda title: 42)
    monkeypatch.setattr(_ml_mod, "get_dpi_scaling_factor", lambda hwnd: 1.0)
    assert ml.set_window("新視窗") is True
    assert ml._black_since is None and ml._black_warned is False, "換視窗應重置黑幕狀態"


# ── _report_bg_failure（後台注入失敗回報）──


def _make_frida_ml(monkeypatch, err="boom"):
    """frida 模式 + 失敗環境的 MainLoop，回傳 (ml, calls)。"""
    ml = _make_ml()
    calls = []
    ml.on_bg_fail = lambda: calls.append("fail")
    ml._config_store = type(
        "FakeConfigStore", (), {"get": lambda self, key="interaction_mode": "frida"}
    )()
    _bg = load_sibling("bg_input", "core/16_bg_input.py")
    monkeypatch.setattr(_bg, "last_error", lambda: err)
    monkeypatch.setattr(_ml_mod.time, "monotonic", lambda: 1000.0)
    ml._send_click = lambda *a, **k: False
    ml._send_key = lambda k: False
    return ml, calls


def test_report_bg_failure_throttled(monkeypatch):
    ml, calls = _make_frida_ml(monkeypatch)
    clock = {"t": 1000.0}
    monkeypatch.setattr(_ml_mod.time, "monotonic", lambda: clock["t"])
    ml._report_bg_failure()
    ml._report_bg_failure()
    assert len(calls) == 1, "節流窗內只觸發一次"
    clock["t"] += 31.0
    ml._report_bg_failure()
    assert len(calls) == 2, "超窗後重新觸發"


def test_report_bg_failure_silent_without_error(monkeypatch):
    ml, calls = _make_frida_ml(monkeypatch, err="")
    ml._report_bg_failure()
    assert calls == [], "last_error 空字串（無失敗）不應觸發"


def test_click_and_key_failures_route_to_on_bg_fail(monkeypatch):
    ml, calls = _make_frida_ml(monkeypatch)
    rule = Rule(id="r_bg", name="背景測試", enabled=True, steps=[])
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    ml._handle_click({"target": "custom", "x": 0.5, "y": 0.5, "button": "left"}, ctx, rule)
    assert calls == ["fail"], "click 後台失敗應觸發 on_bg_fail"
    ml._handle_key({"key": "Escape"}, ctx, rule)
    assert calls == ["fail"], "節流窗內 key 失敗不重複觸發，但不得拋例外"


# ── on_fail skip 越界＝結束本規則（與測試預覽 _dead_after 同語義）──


def _run_skip_rule(ml, skip_to):
    """3 步規則：第 0 步文字偵測必敗（mock OCR 回空）→ skip；回傳實際執行的步驟索引。"""
    blank = np.zeros((10, 10, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    rule = Rule(
        id=f"r_skip_{skip_to}",
        name="跳轉測試",
        enabled=True,
        steps=[
            Step(
                "detect",
                {
                    "text": "zzz-never-present",
                    "on_fail": {"action": "skip", "skip_to": skip_to},
                },
            ),
            Step("wait", {"ms": 0}),
            Step("wait", {"ms": 0}),
        ],
    )
    executed = []
    orig_run_step = ml._run_step
    orig_ocr_region = ml._ocr_region

    def _record(step, ctx, _rule, _o=orig_run_step, _e=executed):
        _e.append(ctx.step_idx)
        return _o(step, ctx, _rule)

    ml._ocr_region = lambda *a, **kw: []  # 永遠沒命中 → detect 走 on_fail
    ml._run_step = _record
    try:
        ml._run_rule(rule, blank, rect, StepContext(img=blank, rect=rect))
    finally:
        ml._run_step = orig_run_step
        ml._ocr_region = orig_ocr_region
    return executed


def test_skip_to_end_of_rule():
    ml = _make_ml()
    for skip_to in (3, 9999):  # ==len 與舊 sentinel 都視為跳到結尾
        executed = _run_skip_rule(ml, skip_to)
        assert executed == [0], f"skip_to={skip_to} 應結束本規則，實際執行: {executed}"


def test_skip_to_valid_step_still_jumps():
    ml = _make_ml()
    executed = _run_skip_rule(ml, 2)
    assert executed == [0, 2], f"合法 skip 應跳到該步並執行，實際: {executed}"


# ── verify 逾時日誌帶總耗時＋阻塞計數分離 ──


def test_verify_timeout_logs_total_and_splits_counters(monkeypatch):
    ml = _make_ml()
    ml._logger.setLevel(logging.INFO)
    blank = np.zeros((10, 10, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    monkeypatch.setattr(_ml_mod, "capture_frame", lambda *a, **k: blank)
    monkeypatch.setattr(_ml_mod, "get_window_rect", lambda title: rect)
    ml._check_verify_condition = lambda *a, **k: False  # 永不命中 → 走逾時
    seen = []

    class _Probe(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    probe = _Probe()
    ml._logger.addHandler(probe)
    try:
        rule = Rule(
            id="r_verify_timeout",
            name="驗證逾時",
            enabled=True,
            steps=[
                Step(
                    "click",
                    {
                        "target": "custom",
                        "x": 0.5,
                        "y": 0.5,
                        "after_delay_ms": 0,
                        "verify": {
                            "type": "detect",
                            "text": "zzz",
                            "timeout_ms": 300,
                            "poll_interval_ms": 50,
                            "retries": 0,
                            "on_fail": {"action": "advance"},
                        },
                    },
                ),
            ],
        )
        ml._run_rule(rule, blank, rect, StepContext(img=blank, rect=rect))
    finally:
        ml._logger.removeHandler(probe)
    assert any("共耗時" in m for m in seen), f"逾時行應帶總耗時: {seen}"
    assert ml._verify_blocked_ms >= 200, f"阻塞應累計輪詢耗時: {ml._verify_blocked_ms:.0f}ms"
    assert ml._frame_waited_ms == 0, "驗證等待不得再計入刻意等待（避免重複扣除）"


def test_poll_verify_refreshes_only_first_frame(monkeypatch):
    ml = _make_ml()
    blank = np.zeros((10, 10, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    monkeypatch.setattr(_ml_mod, "get_window_rect", lambda title: rect)
    fresh_flags = []

    def fake_capture(*_args, fresh=False, **_kwargs):
        fresh_flags.append(fresh)
        return None if fresh else blank

    ml._capture = fake_capture
    ml._check_verify_condition = lambda *a, **k: True

    res = ml._poll_verify({"timeout_ms": 500, "poll_interval_ms": 5})

    assert res == "success"
    assert fresh_flags[0] is True
    assert all(flag is False for flag in fresh_flags[1:]), fresh_flags


def test_verify_without_any_frame_does_not_rerun_action(monkeypatch):
    ml = _make_ml()
    blank = np.zeros((10, 10, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    monkeypatch.setattr(_ml_mod, "get_window_rect", lambda title: rect)
    monkeypatch.setattr(ml, "_capture", lambda *a, **k: None)
    executed = []

    def fake_run_step(step, ctx, rule):
        executed.append(step.type)
        return StepResult("continue")

    monkeypatch.setattr(ml, "_run_step", fake_run_step)
    rule = Rule(
        id="r_no_frame",
        name="取不到畫面",
        enabled=True,
        steps=[
            Step(
                "click",
                {
                    "target": "custom",
                    "x": 0.5,
                    "y": 0.5,
                    "after_delay_ms": 0,
                    "verify": {
                        "type": "detect",
                        "text": "zzz",
                        "timeout_ms": 50,
                        "poll_interval_ms": 1,
                        "retries": 2,
                        "retry_delay_ms": 0,
                        "on_fail": {"action": "advance"},
                    },
                },
            ),
        ],
    )

    ml._run_rule(rule, blank, rect, StepContext(img=blank, rect=rect))

    assert executed == ["click"], f"取不到畫面不應重跑動作: {executed}"


# ── Preflight 整合測試（Phase C-2a-1）────────────────────────────────────
#
# 驗證 MainLoop 端的 Preflight 整合行為：
#   - BLOCKED 必須是明確 outcome，不得用 ctx.force_advance 偽裝
#   - Sequential 遇 BLOCKED 必須推進 group pointer，且不得標記完成
#   - Parallel / Background 的 BLOCKED 不得中斷後續 Rule、不得標記完成
#   - Cache 以 Rule 物件 identity + fingerprint 為基礎，background 與一般規則隔離
#   - fingerprint 取得失敗時必須重跑 Preflight，不得沿用舊結果
#   - _load_rules() 必須清除 Cache
#
# Preflight 自身的單元測試另見 tests/test_rule_preflight.py（此處不重複）。
#
# 型別注意：Preflight 與 fingerprint 都以「正式載入路徑的 Step class object」
# （load_sibling("rule_models", ...) 的共用模組實例）做判定；本檔頂端已改用同一份
# Rule/Step/RuleGroup，因此兩邊判定基準一致，不會出現「Preflight 判定合法、
# fingerprint 卻回 None」的靜默失效。


def _setup_rules(
    ml, rules, rule_ids, group_order="sequential", group_enabled=True, group_mode="once"
):
    """把 ml 設定成單一群組、pointer 由 0 起算的排程狀態。"""
    ml._rules = list(rules)
    ml._rule_map = {r.id: r for r in rules}
    ml._groups = [
        RuleGroup(
            id="g1",
            name="g1",
            rule_ids=rule_ids,
            order=group_order,
            enabled=group_enabled,
            mode=group_mode,
        )
    ]
    ml._active_group_ids = ["g1"]
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._rule_completed.clear()
    ml._last_active_rule_id = None
    ml._process_counter = 0


def _blocked_rule(rule_id="A", name="Blocked"):
    """Preflight 會擋下的規則：detect 的關鍵字是空字串。"""
    return Rule(
        id=rule_id,
        name=name,
        enabled=True,
        steps=[Step(type="detect", params={"text": ""})],
    )


def _acting_rule(rule_id="B", name="Next"):
    """可觸發的規則：custom click（測試中 _send_click 已 stub，不會真的送滑鼠）。"""
    return Rule(
        id=rule_id,
        name=name,
        enabled=True,
        steps=[Step(type="click", params={"target": "custom", "x": 0.5, "y": 0.5})],
    )


def _blank_frame():
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    return img, rect


def test_preflight_blocked_sequential_advances_pointer():
    """Sequential：BLOCKED 必須推進 group pointer，且不得標記完成。"""
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    nxt = _acting_rule("B", "Next")
    _setup_rules(ml, [blocked, nxt], ["A", "B"])
    img, rect = _blank_frame()

    ml._process_rules(img, rect)

    # 第一幀只評估 A：A 被 BLOCKED → pointer 推進到 B，且不得標記完成
    assert ml._rule_in_group_ptr == 1
    assert ml._rule_completed == set()
    assert ml._process_counter == 1

    # 第二幀評估 B：BLOCKED 沒有讓整組停下來
    ml._process_rules(img, rect)
    assert ml._process_counter == 2
    assert ml._rule_completed == {"B"}


def test_preflight_blocked_parallel_does_not_stop_following_rule():
    """Parallel：BLOCKED 不得中斷後續 Rule，也不得標記完成。"""
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    nxt = _acting_rule("B", "Next")
    _setup_rules(ml, [blocked, nxt], ["A", "B"], group_order="parallel")
    img, rect = _blank_frame()

    ml._process_rules(img, rect)

    # A 被 BLOCKED，但 B 仍被評估並完成
    assert ml._process_counter == 2
    assert ml._rule_completed == {"B"}
    assert ml._last_active_rule_id == "B"
    # parallel 群組不使用 group pointer 推進
    assert ml._rule_in_group_ptr == 0


def test_preflight_background_blocked_is_not_marked_completed():
    """Background：BLOCKED 的背景規則不得標記完成，也不得影響一般規則。"""
    ml = _ml_with_chrome()
    blocked_bg = Rule(
        id="B",
        name="Bg",
        enabled=True,
        background=True,
        steps=[Step(type="detect", params={"text": ""})],
    )
    normal = _acting_rule("N", "Normal")
    _setup_rules(ml, [blocked_bg, normal], ["N"])
    img, rect = _blank_frame()

    ml._process_rules(img, rect)

    # 背景規則評估一次 + 群組內一般規則評估一次
    assert ml._process_counter == 2
    assert "B" not in ml._rule_completed
    assert ml._rule_completed == {"N"}


def test_preflight_cache_respects_rule_object_identity():
    """Cache 以 Rule 物件 identity 為基礎：內容相同但物件不同者不得共用。"""
    ml = _make_ml()
    rule_a = Rule(
        id="X",
        name="X",
        enabled=True,
        steps=[Step(type="detect", params={"text": "hello"})],
    )
    rule_b = Rule(
        id="X",
        name="X",
        enabled=True,
        steps=[Step(type="detect", params={"text": "hello"})],
    )
    rule_c = Rule(
        id="Y",
        name="Y",
        enabled=True,
        steps=[Step(type="detect", params={"text": "hello"})],
    )

    ml._preflight_cache.clear()
    ml._preflight_notified.clear()

    assert ml._preflight_result(rule_a, background=False) is None
    assert ml._preflight_result(rule_b, background=False) is None
    assert ml._preflight_result(rule_c, background=False) is None

    # 三個物件各自一筆 cache，key 的第一段就是 id(rule)
    assert len(ml._preflight_cache) == 3
    assert {key[0] for key in ml._preflight_cache} == {id(rule_a), id(rule_b), id(rule_c)}

    # 同一物件重複查詢 → 命中既有 cache，不新增項目
    assert ml._preflight_result(rule_a, background=False) is None
    assert len(ml._preflight_cache) == 3

    # cache 保存的是同一個 Rule 物件參照（identity 而非內容比對）
    fp_a = ml._preflight_fingerprint(rule_a, False)
    assert fp_a is not None
    entry = ml._preflight_cache[(id(rule_a), False, fp_a)]
    assert entry[0] is rule_a


def test_preflight_blocked_cache_hit_does_not_duplicate_log(monkeypatch):
    """BLOCKED 的規則第二次查詢必須命中 Cache，不得重新進入 BLOCKED 記錄流程。

    以 _record_preflight_block() 的呼叫次數判定，而不是日誌行數：
    日誌行數會被 1 秒節流掩蓋 —— Cache 完全失效時也可能只有一行日誌，
    只看行數的斷言沒有鑑別力（見 test_preflight_cache_hit_assertion_is_discriminating）。
    """
    ml = _make_ml()
    blocked = _blocked_rule("B", "Blocked")
    ml._preflight_cache.clear()
    ml._preflight_notified.clear()

    record_calls: list[str] = []
    original_record = ml._record_preflight_block

    def spy_record(rule, result, background):
        record_calls.append(rule.id)
        return original_record(rule, result, background)

    monkeypatch.setattr(ml, "_record_preflight_block", spy_record)

    # 第一次查詢：判定為 BLOCKED 並記錄一次
    first = ml._preflight_result(blocked, background=False)
    assert first is _ml_mod.RuleRunOutcome.BLOCKED
    assert len(record_calls) == 1

    # 第二次查詢：同一個 Rule、同一個 fingerprint → 命中 Cache，不得再記錄一次
    second = ml._preflight_result(blocked, background=False)
    assert second is _ml_mod.RuleRunOutcome.BLOCKED
    assert len(record_calls) == 1, "第二次查詢必須命中 Cache，不得再次進入 BLOCKED 記錄流程"

    # Cache 內確實存在對應 entry，且指向同一個 Rule 物件
    fp = ml._preflight_fingerprint(blocked, False)
    assert fp is not None
    entry = ml._preflight_cache[(id(blocked), False, fp)]
    assert entry[0] is blocked
    assert entry[3].status == "blocked"


def test_preflight_cache_hit_assertion_is_discriminating(monkeypatch):
    """反向驗證：停用 Cache lookup 後，第二次查詢必須再次進入 BLOCKED 記錄流程。

    確保 test_preflight_blocked_cache_hit_does_not_duplicate_log 具有鑑別力：
    否則即使 Cache 命中路徑失效（只靠 1 秒日誌節流），測試仍會綠燈。
    monkeypatch 於測試結束後自動還原，不污染其他測試。
    """
    ml = _make_ml()
    blocked = _blocked_rule("B", "Blocked")
    ml._preflight_cache.clear()
    ml._preflight_notified.clear()

    record_calls: list[str] = []
    original_record = ml._record_preflight_block

    def spy_record(rule, result, background):
        record_calls.append(rule.id)
        return original_record(rule, result, background)

    monkeypatch.setattr(ml, "_record_preflight_block", spy_record)
    # 停用 Cache lookup → 強制每次都重新判定（僅限本測試範圍）
    monkeypatch.setattr(ml, "_preflight_lookup", lambda *args, **kwargs: None)

    assert ml._preflight_result(blocked, background=False) is _ml_mod.RuleRunOutcome.BLOCKED
    assert ml._preflight_result(blocked, background=False) is _ml_mod.RuleRunOutcome.BLOCKED
    assert len(record_calls) == 2, "Cache 失效時第二次查詢必須再次進入 BLOCKED 記錄流程"


def test_preflight_load_rules_clears_cache():
    """_load_rules() 必須清除 Cache（規則重載後舊 fingerprint 一律失效）。"""
    ml = _make_ml()
    ml._preflight_cache["dummy"] = "invalid"
    ml._preflight_notified["dummy"] = 0.0
    ml._preflight_last_fingerprint[1] = "invalid"

    old_path = ml._rules_path
    old_rules = ml._rules
    old_rule_map = ml._rule_map
    old_groups = ml._groups
    try:
        ml._rules_path = "missing_task"
        with ml._rules_lock:
            ml._load_rules()
    finally:
        ml._rules_path = old_path
        ml._rules = old_rules
        ml._rule_map = old_rule_map
        ml._groups = old_groups

    assert ml._preflight_cache == {}
    assert ml._preflight_notified == {}
    assert ml._preflight_last_fingerprint == {}


def test_preflight_fingerprint_failure_does_not_cache_old_result(monkeypatch):
    """fingerprint 取得失敗時必須重跑 Preflight，不得沿用舊結果。"""
    ml = _make_ml()
    bad = _blocked_rule("BAD", "BAD")
    ok = Rule(
        id="OK",
        name="OK",
        enabled=True,
        steps=[Step(type="detect", params={"text": "hello"})],
    )

    # 模擬 fingerprint 取得失敗（規則物件異常等情況）
    monkeypatch.setattr(ml, "_preflight_fingerprint", lambda *args, **kwargs: None)

    ml._preflight_cache.clear()
    ml._preflight_notified.clear()

    # 沒有 fingerprint 一樣要重新判定 BLOCKED
    assert ml._preflight_result(bad, background=False) is _ml_mod.RuleRunOutcome.BLOCKED
    assert ml._preflight_result(ok, background=False) is None

    # fingerprint 失敗 → 不寫入 cache（下次仍會重跑）
    assert ml._preflight_cache == {}


# ── F-03／NEW-B：BLOCKED 使用者可見性、去重與背景隔離 ─────────────────────


def _blocked_entries(ml):
    return [e for e in ml._execution_log if e.get("result") == "blocked"]


def test_blocked_foreground_warns_once_across_frames():
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    healthy = _acting_rule("B", "Next")
    _setup_rules(ml, [blocked, healthy], ["A", "B"], group_mode="loop")
    img, rect = _blank_frame()

    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    for _ in range(3):
        ml._process_rules(img, rect)

    assert len(warnings) == 1, f"BLOCKED 應只通知一次：{warnings}"
    assert "Blocked" in warnings[0]
    entries = _blocked_entries(ml)
    assert len(entries) == 1
    assert entries[0]["step_type"] == "preflight"
    assert entries[0]["rule_name"] == "Blocked"


def test_blocked_background_logs_without_toast():
    ml = _ml_with_chrome()
    blocked_bg = Rule(
        id="BG",
        name="Bg",
        enabled=True,
        background=True,
        steps=[Step(type="detect", params={"text": ""})],
    )
    normal = _acting_rule("N", "Normal")
    _setup_rules(ml, [blocked_bg, normal], ["N"])
    img, rect = _blank_frame()

    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    ml._process_rules(img, rect)
    ml._process_rules(img, rect)

    assert not warnings, "背景 BLOCKED 不得呼叫 on_warning"
    assert len(_blocked_entries(ml)) == 1


def test_blocked_notification_repeats_after_fingerprint_change():
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_mode="loop")
    img, rect = _blank_frame()
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    ml._process_rules(img, rect)
    assert len(warnings) == 1
    # 問題改變（fp 不同、仍 BLOCKED）：允許再次通知
    blocked.steps[0].params["text"] = "   "
    ml._process_rules(img, rect)
    assert len(warnings) == 2
    # 問題未變：不再通知
    ml._process_rules(img, rect)
    assert len(warnings) == 2


def test_blocked_notification_repeats_after_reload():
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_mode="loop")
    img, rect = _blank_frame()
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    ml._process_rules(img, rect)
    assert len(warnings) == 1

    old_path = ml._rules_path
    try:
        # 正式路徑：儲存後 GUI 會呼叫 reload_rules（內含 _load_rules，後者統一重設
        # preflight 與執行日誌去重）；載入失敗保留舊規則，並以 on_warning 通知 → 清掉只計 BLOCKED 訊息
        ml._rules_path = "missing_task"
        ml.reload_rules()
    finally:
        ml._rules_path = old_path
    warnings.clear()
    _setup_rules(ml, [blocked], ["A"])
    ml._process_rules(img, rect)
    assert len(warnings) == 1, "reload 後允許再次通知"
    assert len(_blocked_entries(ml)) == 2


def test_load_rules_direct_call_resets_log_dedup(tmp_path):
    """GUI save 路徑（save_task_with_groups → _load_rules）：

    reload 後同一 BLOCKED 問題應可再產生新的 execution log 列；
    execution_log deque 的舊歷史紀錄必須保留。
    """
    _SER = load_sibling("rule_serialization", "core/rule_serialization.py")
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_mode="loop")
    img, rect = _blank_frame()
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    ml._process_rules(img, rect)
    assert len(_blocked_entries(ml)) == 1
    history_before = list(ml._execution_log)

    # 寫入真實檔案後 reload（模擬 GUI 存檔路徑，規則從磁碟重建為新物件）
    p = tmp_path / "task.json"
    grp = RuleGroup(
        id="g1", name="g1", rule_ids=["A"], order="sequential", enabled=True, mode="loop"
    )
    assert _SER.save_task_with_groups([blocked], [grp], str(p)) is True
    ml._rules_path = str(p)
    ml._load_rules()

    history_after = list(ml._execution_log)
    assert history_after[: len(history_before)] == history_before, "reload 不得清空歷史"

    ml._process_rules(img, rect)
    entries = _blocked_entries(ml)
    assert len(entries) == 2, "reload 後同問題應可再記錄一列"
    assert len(warnings) == 2, "reload 後允許再次通知（去重狀態一併重建）"


def test_load_rules_resets_completed_log_throttle():
    """reload 後 completed 的 1 秒節流應一併重置（與 reload_rules 語義一致）。"""
    ml = _make_ml()
    assert len(ml._execution_log) == 0

    ml._log_exec("R", -1, "completed", "completed")
    assert len(ml._execution_log) == 1
    # 1 秒節流內：不再記錄
    ml._log_exec("R", -1, "completed", "completed")
    assert len(ml._execution_log) == 1

    old_path = ml._rules_path
    try:
        ml._rules_path = "missing_task"
        ml._load_rules()
    finally:
        ml._rules_path = old_path

    ml._log_exec("R", -1, "completed", "completed")
    assert len(ml._execution_log) == 2, "reload 後 completed 節流應重置"


def test_blocked_fp_none_notifies_once(monkeypatch):
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_mode="loop")
    img, rect = _blank_frame()
    monkeypatch.setattr(ml, "_preflight_fingerprint", lambda *a, **k: None)
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    for _ in range(3):
        ml._process_rules(img, rect)

    assert len(warnings) == 1, f"fp=None 不得每幀通知：{warnings}"
    assert len(_blocked_entries(ml)) == 1


def test_blocked_fp_none_renotifies_on_problem_change(monkeypatch):
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_mode="loop")
    img, rect = _blank_frame()
    monkeypatch.setattr(ml, "_preflight_fingerprint", lambda *a, **k: None)
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    ml._process_rules(img, rect)
    assert len(warnings) == 1
    ml._process_rules(img, rect)
    assert len(warnings) == 1, "同規則同問題不得重複通知"
    # 問題分類改變：應再次通知
    blocked.steps[0].params["text"] = 123  # empty_detect_text → invalid_detect_text
    ml._process_rules(img, rect)
    assert len(warnings) == 2


# ── NEW-C：Parallel Once 全 BLOCKED 保持等待（不推進 queue、不假完成）───────


def test_parallel_all_blocked_keeps_queue_waiting():
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_order="parallel")
    img, rect = _blank_frame()
    ml._stop_event.clear()
    warnings: list[str] = []
    ml.on_warning = lambda msg: warnings.append(msg)

    for _ in range(3):
        ml._process_rules(img, rect)

    assert ml._group_queue_idx == 0, "全 BLOCKED 不得推進 queue"
    assert ml._rule_completed == set(), "BLOCKED 不得計入 completed"
    assert not ml._stop_event.is_set(), "BLOCKED 不得觸發停止"
    assert len(warnings) == 1, "等待中只通知一次"
    assert len(_blocked_entries(ml)) == 1


def test_parallel_blocked_recovers_after_reload(monkeypatch):
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    _setup_rules(ml, [blocked], ["A"], group_order="parallel")
    img, rect = _blank_frame()
    ml._process_rules(img, rect)
    assert ml._group_queue_idx == 0

    # 修復（換成可執行規則，id 相同）並 reload：queue 仍從原位繼續
    fixed = _acting_rule("A", "Blocked")
    grp = RuleGroup(id="g1", name="g1", rule_ids=["A"], order="parallel", enabled=True)
    monkeypatch.setattr(_ml_mod, "load_rules", lambda path: [fixed])
    monkeypatch.setattr(_ml_mod, "load_groups", lambda path: [grp])
    ml.reload_rules()

    ml._process_rules(img, rect)
    assert ml._group_queue_idx == 1, "修復並 reload 後，Parallel Once 應照常推進"
    assert "A" in ml._rule_completed


def test_parallel_partial_blocked_healthy_rule_still_runs():
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    healthy = _acting_rule("B", "Next")
    _setup_rules(ml, [blocked, healthy], ["A", "B"], group_order="parallel")
    img, rect = _blank_frame()
    ml._stop_event.clear()

    ml._process_rules(img, rect)

    assert "B" in ml._rule_completed, "健康規則不受 BLOCKED 影響"
    assert "A" not in ml._rule_completed
    # once 語義：只有健康規則觸發才推進 queue
    assert ml._group_queue_idx == 1


# ── F-07：Preflight gate 鑑別力（spy _run_step）─────────────────────────────


def test_blocked_background_rule_never_executes_steps(monkeypatch):
    ml = _ml_with_chrome()
    blocked_bg = Rule(
        id="BG",
        name="Bg",
        enabled=True,
        background=True,
        steps=[Step(type="detect", params={"text": ""})],
    )
    healthy = _acting_rule("N", "Normal")
    _setup_rules(ml, [blocked_bg, healthy], ["N"])
    img, rect = _blank_frame()

    calls: list[str] = []
    original_run_step = ml._run_step

    def spy_run_step(step, ctx, rule):
        calls.append(rule.id)
        return original_run_step(step, ctx, rule)

    monkeypatch.setattr(ml, "_run_step", spy_run_step)
    ml._process_rules(img, rect)

    assert "BG" not in calls, "BLOCKED 背景規則不得執行任何步驟"
    assert "N" in calls, "健康規則必須正常執行"


def test_blocked_parallel_rule_never_executes_steps(monkeypatch):
    ml = _ml_with_chrome()
    blocked = _blocked_rule("A", "Blocked")
    healthy = _acting_rule("B", "Next")
    _setup_rules(ml, [blocked, healthy], ["A", "B"], group_order="parallel")
    img, rect = _blank_frame()

    calls: list[str] = []
    original_run_step = ml._run_step

    def spy_run_step(step, ctx, rule):
        calls.append(rule.id)
        return original_run_step(step, ctx, rule)

    monkeypatch.setattr(ml, "_run_step", spy_run_step)
    ml._process_rules(img, rect)

    assert "A" not in calls, "BLOCKED 並行規則不得執行任何步驟"
    assert "B" in calls, "健康規則必須正常執行"
    assert ml._group_queue_idx == 1, "只有健康規則觸發，once 群組照常推進"
    assert "A" not in ml._rule_completed


def test_blocked_parallel_all_blocked_no_step_execution(monkeypatch):
    ml = _ml_with_chrome()
    blocked_a = _blocked_rule("A", "BlockedA")
    blocked_b = _blocked_rule("B", "BlockedB")
    _setup_rules(ml, [blocked_a, blocked_b], ["A", "B"], group_order="parallel")
    img, rect = _blank_frame()

    calls: list[str] = []

    def spy_run_step(step, ctx, rule):
        calls.append(rule.id)
        raise AssertionError("BLOCKED 規則不得進入 _run_step")

    monkeypatch.setattr(ml, "_run_step", spy_run_step)
    ml._process_rules(img, rect)

    assert calls == [], "全 BLOCKED 群組不得執行任何步驟"
    assert ml._group_queue_idx == 0
    assert ml._rule_completed == set()


# ── E2-A1：Stop 控制流程（M1 / M2 / M5 / M6）────────────────────────────────
#
# 全域停止（_stop_event 已設）必須是 RuleRunOutcome.STOPPED：不計完成、不推進
# pointer / queue / round，也不再執行下一條規則；局部終止（on_fail=stop 等）
# 仍維持「本規則結束、下一幀重試」的原語意，不得升級為全域停止。


def test_sequential_global_stop_does_not_complete_or_advance():
    """M1/M2：click 後收到全域停止，不送後續按鍵、不計完成、不推進 pointer。"""
    ml = _ml_with_chrome()
    rule = Rule(
        id="A",
        name="StopMid",
        enabled=True,
        steps=[
            Step("click", {"target": "custom", "x": 0.5, "y": 0.5}),
            Step("key", {"key": "space"}),
        ],
    )
    nxt = _acting_rule("B", "Next")
    _setup_rules(ml, [rule, nxt], ["A", "B"])
    img, rect = _blank_frame()
    keys: list[str] = []

    def _click_then_stop(*_a, **_k):
        ml._stop_event.set()
        return True

    ml._send_click = _click_then_stop
    ml._send_key = lambda k, *_a, **_k: keys.append(k) or True

    ml._process_rules(img, rect)

    assert keys == [], "停止後不得再送出後續按鍵"
    assert ml._rule_completed == set(), "全域停止不得計為 completed"
    assert ml._rule_in_group_ptr == 0, "全域停止不得推進 pointer"
    assert ml._group_rounds_completed == {}, "全域停止不得推進 round count"
    assert ml._last_active_rule_id is None


def test_sequential_global_stop_blocks_next_rule_on_next_frame():
    """M1/M2：停止後下一幀不得改跑下一條規則（不得假完成推進）。"""
    ml = _ml_with_chrome()
    stopper = Rule(
        id="A",
        name="Stopper",
        enabled=True,
        steps=[Step("click", {"target": "custom", "x": 0.5, "y": 0.5})],
    )
    nxt = _acting_rule("B", "Next")
    _setup_rules(ml, [stopper, nxt], ["A", "B"])
    img, rect = _blank_frame()
    clicks: list[str] = []

    def _click(*_a, **_k):
        clicks.append("A")
        ml._stop_event.set()
        return True

    ml._send_click = _click

    ml._process_rules(img, rect)
    ml._process_rules(img, rect)

    assert clicks == ["A"], "停止後不得再執行任何規則"
    assert ml._rule_in_group_ptr == 0
    assert ml._rule_completed == set()


def test_parallel_global_stop_skips_remaining_rules():
    """M1/M2：Parallel 全域停止後不得執行同群組後續 Rule，也不得假完成推進。"""
    ml = _ml_with_chrome()
    _setup_rules(
        ml,
        [_acting_rule("A", "A"), _acting_rule("B", "B")],
        ["A", "B"],
        group_order="parallel",
    )
    img, rect = _blank_frame()
    clicks: list[str] = []

    def _click(*_a, **_k):
        clicks.append("x")
        if len(clicks) == 1:
            ml._stop_event.set()
        return True

    ml._send_click = _click

    ml._process_rules(img, rect)

    assert len(clicks) == 1, "停止後不得執行同群組剩餘規則"
    assert ml._rule_completed == set()
    assert ml._group_queue_idx == 0, "停止不得推進 queue"


def test_background_global_stop_does_not_run_foreground():
    """M1/M2：Background 全域停止不得污染 Foreground 狀態或執行前景規則。"""
    ml = _ml_with_chrome()
    bg = Rule(
        id="BG",
        name="Bg",
        enabled=True,
        background=True,
        steps=[Step("click", {"target": "custom", "x": 0.5, "y": 0.5})],
    )
    fg = _acting_rule("A", "Foreground")
    _setup_rules(ml, [bg, fg], ["A"])
    img, rect = _blank_frame()
    clicks: list[str] = []
    keys: list[str] = []

    def _click(*_a, **_k):
        clicks.append("bg")
        ml._stop_event.set()
        return True

    ml._send_click = _click
    ml._send_key = lambda k, *_a, **_k: keys.append(k) or True

    ml._process_rules(img, rect)

    assert clicks == ["bg"], "背景停止後不得再執行前景規則"
    assert keys == []
    assert ml._rule_completed == set()
    assert ml._rule_in_group_ptr == 0


def test_local_on_fail_stop_is_not_global_stop():
    """局部 on_fail=stop 不得升級為全域 STOPPED：下一幀仍會重試同一條規則。"""
    ml = _ml_with_chrome()
    rule = Rule(
        id="A",
        name="LocalStop",
        enabled=True,
        steps=[Step("detect", {"text": "zzz-never-present", "on_fail": "stop"})],
    )
    _setup_rules(ml, [rule], ["A"])
    img, rect = _blank_frame()
    ml._ocr_region = lambda *_a, **_k: []  # 永遠沒命中 → 走 on_fail

    ml._process_rules(img, rect)

    assert not ml._stop_event.is_set(), "局部 stop 不得設 _stop_event"
    assert ml._rule_completed == set()
    assert ml._rule_in_group_ptr == 0
    assert ml._process_counter == 1

    ml._process_rules(img, rect)

    assert ml._process_counter == 2, "局部 stop 下一幀仍應重試"
    assert ml._rule_completed == set()


def test_notify_group_removal_does_not_skip_next_group_first_rule():
    """M5：G1 被 notify 移除後，G2 的第一條規則不得被 pointer advance 跳過。"""
    ml = _ml_with_chrome()
    a = _acting_rule("A", "A")
    b = Rule(
        id="B",
        name="NotifyStop",
        enabled=True,
        steps=[
            Step(
                "detect",
                {
                    "text": "zzz-never-present",
                    "on_fail": {"action": "notify", "message": "stop"},
                },
            )
        ],
    )
    c = _acting_rule("C", "C")
    d = _acting_rule("D", "D")
    ml._rules = [a, b, c, d]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(
            id="g1",
            name="G1",
            rule_ids=["A", "B"],
            order="sequential",
            enabled=True,
            mode="once",
        ),
        RuleGroup(
            id="g2",
            name="G2",
            rule_ids=["C", "D"],
            order="sequential",
            enabled=True,
            mode="once",
        ),
    ]
    ml._active_group_ids = ["g1", "g2"]
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._rule_completed.clear()
    ml._last_active_rule_id = None
    ml._process_counter = 0
    ml._stop_event.clear()
    ml._ocr_region = lambda *_a, **_k: []
    img, rect = _blank_frame()

    ml._process_rules(img, rect)  # A：觸發（ptr → B）
    ml._process_rules(img, rect)  # B：notify 移除 G1

    assert "g1" not in ml._active_group_ids
    assert ml._rule_in_group_ptr == 0, "群組移除後不得留下舊 pointer"
    assert ml._group_rounds_completed == {}, "群組移除不得計入完成回合"
    assert "B" not in ml._rule_completed

    ml._process_rules(img, rect)  # 應執行 G2 的 C，而不是跳過它

    assert "C" in ml._rule_completed, "不得跳過下一群組第一條規則"
    assert "D" not in ml._rule_completed, "C 完成後應推進到 D，而非直接跑 D"
    assert ml._rule_in_group_ptr == 1
    assert ml._group_rounds_completed == {}


def test_background_jump_does_not_move_foreground_pointer(monkeypatch):
    """M6：背景 jump 改寫 _rule_in_group_ptr 後必須還原，不得跳過前景規則。"""
    ml = _ml_with_chrome()
    bg = Rule(
        id="BG",
        name="Bg",
        enabled=True,
        background=True,
        steps=[Step("jump", {"rule_id": "C"})],
    )
    a = Rule(id="A", name="A", enabled=True, steps=[Step("wait", {"ms": 0})])
    c = _acting_rule("C", "C")
    ml._rules = [bg, a, c]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(
            id="g1",
            name="G1",
            rule_ids=["A", "C"],
            order="sequential",
            enabled=True,
            mode="once",
        )
    ]
    ml._active_group_ids = ["g1"]
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._rule_completed.clear()
    ml._last_active_rule_id = None
    ml._process_counter = 0
    img, rect = _blank_frame()

    calls: list[str] = []
    original_run_step = ml._run_step

    def spy_run_step(step, ctx, rule):
        calls.append(rule.id)
        return original_run_step(step, ctx, rule)

    monkeypatch.setattr(ml, "_run_step", spy_run_step)
    ml._process_rules(img, rect)

    assert "BG" in calls, "背景規則應執行"
    assert "A" in calls, "前景應從指標位置（A）開始"
    assert "C" not in calls, "背景 jump 不得把前景 pointer 移到 C"
    assert ml._rule_in_group_ptr == 0


def test_sequential_normal_completion_still_advances():
    """M2 對照組：正常完成仍照原行為計完成、推進 pointer 與回合。"""
    ml = _ml_with_chrome()
    _setup_rules(ml, [_acting_rule("A", "A"), _acting_rule("B", "B")], ["A", "B"])
    img, rect = _blank_frame()

    ml._process_rules(img, rect)
    assert ml._rule_in_group_ptr == 1
    assert ml._rule_completed == {"A"}

    ml._process_rules(img, rect)
    assert ml._rule_completed == {"A", "B"}
    assert ml._group_rounds_completed == {"g1": 1}
    assert ml._group_queue_idx == 1
