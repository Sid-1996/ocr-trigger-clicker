"""UX：群組供普通使用者分類整理，13 種步驟分 3 組且字級清楚。"""

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from PyQt6.QtWidgets import QMenu, QPushButton  # noqa: E402
from test_step_editor_types import _menu_step_types  # noqa: E402

from _loader import load_sibling  # noqa: E402

_gui = load_sibling("gui_main", "gui/06_gui_main.py")
T = _gui.T


def test_add_group_button_visible(real_mainwindow):
    """群組用來分類辨識整理，普通使用者要能直接看到「+ 群組」。"""
    assert not real_mainwindow._add_group_btn.isHidden()


def test_new_rule_auto_joins_default_container(real_mainwindow):
    """點「+ 規則」時自動放進可用的群組，不會掉進不會執行的未歸類。"""
    win = real_mainwindow
    win._rules = []
    win._groups = []
    win._add_rule()
    assert len(win._groups) == 1
    assert win._groups[0].id != "__uncategorized__"
    assert win._groups[0].rule_ids == [win._rules[0].id]


def test_add_step_menu_grouped_into_three(real_mainwindow):
    """新增步驟選單分成「先找目標／再做動作／控制流程」三組，涵蓋全部 13 種。"""
    win = real_mainwindow
    menus = [b.menu() for b in win.findChildren(QPushButton) if b.menu() is not None]
    add_menu = next(m for m in menus if any(a.text() == T("step.group.see") for a in m.actions()))
    submenus = [a.menu() for a in add_menu.actions() if isinstance(a.menu(), QMenu)]
    assert [a.text() for a in add_menu.actions() if isinstance(a.menu(), QMenu)] == [
        T("step.group.see"),
        T("step.group.do"),
        T("step.group.flow"),
    ]
    assert "font-size: 14px" in add_menu.styleSheet()
    for sub in submenus:
        assert "font-size: 14px" in sub.styleSheet()
    grouped = [act.data() for sub in submenus for act in sub.actions()]
    assert len(grouped) == len(set(grouped)) == len(_menu_step_types())
    assert set(grouped) == set(_menu_step_types())


def test_every_step_menu_label_has_its_icon(real_mainwindow):
    """新增步驟的 13 個選項都要有小圖示，與步驟列圖示一致（三語皆然）。"""
    win = real_mainwindow
    menus = [b.menu() for b in win.findChildren(QPushButton) if b.menu() is not None]
    add_menu = next(m for m in menus if any(a.text() == T("step.group.see") for a in m.actions()))
    icons = _gui._STEP_TYPE_ICONS
    for sub in [a.menu() for a in add_menu.actions() if isinstance(a.menu(), QMenu)]:
        for act in sub.actions():
            assert act.text().startswith(icons[act.data()])

    for lang in ("zh_TW", "en", "ja"):
        data = json.loads((_root / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        for st in _menu_step_types():
            label = data[f"step.{st}_label"]
            assert label.startswith(icons[st]), f"{lang} {st} 少了圖示：{label}"
