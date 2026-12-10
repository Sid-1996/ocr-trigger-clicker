"""GUI engine reset 的 module identity 與省電模式 patch/restore 回歸測試。

不建立 ONNX Session、不下載模型、不碰 GPU：只觀察 class identity 與
`SessionOptions()` 的 `intra_op_num_threads`。所有全域狀態交給 monkeypatch 還原。
"""

import sys
from types import SimpleNamespace

import pytest

from _loader import load_sibling

_ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
_gui = load_sibling("gui_main", "gui/06_gui_main.py")


class _TextRec:
    rec_image_shape = [3, 48, 320]

    def resize_norm_img(self, img, max_wh_ratio):
        return img


class _Engine:
    def __init__(self, **kwargs):
        self.text_rec = _TextRec()

    def __call__(self, img, use_cls=False):
        return ([], None)


@pytest.fixture
def session_guard(monkeypatch):
    """保存並還原真正的 SessionOptions class 與模組級原始 class 參考。"""
    from rapidocr_onnxruntime.utils import infer_engine

    original = infer_engine.SessionOptions
    monkeypatch.setattr(infer_engine, "SessionOptions", original)
    monkeypatch.setattr(_ocr, "_ORIGINAL_SESSION_OPTIONS", None)
    return original


def _power_save_toggle_dialog(monkeypatch):
    """建立一個「省電由 True 改為 False」的 SettingsDialog fake，spy load_sibling。"""
    from test_gui_save_safety import _settings_dialog, _Value

    import _loader

    calls = []
    real = _loader.load_sibling

    def spy(name, filename):
        calls.append((name, filename))
        return real(name, filename)

    monkeypatch.setattr(_loader, "load_sibling", spy)
    monkeypatch.setattr(_gui, "get_language", lambda: "zh_TW")

    ctrl = SimpleNamespace(
        get_setting=lambda win, key, default=None: True if key == "power_save_mode" else default,
        load_config=lambda win: {"language": "zh_TW", "interaction_mode": "pynput"},
        get_load_error=lambda: None,
        save_config=lambda win, data: True,
    )
    fake, _, _, _ = _settings_dialog([True], controller=ctrl)
    fake._power_save = _Value(False)  # True → False，觸發 reset 分支
    monkeypatch.setattr(_ocr, "_engine", "SENTINEL")
    return fake, calls


def test_gui_reset_uses_canonical_module_name(monkeypatch):
    """GUI 存檔時只向正式 ocr_engine 模組請求 reset，不建立第二份 module。"""
    fake, calls = _power_save_toggle_dialog(monkeypatch)

    _gui.SettingsDialog._on_accept(fake)

    ocr_calls = [c for c in calls if c[1] == "core/02_ocr_engine.py"]
    assert ocr_calls == [("ocr_engine", "core/02_ocr_engine.py")]
    assert ("_ocr_engine", "core/02_ocr_engine.py") not in calls
    assert "_ocr_engine" not in sys.modules


def test_gui_reset_clears_canonical_engine(monkeypatch):
    """GUI 的 reset 確實清掉正式 OCR module 的 singleton。"""
    fake, _ = _power_save_toggle_dialog(monkeypatch)

    _gui.SettingsDialog._on_accept(fake)

    assert _ocr._engine is None


def test_disabled_uses_original_session_options(session_guard):
    """未啟用省電時使用原始 SessionOptions，thread 為 ORT 預設 0。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr.restore_power_save_thread_limit()

    assert infer_engine.SessionOptions is session_guard
    assert infer_engine.SessionOptions().intra_op_num_threads == 0


def test_enable_patches_thread_limit(session_guard):
    """啟用後 class identity 改變、保留 2-thread 上限，原始 class 被保存。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr._apply_power_save_thread_limit(2)
    patched = infer_engine.SessionOptions

    assert patched is not session_guard
    assert patched.__name__ == "SessionOptions"
    assert getattr(patched, "_power_save_patched", False) is True
    assert patched().intra_op_num_threads == 2
    assert _ocr._ORIGINAL_SESSION_OPTIONS is session_guard


def test_repeated_enable_does_not_wrap(session_guard):
    """重複啟用不疊加包裝，也不把已 patch 的 class 誤存成原始 class。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr._apply_power_save_thread_limit(2)
    first = infer_engine.SessionOptions
    _ocr._apply_power_save_thread_limit(2)

    assert infer_engine.SessionOptions is first
    assert first.__bases__ == (session_guard,)
    assert _ocr._ORIGINAL_SESSION_OPTIONS is session_guard


def test_disable_restores_class_identity(session_guard):
    """停用後 SessionOptions 恢復原始 class identity，thread 回到 0。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr._apply_power_save_thread_limit(2)
    _ocr.restore_power_save_thread_limit()

    assert infer_engine.SessionOptions is session_guard
    assert infer_engine.SessionOptions().intra_op_num_threads == 0


def test_double_disable_is_safe(session_guard):
    """連續停用兩次不會破壞原始 class。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr.restore_power_save_thread_limit()
    first = infer_engine.SessionOptions
    _ocr.restore_power_save_thread_limit()

    assert infer_engine.SessionOptions is first is session_guard


def test_enable_disable_enable_cycle(session_guard):
    """啟用 → 停用 → 啟用：重新套用 patch，且再次以真正原始 class 為基底。"""
    from rapidocr_onnxruntime.utils import infer_engine

    _ocr._apply_power_save_thread_limit(2)
    first = infer_engine.SessionOptions
    _ocr.restore_power_save_thread_limit()
    assert infer_engine.SessionOptions is session_guard

    _ocr._apply_power_save_thread_limit(2)
    second = infer_engine.SessionOptions

    assert second is not first
    assert second.__bases__ == (session_guard,)
    assert second().intra_op_num_threads == 2
    assert _ocr._ORIGINAL_SESSION_OPTIONS is session_guard


def test_init_engine_syncs_patch_with_setting(session_guard, monkeypatch):
    """reset + lazy init 後，patch 狀態與目前省電設定一致（含停用還原）。"""
    from rapidocr_onnxruntime.utils import infer_engine

    import core.run_config as run_config

    monkeypatch.setattr(_ocr, "RapidOCR", _Engine)
    monkeypatch.setattr(_ocr, "_engine", None)

    monkeypatch.setattr(run_config, "get_config_power_save", lambda: True)
    _ocr.reset_engine()
    _ocr.init_engine()
    assert getattr(infer_engine.SessionOptions, "_power_save_patched", False) is True
    assert infer_engine.SessionOptions().intra_op_num_threads == 2

    monkeypatch.setattr(run_config, "get_config_power_save", lambda: False)
    _ocr.reset_engine()
    _ocr.init_engine()
    assert infer_engine.SessionOptions is session_guard
    assert infer_engine.SessionOptions().intra_op_num_threads == 0


def test_config_read_failure_leaves_no_patch(session_guard, monkeypatch):
    """讀取設定失敗時依預設不限制，且不會留下錯誤的 patch 狀態。"""
    from rapidocr_onnxruntime.utils import infer_engine

    import core.run_config as run_config

    def _boom():
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(run_config, "get_config_power_save", _boom)
    monkeypatch.setattr(_ocr, "RapidOCR", _Engine)
    monkeypatch.setattr(_ocr, "_engine", None)

    _ocr._apply_power_save_thread_limit(2)
    assert infer_engine.SessionOptions is not session_guard

    _ocr.init_engine()

    assert infer_engine.SessionOptions is session_guard
    assert infer_engine.SessionOptions().intra_op_num_threads == 0
