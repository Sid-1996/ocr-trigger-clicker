import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QPointF, QRect, Qt
from PyQt6.QtWidgets import QAbstractItemView, QApplication, QTreeWidgetItem

from _loader import load_sibling

_APP = QApplication.instance() or QApplication([])
RuleTreeWidget = load_sibling("rule_tree_widget", "gui/rule_tree_widget.py").RuleTreeWidget


class _DropEvent:
    def __init__(self, y=0):
        self._pos = QPointF(0, y)
        self.ignored = False
        self.accepted = False
        self.drop_action = None

    def position(self):
        return self._pos

    def ignore(self):
        self.ignored = True

    def accept(self):
        self.accepted = True

    def setDropAction(self, action):
        self.drop_action = action


class _Tree(RuleTreeWidget):
    def __init__(self, indicator, target=None):
        super().__init__()
        self.indicator = indicator
        self.target = target

    def dropIndicatorPosition(self):
        return self.indicator

    def itemAt(self, _pos):
        return self.target


def _item(kind, item_id):
    item = QTreeWidgetItem([item_id])
    item.setData(0, Qt.ItemDataRole.UserRole, (kind, item_id))
    return item


def test_drop_rule_below_sibling_reorders_and_emits_signal():
    tree = _Tree(QAbstractItemView.DropIndicatorPosition.BelowItem)
    group = _item("group", "g")
    source, middle, target = (_item("rule", item_id) for item_id in ("a", "b", "c"))
    tree.addTopLevelItem(group)
    group.addChildren([source, middle, target])
    tree.setCurrentItem(source)
    tree.target = target
    emitted = []
    tree.reordered.connect(lambda: emitted.append(True))
    event = _DropEvent(y=10)

    tree.dropEvent(event)

    assert [group.child(i).text(0) for i in range(group.childCount())] == ["b", "c", "a"]
    assert tree.currentItem() is source
    assert emitted == [True]
    assert event.accepted and not event.ignored
    assert event.drop_action == Qt.DropAction.IgnoreAction
    tree.deleteLater()


def test_drop_rule_onto_background_group_is_rejected():
    tree = _Tree(QAbstractItemView.DropIndicatorPosition.OnItem)
    group = _item("group", "g")
    source = _item("rule", "a")
    background = _item("bg_group", "__background__")
    tree.addTopLevelItem(group)
    group.addChild(source)
    tree.addTopLevelItem(background)
    tree.setCurrentItem(source)
    tree.target = background
    emitted = []
    tree.reordered.connect(lambda: emitted.append(True))
    event = _DropEvent()

    tree.dropEvent(event)

    assert event.ignored and not event.accepted
    assert group.child(0) is source
    assert emitted == []
    tree.deleteLater()


def test_group_drag_over_child_is_rejected():
    tree = _Tree(QAbstractItemView.DropIndicatorPosition.AboveItem)
    group = _item("group", "g")
    child = _item("rule", "a")
    group.addChild(child)
    tree.addTopLevelItem(group)
    tree.setCurrentItem(group)
    tree.target = child
    event = _DropEvent()

    tree.dragMoveEvent(event)

    assert event.ignored
    tree.deleteLater()


# ── 中線判定與手動插位（絲滑版拖曳） ──


class _RectTree(_Tree):
    """帶合成列矩形的測試樹：預設每列 (0,0,100,30)，中線在 y=15。"""

    def __init__(self, target=None):
        super().__init__(None, target)
        self.rects = {}

    def visualItemRect(self, item):
        # QTreeWidgetItem 不可 hash，以 id() 為 key
        return self.rects.get(id(item), QRect(0, 0, 100, 30))


def test_drop_rule_upper_half_of_group_title_inserts_head():
    tree = _RectTree()
    ga, gb = _item("group", "g1"), _item("group", "g2")
    a = _item("rule", "a")
    b1, b2 = _item("rule", "b1"), _item("rule", "b2")
    ga.addChild(a)
    gb.addChildren([b1, b2])
    tree.addTopLevelItems([ga, gb])
    tree.setCurrentItem(a)
    tree.target = gb
    event = _DropEvent(y=10)  # 上半列 → 進群組開頭

    tree.dropEvent(event)

    assert [gb.child(i).text(0) for i in range(gb.childCount())] == ["a", "b1", "b2"]
    tree.deleteLater()


