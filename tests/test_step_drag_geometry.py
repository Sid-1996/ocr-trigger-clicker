"""步驟排序拖曳：以真實 Qt Widget 幾何計算插入位置與插入線。

不 mock geometry / visualGeometry：所有 y 座標都由 `row.geometry()` 實際值推出，
再由 `dragMoveEvent()` / `dropEvent()` 走完整流程。展開表單後列的幾何會被
QVBoxLayout 改變，舊的固定 `row_h = 34` 推算會在這裡失敗。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt  # noqa: E402
from PyQt6.QtGui import (  # noqa: E402
    QColor,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QImage,
)

from _loader import load_sibling  # noqa: E402

_gui = load_sibling("gui_main", "gui/06_gui_main.py")
Step = _gui.Step

# QDropEvent / QDragMoveEvent 不接管 QMimeData 所有權，保留參考避免 GC 後懸垂指標。
_MIME_KEEPALIVE: list = []


@pytest.fixture
def step_list(qt_app):
    lst = _gui._StepListWidget()
    lst.set_rules_provider(lambda: [])
    lst.set_groups_provider(lambda: [])
    lst.set_rule_id("r1")
    lst.resize(600, 900)
    lst.show()
    qt_app.processEvents()
    yield lst
    lst.close()
    lst.deleteLater()
    qt_app.processEvents()


def _activate(lst, qt_app):
    """讓 QVBoxLayout 立即算出真實幾何（一般情境由事件迴圈完成）。"""
    lst.layout().activate()
    qt_app.processEvents()


def _set_steps(lst, qt_app, count=4):
    steps = [Step(type="wait", params={"ms": (i + 1) * 100}) for i in range(count)]
    assert lst.set_steps(steps)
    _activate(lst, qt_app)
    return steps


def _mime(src: int) -> QMimeData:
    mime = QMimeData()
    mime.setData("step/index", str(src).encode())
    _MIME_KEEPALIVE.append(mime)
    return mime


def _drag_move(lst, y: float, src: int = 0):
    ev = QDragMoveEvent(
        QPoint(0, int(y)),
        Qt.DropAction.MoveAction,
        _mime(src),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    lst.dragMoveEvent(ev)
    return ev


def _drop(lst, src: int):
    ev = QDropEvent(
        QPointF(0.0, 0.0),
        Qt.DropAction.MoveAction,
        _mime(src),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    lst.dropEvent(ev)
    return ev


def _ms(lst) -> list[int]:
    return [s.params["ms"] for s in lst.get_steps()]


def _y_before(lst, i: int) -> float:
    """第 i 列中線稍上方 → 插入位置 i。"""
    g = lst._rows[i].geometry()
    return g.top() + g.height() / 2 - 1


def _y_after(lst, i: int) -> float:
    """第 i 列中線稍下方 → 插入位置 i+1。"""
    g = lst._rows[i].geometry()
    return g.top() + g.height() / 2 + 1


def _y_below_all(lst) -> float:
    g = lst._rows[-1].geometry()
    return g.bottom() + 5


# ── 1. 全收合：仍以真實幾何運作 ──────────────────────────────────────────


def test_collapsed_rows_have_independent_widgets_and_real_geometry(step_list, qt_app):
    _set_steps(step_list, qt_app)
    rows = step_list._rows
    assert len(rows) == 4
    assert len({id(r) for r in rows}) == 4, "每個步驟列都應有獨立 QWidget"
    for r in rows:
        assert r.geometry().height() == 32

    for i in range(len(rows)):
        _drag_move(step_list, _y_before(step_list, i), src=3)
        assert step_list._drag_indicator_idx == i
    _drag_move(step_list, _y_below_all(step_list), src=0)
    assert step_list._drag_indicator_idx == len(rows)


# ── 2. 展開第一個表單，拖曳後續步驟 ──────────────────────────────────────


def test_expand_first_form_uses_shifted_geometry_for_later_rows(step_list, qt_app):
    _set_steps(step_list, qt_app)
    step_list._toggle_expand(0)
    _activate(step_list, qt_app)

    assert step_list._expanded_idx == 0
    g0, g1, g2 = (step_list._rows[i].geometry() for i in range(3))
    assert g1.top() > g0.bottom() + 1, "展開表單應把後續列往下推"

    y = _y_before(step_list, 2)
    # 舊公式 int((y + 17) / 34) 會因表單高度而得到超出範圍的值
    assert int((y + 17) / 34) != 2
    _drag_move(step_list, y, src=3)
    assert step_list._drag_indicator_idx == 2

    _drop(step_list, 3)
    _activate(step_list, qt_app)
    assert _ms(step_list) == [100, 200, 400, 300]


# ── 3. 展開中間表單，拖曳其後步驟 ────────────────────────────────────────


def test_expand_middle_form_uses_shifted_geometry(step_list, qt_app):
    _set_steps(step_list, qt_app)
    step_list._toggle_expand(1)
    _activate(step_list, qt_app)

    g2, g3 = step_list._rows[2].geometry(), step_list._rows[3].geometry()
    assert g3.top() > g2.bottom() + 1
    _drag_move(step_list, _y_before(step_list, 3), src=0)
    assert step_list._drag_indicator_idx == 3
    _drop(step_list, 0)
    _activate(step_list, qt_app)
    assert _ms(step_list) == [200, 300, 100, 400]


# ── 4. 多次展開（目前 UI 同時只允許一個表單）────────────────────────────


def test_repeated_expansion_keeps_single_form_and_correct_geometry(step_list, qt_app):
    _set_steps(step_list, qt_app)
    step_list._toggle_expand(0)
    step_list._toggle_expand(2)
    _activate(step_list, qt_app)

    # 現有設計：開第二個表單會先收合第一個，不可能同時展開多個
    assert step_list._expanded_idx == 2
    assert step_list._expanded_form is not None
    assert len([w for w in step_list.children() if w is step_list._expanded_form]) == 1

    _drag_move(step_list, _y_before(step_list, 3), src=0)
    assert step_list._drag_indicator_idx == 3
    _drop(step_list, 0)
    _activate(step_list, qt_app)
    assert _ms(step_list) == [200, 300, 100, 400]


# ── 5. 插入線位置 ────────────────────────────────────────────────────────


def test_indicator_line_follows_real_geometry_and_is_painted(step_list, qt_app):
    _set_steps(step_list, qt_app)
    step_list._toggle_expand(0)
    _activate(step_list, qt_app)

    for idx in (1, 2, 3, 4):
        expected = (
            step_list._rows[idx].geometry().top()
            if idx < len(step_list._rows)
            else step_list._rows[-1].geometry().bottom() + 1
        )
        assert step_list._indicator_y(idx) == expected

    step_list._drag_indicator_idx = 2
    image = QImage(step_list.size(), QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    step_list.render(image)
    line_ys = [
        y for y in range(image.height()) if QColor(image.pixel(5, y)).getRgb()[:3] == (74, 144, 217)
    ]
    assert line_ys, "插入線沒有被繪製"
    assert abs(line_ys[0] - step_list._indicator_y(2)) <= 1


# ── 6. 拖到頂端／底端 ────────────────────────────────────────────────────


def test_drag_to_top_and_bottom_with_expanded_form(step_list, qt_app):
    _set_steps(step_list, qt_app)
    step_list._toggle_expand(1)
    _activate(step_list, qt_app)

    _drag_move(step_list, step_list._rows[0].geometry().top() + 1, src=3)
    assert step_list._drag_indicator_idx == 0
    _drop(step_list, 3)
    _activate(step_list, qt_app)
    assert _ms(step_list) == [400, 100, 200, 300]

    step_list._toggle_expand(1)
    _activate(step_list, qt_app)
    _drag_move(step_list, _y_below_all(step_list), src=0)
    assert step_list._drag_indicator_idx == 4
    _drop(step_list, 0)
    _activate(step_list, qt_app)
    assert _ms(step_list) == [100, 200, 300, 400]


# ── 7~8. 無效拖曳與回到原位置 ────────────────────────────────────────────


def test_invalid_or_cleared_drop_does_not_change_data(step_list, qt_app):
    steps = _set_steps(step_list, qt_app)
    step_list._drag_indicator_idx = 99
    _drop(step_list, 0)
    assert _ms(step_list) == [100, 200, 300, 400]
    assert [id(s) for s in step_list.get_steps()] == [id(s) for s in steps]

    step_list.dragLeaveEvent(QDragLeaveEvent())
    _drop(step_list, 1)
    assert _ms(step_list) == [100, 200, 300, 400]


def test_drop_back_to_original_position_does_not_emit(step_list, qt_app):
    _set_steps(step_list, qt_app)
    emitted = []
    step_list.steps_changed.connect(lambda: emitted.append(True))
    _drag_move(step_list, _y_before(step_list, 1), src=0)  # adjusted = 0 → 與 src 相同
    assert step_list._drag_indicator_idx == 1
    _drop(step_list, 0)
    assert _ms(step_list) == [100, 200, 300, 400]
    assert emitted == []


# ── 9. 真實 MainWindow：選取狀態與表單生命週期 ───────────────────────────


def test_mainwindow_selection_and_form_lifecycle_after_geometry_drag(
    real_mainwindow, write_task, make_step, make_rule, qt_app
):
    win = real_mainwindow
    write_task(
        "t1",
        [
            make_rule(
                "r0",
                "規則零",
                [make_step("wait", ms=i) for i in (1, 2, 3, 4)],
            )
        ],
    )
    win._on_task_changed("t1")
    lst = win._step_list
    lst.show()
    _activate(lst, qt_app)

    lst._toggle_expand(1)
    _activate(lst, qt_app)
    emitted = []
    lst.steps_changed.connect(lambda: emitted.append(True))

    _drag_move(lst, _y_before(lst, 3), src=0)
    _drop(lst, 0)
    _activate(lst, qt_app)

    assert _ms(lst) == [2, 3, 1, 4]
    assert emitted == [True]
    assert win._selected_rule_id == "r0", "排序後仍應選取同一規則"
    assert lst._expanded_form is None, "拖曳後不應殘留編輯表單"
    assert lst._expanded_idx is None
    assert len(lst._rows) == 4
