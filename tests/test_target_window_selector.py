"""目標視窗選單：刷新保留選取、原視窗消失保持未選取、執行期間停用。

測試全部使用真實 `_WindowCombo`（QComboBox）與真實 `MainWindow` 訊號連線；
`list_windows()`／`set_task_window()`／存檔只替換外部邊界，不 mock 選取行為。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtCore import QObject, pyqtSignal  # noqa: E402
from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from _loader import load_sibling  # noqa: E402
from core.rule_models import Rule, Step  # noqa: E402
from i18n import T  # noqa: E402

_gui = load_sibling("gui_main", "gui/06_gui_main.py")


def _patch_windows(monkeypatch, windows: list[str]):
    monkeypatch.setattr(_gui, "list_windows", lambda: windows)
    return windows


def _watch(win, monkeypatch):
    """記錄 currentTextChanged 次數與兩個有業務副作用的處理入口。"""
    emitted = []
    writes = []
    win._window_combo.currentTextChanged.connect(lambda title: emitted.append(title))
    monkeypatch.setattr(win, "_save_config", lambda cfg: writes.append(("config", dict(cfg))))
    monkeypatch.setattr(_gui, "set_task_window", lambda path, title: writes.append(("task", title)))
    return emitted, writes


def _items(combo) -> list[str]:
    return [combo.itemText(i) for i in range(combo.count())]


# ── A/B：刷新清單 ──────────────────────────────────────────────────────────


def test_refresh_keeps_selected_window_and_emits_nothing(real_mainwindow, monkeypatch):
    win = real_mainwindow
    windows = _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo
    combo.setCurrentIndex(combo.findText("B"))

    emitted, writes = _watch(win, monkeypatch)
    windows[:] = ["B", "C"]
    win._refresh_window_list()

    assert combo.currentIndex() == 0
    assert combo.currentText() == "B"
    assert _items(combo) == ["B", "C"]
    assert emitted == [], "刷新清單不得發 currentTextChanged"
    assert writes == [], "刷新清單不得寫設定或任務綁定"


def test_show_popup_refresh_keeps_selected_window(real_mainwindow, monkeypatch, qt_app):
    """真實 showPopup() 觸發刷新，仍不得改變選取或發訊號。"""
    win = real_mainwindow
    windows = _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo
    combo.setCurrentIndex(combo.findText("B"))
    emitted, writes = _watch(win, monkeypatch)

    windows[:] = ["B", "C"]
    combo.showPopup()
    qt_app.processEvents()
    combo.hidePopup()

    assert _items(combo) == ["B", "C"]
    assert combo.currentText() == "B"
    assert emitted == []
    assert writes == []


def test_refresh_with_missing_window_stays_unselected(real_mainwindow, monkeypatch):
    win = real_mainwindow
    windows = _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo
    combo.setCurrentIndex(combo.findText("B"))
    emitted, writes = _watch(win, monkeypatch)

    windows[:] = ["A", "C"]
    win._refresh_window_list()

    assert combo.currentIndex() == -1, "原視窗消失不得自動選其他視窗"
    assert combo.currentText() == ""
    assert "B" in combo.placeholderText()
    assert emitted == []
    assert writes == []


def test_refresh_with_empty_list_shows_not_found_placeholder(real_mainwindow, monkeypatch):
    win = real_mainwindow
    windows = _patch_windows(monkeypatch, [])
    win._refresh_window_list()
    combo = win._window_combo
    emitted, writes = _watch(win, monkeypatch)

    windows[:] = []
    win._refresh_window_list()

    assert combo.count() == 0
    assert combo.currentIndex() == -1
    assert combo.placeholderText() == T("status.window_not_found")
    assert emitted == []
    assert writes == []


def test_restore_last_state_missing_window_stays_unselected(real_mainwindow, monkeypatch):
    win = real_mainwindow
    cfg = win._load_config()
    cfg["last_window"] = "消失的視窗"
    assert win._save_config(cfg)

    _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo
    combo.blockSignals(True)
    combo.setCurrentIndex(0)  # 模擬任務綁定已先選了其他視窗
    combo.blockSignals(False)
    emitted, writes = _watch(win, monkeypatch)

    win._restore_last_state()

    assert combo.currentIndex() == -1
    assert combo.currentText() == ""
    assert "消失的視窗" in combo.placeholderText()
    assert emitted == []
    assert writes == []


def test_restore_last_state_existing_window_restores_without_side_effects(
    real_mainwindow, monkeypatch
):
    win = real_mainwindow
    cfg = win._load_config()
    cfg["last_window"] = "B"
    assert win._save_config(cfg)
    _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo
    emitted, writes = _watch(win, monkeypatch)

    win._restore_last_state()

    assert combo.currentText() == "B"
    assert emitted == []
    assert writes == []


# ── C：執行期間停用 ────────────────────────────────────────────────────────


class _FakeLoop:
    def __init__(self):
        self.is_running = True
        self.is_paused = False
        self.stopped = False
        self.resumed = False

    def stop(self):
        self.stopped = True

    def resume(self):
        self.resumed = True

    def get_execution_log(self):
        return []

    def set_tool_hwnd(self, hwnd):
        self.tool_hwnd = hwnd


class _FakeInitWorker(QObject):
    finished = pyqtSignal(bool, str)
    window = None
    start_error: Exception | None = None
    states: list[bool] = []

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.loop = _FakeLoop()
        self.started = False

    def start(self):
        self.started = True
        type(self).states.append(self.window._window_combo.isEnabled())
        if type(self).start_error is not None:
            raise type(self).start_error


@pytest.fixture
def start_win(real_mainwindow, monkeypatch):
    win = real_mainwindow
    combo = win._window_combo
    combo.blockSignals(True)
    combo.clear()
    combo.addItem("Game")
    combo.setCurrentIndex(0)
    combo.blockSignals(False)

    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(_gui, "activate_window", lambda title: True)
    monkeypatch.setattr(_gui, "activate_window_bg", lambda title: True)
    monkeypatch.setattr(win, "_is_bg_mode", lambda: False)
    monkeypatch.setattr(win, "_save_current_rule", lambda: None)
    monkeypatch.setattr(win, "_flush_save", lambda: True)
    monkeypatch.setattr(win, "_show_group_selection_dialog", lambda: ["g1"])
    monkeypatch.setattr(win, "_collect_start_check_issues", lambda ids: [])
    win._rules = [
        Rule(id="r1", name="規則", enabled=True, steps=[Step(type="wait", params={"ms": 1})])
    ]
    win._groups = []
    win._current_task = ""

    _FakeInitWorker.window = win
    _FakeInitWorker.start_error = None
    _FakeInitWorker.states = []
    monkeypatch.setattr(_gui, "InitWorker", _FakeInitWorker)
    try:
        yield win
    finally:
        _FakeInitWorker.window = None
        timer = getattr(win, "_exec_log_timer", None)
        if timer is not None:
            timer.stop()
        win._loop = None
        combo.setEnabled(True)


def test_combo_disabled_before_worker_starts_and_after_success(start_win):
    win = start_win
    combo = win._window_combo
    assert combo.isEnabled()
    win._start_loop(group_ids=["g1"])

    assert _FakeInitWorker.states == [False], "InitWorker 啟動當下選單就必須停用"
    assert combo.isEnabled() is False
    assert win._init_worker.started

    win._on_init_finished(True, "")
    assert combo.isEnabled() is False, "主循環執行中不可恢復選單"


def test_combo_reenabled_after_normal_stop(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    win._on_init_finished(True, "")
    assert combo.isEnabled() is False

    win._stop_loop()
    assert combo.isEnabled() is True
    assert win._loop is None


def test_combo_reenabled_after_init_failure(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    win._on_init_finished(False, "初始化失敗")
    assert combo.isEnabled() is True


def test_combo_reenabled_after_start_exception(start_win):
    win = start_win
    combo = win._window_combo
    _FakeInitWorker.start_error = RuntimeError("boom")
    try:
        with pytest.raises(RuntimeError):
            win._start_loop(group_ids=["g1"])
    finally:
        _FakeInitWorker.start_error = None
    assert combo.isEnabled() is True


def test_pause_resume_and_other_update_calls_keep_combo_disabled(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    win._on_init_finished(True, "")
    loop = win._loop

    loop.is_paused = True
    win._toggle_start()
    assert loop.resumed is True
    assert combo.isEnabled() is False, "暫停／恢復不得啟用目標視窗選單"

    win._update_edit_enabled(True)  # 其他 caller 誤傳 True 的情況
    assert combo.isEnabled() is False, "循環仍在跑時不能被重新啟用"


def test_task_change_calls_keep_combo_disabled_while_running(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    win._on_init_finished(True, "")

    win._update_edit_enabled(not (win._loop and win._loop.is_running))
    assert combo.isEnabled() is False


# ── C2：初始化期間（_loop 尚未建立）──────────────────────────────────────


def test_update_edit_enabled_during_init_keeps_combo_disabled(start_win):
    """_is_starting=True 且 _loop=None 時，即使 caller 傳 True 也不得啟用。"""
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])

    assert win._is_starting is True
    assert win._loop is None
    assert combo.isEnabled() is False

    win._update_edit_enabled(True)
    assert combo.isEnabled() is False


def test_task_change_during_init_does_not_reenable_combo(start_win, write_task):
    """初始化期間切換任務：_on_task_changed 的 _update_edit_enabled(True) 不得解鎖選單。"""
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    write_task("t2", [])
    assert combo.isEnabled() is False

    win._on_task_changed("t2")

    assert win._is_starting is True
    assert win._loop is None
    assert combo.isEnabled() is False


def test_init_failure_clears_starting_and_restores_combo(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    assert win._is_starting is True

    win._on_init_finished(False, "初始化失敗")

    assert win._is_starting is False
    assert combo.isEnabled() is True
    win._update_edit_enabled(True)
    assert combo.isEnabled() is True


def test_start_exception_clears_starting_and_restores_combo(start_win):
    win = start_win
    combo = win._window_combo
    _FakeInitWorker.start_error = RuntimeError("boom")
    try:
        with pytest.raises(RuntimeError):
            win._start_loop(group_ids=["g1"])
    finally:
        _FakeInitWorker.start_error = None

    assert win._is_starting is False
    assert combo.isEnabled() is True
    win._update_edit_enabled(True)
    assert combo.isEnabled() is True


def test_success_clears_starting_and_keeps_combo_disabled(start_win):
    win = start_win
    combo = win._window_combo
    win._start_loop(group_ids=["g1"])
    win._on_init_finished(True, "")

    assert win._is_starting is False
    assert win._loop is not None
    assert combo.isEnabled() is False


@pytest.mark.parametrize("which", ["refresh", "restore"])
def test_blocked_signal_state_is_preserved(real_mainwindow, monkeypatch, which):
    """呼叫前已 blockSignals → 呼叫後仍維持 blocked。"""
    win = real_mainwindow
    _patch_windows(monkeypatch, ["A", "B"])
    cfg = win._load_config()
    cfg["last_window"] = "B"  # 讓 _restore_last_state 進入 blockSignals 分支
    assert win._save_config(cfg)
    combo = win._window_combo
    assert combo.blockSignals(True) is False  # 前一個狀態確實為未阻擋
    try:
        if which == "refresh":
            win._refresh_window_list()
        else:
            win._restore_last_state()
        assert combo.signalsBlocked() is True
    finally:
        combo.blockSignals(False)


@pytest.mark.parametrize("which", ["refresh", "restore"])
def test_unblocked_signal_state_is_preserved(real_mainwindow, monkeypatch, which):
    """呼叫前未阻擋 → 呼叫後仍維持未阻擋。"""
    win = real_mainwindow
    _patch_windows(monkeypatch, ["A", "B"])
    cfg = win._load_config()
    cfg["last_window"] = "B"
    assert win._save_config(cfg)
    combo = win._window_combo
    assert combo.signalsBlocked() is False

    if which == "refresh":
        win._refresh_window_list()
    else:
        win._restore_last_state()

    assert combo.signalsBlocked() is False


# ── D：正常功能不受影響 ────────────────────────────────────────────────────


def test_normal_selection_still_writes_config_and_task_binding(
    real_mainwindow, write_task, monkeypatch
):
    win = real_mainwindow
    path = write_task("t1", [])
    win._on_task_changed("t1")
    _patch_windows(monkeypatch, ["A", "B"])
    win._refresh_window_list()
    combo = win._window_combo

    combined: list[tuple] = []
    original_save = win._save_config
    win._save_config = lambda cfg: (combined.append(("config", dict(cfg))), original_save(cfg))[1]
    monkeypatch.setattr(
        _gui, "set_task_window", lambda p, title: combined.append(("task", (p, title)))
    )
    combo.setCurrentIndex(combo.findText("B"))

    assert any(kind == "config" and cfg.get("last_window") == "B" for kind, cfg in combined)
    assert any(kind == "task" and payload == (path, "B") for kind, payload in combined)