def test_drop_rule_lower_half_of_group_title_appends_tail():
    tree = _RectTree()
    ga, gb = _item("group", "g1"), _item("group", "g2")
    a = _item("rule", "a")
    b1, b2 = _item("rule", "b1"), _item("rule", "b2")
    ga.addChild(a)
    gb.addChildren([b1, b2])
    tree.addTopLevelItems([ga, gb])
    tree.setCurrentItem(a)
    tree.target = gb
    event = _DropEvent(y=20)  # 下半列 → 進群組尾端

    tree.dropEvent(event)

    assert [gb.child(i).text(0) for i in range(gb.childCount())] == ["b1", "b2", "a"]
    tree.deleteLater()


def test_drop_rule_on_empty_viewport_appends_last_group_tail():
    tree = _RectTree(target=None)  # 視口空白
    ga, gb = _item("group", "g1"), _item("group", "g2")
    a = _item("rule", "a")
    b1 = _item("rule", "b1")
    ga.addChild(a)
    gb.addChild(b1)
    tree.addTopLevelItems([ga, gb])
    tree.setCurrentItem(a)
    event = _DropEvent(y=500)

    tree.dropEvent(event)

    assert [gb.child(i).text(0) for i in range(gb.childCount())] == ["b1", "a"]
    tree.deleteLater()


def test_drop_group_upper_half_moves_before_target():
    tree = _RectTree()
    g1, g2 = _item("group", "g1"), _item("group", "g2")
    tree.addTopLevelItems([g1, g2])
    tree.setCurrentItem(g2)
    tree.target = g1
    event = _DropEvent(y=10)  # 上半列 → 排到目標前面

    tree.dropEvent(event)

    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == ["g2", "g1"]
    tree.deleteLater()


def test_drop_group_lower_half_moves_after_target():
    tree = _RectTree()
    g1, g2 = _item("group", "g1"), _item("group", "g2")
    tree.addTopLevelItems([g1, g2])
    tree.setCurrentItem(g1)
    tree.target = g2
    event = _DropEvent(y=20)  # 下半列 → 排到目標後面

    tree.dropEvent(event)

    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == ["g2", "g1"]
    tree.deleteLater()


def test_drop_group_on_empty_viewport_inserts_before_background():
    tree = _RectTree(target=None)
    g1, g2 = _item("group", "g1"), _item("group", "g2")
    bg = _item("bg_group", "__background__")
    tree.addTopLevelItems([g1, g2, bg])
    tree.setCurrentItem(g1)
    event = _DropEvent(y=500)

    tree.dropEvent(event)

    # 常駐監控固定尾端：插入點在它之前
    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == [
        "g2",
        "g1",
        "__background__",
    ]
    tree.deleteLater()


def test_single_rule_dropped_on_own_row_is_noop():
    tree = _RectTree()
    group = _item("group", "g")
    a, b, c = (_item("rule", item_id) for item_id in ("a", "b", "c"))
    group.addChildren([a, b, c])
    tree.addTopLevelItem(group)
    tree.setCurrentItem(a)
    tree.target = a  # 丟回自己
    emitted = []
    tree.reordered.connect(lambda: emitted.append(True))
    event = _DropEvent(y=20)

    tree.dropEvent(event)

    assert [group.child(i).text(0) for i in range(group.childCount())] == ["a", "b", "c"]
    assert emitted == []
    assert event.accepted and not event.ignored
    tree.deleteLater()


def test_bg_rule_cannot_move_into_normal_group():
    tree = _RectTree()
    group = _item("group", "g")
    bg = _item("bg_group", "__background__")
    r = _item("rule", "r")
    bg.addChild(r)
    tree.addTopLevelItems([group, bg])
    tree.setCurrentItem(r)
    tree.target = group
    emitted = []
    tree.reordered.connect(lambda: emitted.append(True))
    event = _DropEvent(y=10)

    tree.dropEvent(event)

    assert event.ignored and not event.accepted
    assert bg.child(0) is r
    assert emitted == []
    tree.deleteLater()


def test_drag_move_starts_hover_expand_timer():
    tree = _RectTree()
    ga, gb = _item("group", "g1"), _item("group", "g2")
    a = _item("rule", "a")
    b1 = _item("rule", "b1")
    ga.addChild(a)
    gb.addChild(b1)
    tree.addTopLevelItems([ga, gb])
    tree.setCurrentItem(a)
    tree.target = gb
    event = _DropEvent(y=10)

    tree.dragMoveEvent(event)

    # 懸停在收合群組上 → 排程自動展開
    assert tree._hover_item is gb
    assert tree._hover_timer.isActive()

    tree._expand_hover_item()
    assert gb.isExpanded()
    assert tree._hover_item is None
    assert not tree._hover_timer.isActive()
    tree.deleteLater()
