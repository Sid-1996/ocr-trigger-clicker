"""第一梯隊新功能測試：type_text / color_detect / 熱鍵解析。

涵蓋純邏輯部分（字元映射、顏色比對、normalize、preflight、熱鍵解析）
與 handler 層（以 stub 隔離真實輸入裝置，不碰真滑鼠/鍵盤）。
"""

import numpy as np
from conftest import make_main_loop as _make_ml

from _loader import load_sibling

RuleMig = load_sibling("rule_migration", "core/rule_migration.py")
Models = load_sibling("rule_models", "core/rule_models.py")
Preflight = load_sibling("rule_preflight", "core/rule_preflight.py")
BgInput = load_sibling("bg_input", "core/16_bg_input.py")
Hotkey = load_sibling("global_hotkey", "core/00_global_hotkey.py")
MainLoopMod = load_sibling("main_loop", "core/05_main_loop.py")

Rule = Models.Rule
Step = Models.Step


def _rule(steps):
    return Rule(id="r1", name="R", enabled=True, steps=steps)


def _ctx(img=None):
    if img is None:
        img = np.zeros((10, 10, 3), dtype=np.uint8)
    return MainLoopMod.StepContext(img=img, rect={"x": 0, "y": 0, "w": 10, "h": 10})


def _stubbed_loop():
    ml = _make_ml()
    ml._can_perform_action = lambda: True
    ml._is_tool_foreground = lambda: False
    return ml


# ── type_text ──────────────────────────────────────────────────────────


def test_type_text_handler_sends_and_continues():
    ml = _stubbed_loop()
    sent = []
    ml._send_type_text = lambda text: sent.append(text) or True
    ctx = _ctx()
    res = ml._handle_type_text({"text": "Hello"}, ctx, _rule([]))
    assert res.action == "continue"
    assert sent == ["Hello"]
    assert ctx.triggered is True


def test_type_text_empty_stops_without_sending():
    ml = _stubbed_loop()
    sent = []
    ml._send_type_text = lambda text: sent.append(text) or True
    res = ml._handle_type_text({"text": ""}, _ctx(), _rule([]))
    assert res.action == "stop"
    assert sent == []


def test_bg_char_map():
    assert BgInput._char_to_vk_shift("a") == (0x41, False)
    assert BgInput._char_to_vk_shift("A") == (0x41, True)
    assert BgInput._char_to_vk_shift("5") == (ord("5"), False)
    assert BgInput._char_to_vk_shift("!") == (ord("1"), True)
    assert BgInput._char_to_vk_shift("?") == (0xBF, True)
    assert BgInput._char_to_vk_shift(" ") == (0x20, False)
    assert BgInput._char_to_vk_shift("\n") == (0x0D, False)
    assert BgInput._char_to_vk_shift("中") is None


# ── color_detect ───────────────────────────────────────────────────────


def test_color_match_fraction_channel_order():
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    img[:] = [0, 0, 255]  # BGR 紅
    assert MainLoopMod._color_match_fraction(img, (255, 0, 0), 0) == 1.0
    # RGB 藍在 BGR 影像裡是 [255, 0, 0]，與純紅影像完全不符 → 通道順序有做對
    assert MainLoopMod._color_match_fraction(img, (0, 0, 255), 0) == 0.0
    img[5:] = [0, 255, 0]  # 下半 BGR 綠
    assert MainLoopMod._color_match_fraction(img, (255, 0, 0), 0) == 0.5


def test_color_detect_handler_match_and_mismatch():
    ml = _stubbed_loop()
    img = np.zeros((10, 10, 3), dtype=np.uint8)
    img[:] = [0, 0, 255]
    rule = _rule([])
    hit = ml._handle_color_detect(
        {"color": "#FF0000", "tolerance": 10, "min_percent": 50}, _ctx(img), rule
    )
    assert hit.action == "continue"
    miss = ml._handle_color_detect(
        {"color": "#00FF00", "tolerance": 10, "min_percent": 50}, _ctx(img), rule
    )
    assert miss.action == "stop"


def test_color_detect_invalid_color_stops():
    ml = _stubbed_loop()
    res = ml._handle_color_detect({"color": "red"}, _ctx(), _rule([]))
    assert res.action == "stop"
    assert MainLoopMod._parse_hex_color("#0aF09c") == (10, 240, 156)
    assert MainLoopMod._parse_hex_color("FF0000") is None
    assert MainLoopMod._parse_hex_color(123) is None


# ── normalize / preflight ──────────────────────────────────────────────


def test_normalize_new_step_types():
    n = RuleMig._normalize_step_params("type_text", {"text": 123})
    assert n["text"] == ""
    c = RuleMig._normalize_step_params(
        "color_detect",
        {
            "color": " #00ff00 ",
            "tolerance": 999,
            "min_percent": 150,
            "roi": {"x": 0, "y": 0, "w": 10, "h": 10},
        },
    )
    assert c["color"] == "#00ff00"
    assert c["tolerance"] == 255
    assert c["min_percent"] == 100.0


def test_preflight_new_step_types():
    ok = Preflight.rule_preflight(
        _rule(
            [
                Step(type="type_text", params={"text": "hi"}),
                Step(type="color_detect", params={"color": "#FF0000"}),
            ]
        )
    )
    assert ok.status == "passed"

    empty = Preflight.rule_preflight(_rule([Step(type="type_text", params={"text": ""})]))
    assert empty.status == "blocked"
    assert "empty_type_text" in empty.problems

    invalid = Preflight.rule_preflight(_rule([Step(type="type_text", params={"text": 123})]))
    assert "invalid_type_text" in invalid.problems

    bad_color = Preflight.rule_preflight(
        _rule([Step(type="color_detect", params={"color": "red"})])
    )
    assert "invalid_color_detect" in bad_color.problems


# ── hotkey resolve ─────────────────────────────────────────────────────


def test_hotkey_resolve():
    assert Hotkey.resolve_hotkeys() == {1: ("F8", 0x77), 2: ("F9", 0x78)}
    assert Hotkey.resolve_hotkeys("F10", " f11 ") == {1: ("F10", 0x79), 2: ("F11", 0x7A)}
    assert Hotkey.resolve_hotkeys("bogus", None) == {1: ("F8", 0x77), 2: ("F9", 0x78)}
    assert Hotkey.resolve_hotkeys("F9", "F9") == {1: ("F9", 0x78), 2: ("F8", 0x77)}
    assert Hotkey.resolve_hotkeys("f8", "F8") == {1: ("F8", 0x77), 2: ("F9", 0x78)}
