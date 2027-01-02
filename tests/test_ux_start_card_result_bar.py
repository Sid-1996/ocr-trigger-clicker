"""UX：首啟三選一起點卡 ＋ 統一結果列。

兩件事都以真實 MainWindow（offscreen）驗證：
1. 任務裡一條規則都沒有時，右側顯示三選一卡片（匯入／錄製／OCR 診斷），
   有規則後退回原本的文字說明；三顆按鈕各自接到既有流程。
2. 啟動停止、規則測試、錄製轉換三種結果都留在同一條結果列上，
   帶下一步按鈕（定位到設定有問題的步驟／查看執行日誌／開始跑）。
   規則照設定停下的 stop 視為正常，只有 blocked（設定有誤）才標成問題。
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from PyQt6.QtWidgets import QMessageBox  # noqa: E402

from _loader import load_sibling  # noqa: E402

_gui = load_sibling("gui_main", "gui/06_gui_main.py")
T = _gui.T
_models = load_sibling("rule_models", "core/rule_models.py")
Rule = _models.Rule
RuleGroup = _models.RuleGroup
Step = _models.Step


def _rule(rule_id="r1", name="規則一"):
    return Rule(id=rule_id, name=name, enabled=True, steps=[Step(type="wait", params={"ms": 100})])


def _entry(result="ok", rule_id="r1", step_idx=0, step_type="detect", rule_name="規則一", task="A"):
    return {
        "ts": "10:00:00",
        "task": task,
        "rule_id": rule_id,
        "rule_name": rule_name,
        "step_idx": step_idx,
        "step_type": step_type,
        "result": result,
        "detail": "",
    }


# ── 1. 首啟三選一 ─────────────────────────────────────────────────────────


def test_empty_task_shows_start_card(real_mainwindow):
    win = real_mainwindow
    win._rules = []
    win._show_rule_detail(None)
    assert not win._start_card.isHidden(), "空白任務應顯示三選一卡片"
    assert win._guide_label.isHidden(), "空白任務不該同時顯示長篇說明"


def test_rules_present_shows_guide_instead(real_mainwindow, write_task):
    win = real_mainwindow
    write_task("A", [_rule()])
    win._refresh_task_list()
    win._on_task_changed("A")
    win._show_rule_detail(None)  # 有規則但沒選取
    assert win._start_card.isHidden()
    assert not win._guide_label.isHidden()
    # 回到完全沒有規則的任務 → 卡片再次出現
    win._rules = []
    win._show_rule_detail(None)
    assert not win._start_card.isHidden()
    assert win._guide_label.isHidden()


def test_start_card_import_button_opens_import_flow(real_mainwindow, monkeypatch):
    win = real_mainwindow
    calls = []

    def _fake_dialog(*args, **kwargs):
        calls.append(args)
        return ("", "")

    monkeypatch.setattr(_gui.QFileDialog, "getOpenFileName", staticmethod(_fake_dialog))
    win._start_card._buttons["import"].click()
    assert calls, "按下匯入卡應走既有匯入流程"


def test_start_card_record_and_debug_buttons_warn_when_no_window(real_mainwindow, monkeypatch):
    win = real_mainwindow
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a)))
    win._window_combo.setCurrentIndex(-1)
    assert win._window_combo.currentText() == ""

    win._start_card._buttons["record"].click()
    assert warnings and warnings[-1][2] == T("status.no_window")

    n = len(warnings)
    win._start_card._buttons["debug"].click()
    assert len(warnings) == n + 1 and warnings[-1][2] == T("status.no_window")


# ── 2. 統一結果列 ─────────────────────────────────────────────────────────


def test_run_summary_treats_stop_as_normal(real_mainwindow, monkeypatch):
    """stop 是規則照「找不到時」設定正常停下，不可標成卡住、也不給定位。"""
    win = real_mainwindow
    located = []
    monkeypatch.setattr(win, "locate_rule_target", lambda *a, **k: located.append(a) or True)

    win._show_run_summary([_entry(), _entry(result="stop", step_idx=2, rule_name="每日任務已完成")])
    bar = win._result_bar
    assert not bar.isHidden()
    assert bar._title.text() == T("result.run_stopped_title")
    assert bar._detail.text() == T("result.run_stopped_detail", total=2)
    assert bar.action_labels() == [T("result.action_open_log")]
    assert not located


def test_run_summary_blocked_marks_problem_and_locates(real_mainwindow, monkeypatch):
    """只有 blocked（設定有誤、根本沒跑）才算問題，並可定位到那一步。"""
    win = real_mainwindow
    located = []
    monkeypatch.setattr(win, "locate_rule_target", lambda *a, **k: located.append(a) or True)

    win._show_run_summary(
        [_entry(), _entry(result="blocked", step_idx=2, rule_name="設定壞掉的規則")]
    )
    bar = win._result_bar
    assert bar._title.text() == T("result.run_stopped_title")
    assert bar._detail.text() == T("result.run_stopped_blocked", total=2, blocked=1)
    assert bar.action_labels() == [
        T("result.action_locate_problem"),
        T("result.action_open_log"),
    ]

    bar._action_buttons[0].click()
    assert located[-1] == ("A", "r1", 2, "設定壞掉的規則")


def test_run_summary_open_log_action_expands_log(real_mainwindow):
    win = real_mainwindow
    win._show_run_summary([_entry(), _entry()])
    bar = win._result_bar
    assert bar._detail.text() == T("result.run_stopped_detail", total=2)
    assert bar.action_labels() == [T("result.action_open_log")]
    assert win._exec_log_widget.isHidden()

    bar._action_buttons[0].click()
    assert not win._exec_log_widget.isHidden()
    assert win._exec_log_toggle.text() == T("exec_log.hide")


def test_run_summary_empty_entries(real_mainwindow):
    win = real_mainwindow
    win._show_run_summary([])
    bar = win._result_bar
    assert not bar.isHidden()
    assert bar._detail.text() == T("result.run_stopped_empty")
    assert bar.action_labels() == []


def test_stop_loop_puts_summary_in_result_bar(real_mainwindow):
    win = real_mainwindow

    class _FakeLoop:
        is_running = True

        def __init__(self):
            self.stopped = False

        def get_execution_log(self):
            return [_entry()]

        def stop(self):
            self.stopped = True

    fake = _FakeLoop()
    win._loop = fake
    win._stop_loop()

    assert fake.stopped
    assert win._loop is None
    bar = win._result_bar
    assert not bar.isHidden()
    assert bar._title.text() == T("result.run_stopped_title")
    assert bar._detail.text() == T("result.run_stopped_detail", total=1)


def test_test_result_bar_pass_and_fail(real_mainwindow, monkeypatch):
    win = real_mainwindow
    located = []
    monkeypatch.setattr(win, "locate_rule_target", lambda *a, **k: located.append(a) or True)
    ctx = {"task": "A", "rule_id": "r1", "rule_name": "規則一", "seq": 1}
    bar = win._result_bar

    win._show_test_result_bar("規則「規則一」— 2 個步驟\n[0] 🔍 命中「開始」\n[1] 🖱 點擊", ctx)
    assert bar._title.text() == T("result.test_pass_title")
    assert bar.action_labels() == []

    win._show_test_result_bar("規則「規則一」— 2 個步驟\n[0] ❌ 未命中「開始」\n[1] 🖱 點擊", ctx)
    assert bar._title.text() == T("result.test_fail_title")
    assert "❌" in bar._detail.text()
    assert bar.action_labels() == [T("result.action_locate")]
    bar._action_buttons[0].click()
    assert located[-1] == ("A", "r1", None, "規則一")


def test_record_convert_shows_result_bar_with_run_action(real_mainwindow, monkeypatch):
    win = real_mainwindow
    monkeypatch.setattr(win, "_cleanup_converted_sessions", lambda dirs: None)
    started = []
    monkeypatch.setattr(win, "_toggle_start", lambda: started.append(True))

    win._pending_task_name = "錄製任務"
    win._pending_merge_into = ""
    win._pending_session_dirs = []
    win._on_convert_done(
        {
            "rules": [_rule(rule_id="r1", name="錄製規則")],
            "groups": [RuleGroup(id="g1", name="錄製群組", rule_ids=["r1"])],
            "stats": {"anchored": 1, "template": 0, "timing": 1},
            "task_binding": {},
        }
    )

    bar = win._result_bar
    assert win._current_task == "錄製任務"
    assert not bar.isHidden()
    assert bar._title.text() == T("result.record_title", rules=1)
    assert bar._detail.text() == T("result.record_detail", anchored=1, template=0, timing=1)
    assert bar.action_labels() == [T("result.action_run")]

    bar._action_buttons[0].click()
    assert started == [True]
