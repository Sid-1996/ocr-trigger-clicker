"""RapidOCR engine 初始化次數的正式回歸測試。

以 counting spy 取代 module-level ``RapidOCR``，驗證真正的 ``init_engine()`` /
``reset_engine()`` / ``_run_engine()`` / ``_incr_ocr_failure()`` 呼叫路徑，
不建立真實 ONNX session，不依賴模型下載或 GPU。

所有碰到的全域狀態（singleton、失敗計數、health callback、RapidOCR、
get_config_power_save）都交給 ``monkeypatch`` 還原，避免污染共用同一 module
的其他測試。Lock 本身不被替換，只被正式函式使用。
"""

import numpy as np
import pytest

from _loader import load_sibling

_ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")


class _FakeTextRec:
    """init_engine 會檢查 resize_norm_img 簽名與 rec_image_shape，這裡如實提供。"""

    rec_image_shape = [3, 48, 320]

    def resize_norm_img(self, img, max_wh_ratio):
        return img


class _FakeEngine:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.text_rec = _FakeTextRec()
        self.calls = 0

    def __call__(self, img, use_cls=False):
        self.calls += 1
        return ([], None)


@pytest.fixture
def build_spy(monkeypatch):
    """回傳紀錄每次 RapidOCR kwargs 的 list；測試後還原所有全域狀態。"""
    import core.run_config as run_config

    builds: list[dict] = []

    class _SpyRapidOCR:
        def __init__(self, **kwargs):
            builds.append(kwargs)
            self._inner = _FakeEngine(**kwargs)

        def __call__(self, *args, **kwargs):
            return self._inner(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    # 省電 patch 會改 rapidocr 全域的 SessionOptions class；本測試固定關閉，
    # 讓 spy 只負責計數，不碰真實 infer_engine.SessionOptions。
    monkeypatch.setattr(run_config, "get_config_power_save", lambda: False)
    monkeypatch.setattr(_ocr, "RapidOCR", _SpyRapidOCR)
    monkeypatch.setattr(_ocr, "_engine", None)
    monkeypatch.setattr(_ocr, "_OCR_FAILURE_COUNT", 0)
    monkeypatch.setattr(_ocr, "_OCR_HEALTH_CALLBACK", None)
    return builds


def test_init_engine_builds_rapidocr_exactly_once(build_spy):
    """正常初始化：RapidOCR 只被建構一次（防止重複建構回歸）。"""
    _ocr.init_engine()

    assert len(build_spy) == 1
    assert _ocr._engine is not None


def test_repeated_init_engine_is_guarded(build_spy):
    """已有 engine 時再呼叫：singleton guard 生效，不再建構。"""
    _ocr.init_engine()
    first_engine = _ocr._engine

    _ocr.init_engine()
    _ocr.init_engine()

    assert len(build_spy) == 1
    assert _ocr._engine is first_engine


def test_reset_then_lazy_init_builds_once(build_spy):
    """reset 後下次 _run_engine 才 lazy init，且只建構一次（不是兩次）。"""
    _ocr.init_engine()
    assert len(build_spy) == 1

    _ocr.reset_engine()
    assert _ocr._engine is None
    build_spy.clear()

    tiny = np.full((16, 16, 3), 255, dtype=np.uint8)
    _ocr._run_engine(tiny, False)

    assert len(build_spy) == 1
    assert _ocr._engine is not None


def test_failure_restart_builds_once_and_resets_counter(build_spy, monkeypatch):
    """連續 5 次失敗的重啟路徑仍走 init_engine，只建構一次並重置計數。"""
    _ocr.init_engine()
    assert len(build_spy) == 1

    messages: list[str] = []
    monkeypatch.setattr(_ocr, "_OCR_HEALTH_CALLBACK", messages.append)
    _ocr._OCR_FAILURE_COUNT = _ocr._OCR_MAX_FAILURES - 1

    restarted = _ocr._incr_ocr_failure()

    assert restarted is True
    assert len(build_spy) == 2  # 原本 1 次 + 重試 1 次
    assert _ocr._OCR_FAILURE_COUNT == 0
    assert messages == [f"OCR 連續失敗 {_ocr._OCR_MAX_FAILURES} 次，正在重啟引擎"]


def test_init_engine_keeps_production_kwargs(build_spy):
    """回歸測試不得改變正式初始化設定：模型 / provider / 辨識參數照舊。"""
    _ocr.init_engine()

    assert len(build_spy) == 1
    kwargs = build_spy[0]
    assert kwargs["det_limit_type"] == "max"
    assert kwargs["det_limit_side_len"] == _ocr._DEFAULT_DET_LIMIT_SIDE_LEN
    assert kwargs["use_cls"] is False
    assert kwargs["rec_img_shape"] == [3, 48, 320]
    assert kwargs["rec_batch_num"] == 1
    assert kwargs["provider"] == ["DmlExecutionProvider", "CPUExecutionProvider"]


def test_timeout_discards_engine_and_recovers(monkeypatch):
    """H2：推論逾時後丟棄引擎並換 executor，下一次呼叫在新引擎上成功。"""
    import threading

    released = threading.Event()
    calls = {"n": 0}

    class FakeEngine:
        def __call__(self, img, use_cls=False):
            calls["n"] += 1
            if calls["n"] == 1:
                released.wait(5)
            return ([], None)

    monkeypatch.setattr(_ocr, "_OCR_TIMEOUT", 0.05)
    monkeypatch.setattr(_ocr, "_engine", FakeEngine())
    monkeypatch.setattr(_ocr, "_ocr_executor", _ocr._DaemonSerialExecutor())
    monkeypatch.setattr(_ocr, "_OCR_FAILURE_COUNT", 0)
    monkeypatch.setattr(_ocr, "_OCR_ABANDON_COUNT", 0)
    monkeypatch.setattr(_ocr, "init_engine", lambda: setattr(_ocr, "_engine", FakeEngine()))
    monkeypatch.setattr(_ocr, "_reset_ocr_failures", lambda: None)

    frame = np.full((20, 30, 3), 100, dtype=np.uint8)
    try:
        first = _ocr.recognize_detailed(frame)
        assert first.status == "timeout"
        assert _ocr._engine is None
        second = _ocr.recognize_detailed(frame)
        assert second.status == "ok"
        assert calls["n"] == 2
    finally:
        released.set()


def test_failure_restart_not_blocked_by_inflight_inference(monkeypatch):
    """H2：推論卡住時 _incr_ocr_failure 不得被 _engine_lock 卡死。"""
    import threading

    started = threading.Event()
    released = threading.Event()
    builds: list[int] = []

    class HungEngine:
        def __call__(self, img, use_cls=False):
            started.set()
            released.wait(5)
            return ([], None)

    monkeypatch.setattr(_ocr, "_engine", HungEngine())
    monkeypatch.setattr(_ocr, "init_engine", lambda: builds.append(1))
    monkeypatch.setattr(_ocr, "_OCR_HEALTH_CALLBACK", None)
    monkeypatch.setattr(_ocr, "_OCR_FAILURE_COUNT", _ocr._OCR_MAX_FAILURES - 1)

    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    worker = threading.Thread(target=_ocr._run_engine, args=(frame, False), daemon=True)
    worker.start()
    assert started.wait(2)
    try:
        assert _ocr._incr_ocr_failure() is True
        assert builds == [1]
    finally:
        released.set()
    worker.join(timeout=2)


def test_consecutive_timeouts_disable_ocr_until_reset(monkeypatch):
    """H2：連續逾時達上限後停止重建並回報 ocr_disabled，reset_engine 可恢復。"""
    import threading

    released = threading.Event()

    class HungEngine:
        def __call__(self, img, use_cls=False):
            released.wait(5)
            return ([], None)

    class OkEngine:
        def __call__(self, img, use_cls=False):
            return ([], None)

    monkeypatch.setattr(_ocr, "_OCR_TIMEOUT", 0.05)
    monkeypatch.setattr(_ocr, "_engine", HungEngine())
    monkeypatch.setattr(_ocr, "_ocr_executor", _ocr._DaemonSerialExecutor())
    monkeypatch.setattr(_ocr, "_OCR_ABANDON_COUNT", 0)
    monkeypatch.setattr(_ocr, "_OCR_FAILURE_COUNT", 0)
    monkeypatch.setattr(_ocr, "init_engine", lambda: setattr(_ocr, "_engine", HungEngine()))
    messages: list[str] = []
    monkeypatch.setattr(_ocr, "_OCR_HEALTH_CALLBACK", messages.append)

    frame = np.full((20, 30, 3), 100, dtype=np.uint8)
    try:
        outcomes = [_ocr.recognize_detailed(frame) for _ in range(_ocr._OCR_MAX_ABANDONS + 1)]
        assert [o.status for o in outcomes[:-1]] == ["timeout"] * _ocr._OCR_MAX_ABANDONS
        assert outcomes[-1].status == "timeout"
        assert outcomes[-1].reason == "ocr_disabled"
        assert _ocr._OCR_ABANDON_COUNT == _ocr._OCR_MAX_ABANDONS
        assert len(messages) == 1
        assert "暫停 OCR" in messages[0]

        # 停用期間即使換回正常引擎也不提交工作；reset_engine 後才恢復
        monkeypatch.setattr(_ocr, "init_engine", lambda: setattr(_ocr, "_engine", OkEngine()))
        _ocr.reset_engine()
        assert _ocr._OCR_ABANDON_COUNT == 0
        assert _ocr.recognize_detailed(frame).status == "ok"
    finally:
        released.set()
