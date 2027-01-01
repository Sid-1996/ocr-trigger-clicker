from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QTreeWidget

_INDICATOR_COLOR = "#4a90d9"
_HOVER_EXPAND_MS = 600


class RuleTreeWidget(QTreeWidget):
    """規則樹拖曳：一律以「列中線」判定插入點，全部手動插位。

    - 列上半 = 插到前面 / 進群組開頭；列下半 = 插到後面 / 進群組尾端
    - 視口空白 = 放到最後（規則→最後一個同類群組尾端；群組→常駐監控前的最後一位）
    - 常駐監控位置固定、不可成為插入點；其成員只能在群組內重排
    - 不走 Qt 內建搬移（內建搬移與開啟中的動畫並用時，有搬移後節點隱形的已知毛病）
    """

    reordered = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drop_indicator_y = -1
        self._hover_item = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._expand_hover_item)

    # ── 小工具 ──

    @staticmethod
    def _kind(item):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        return data[0] if data else None

    @staticmethod
    def _is_bg_node(item) -> bool:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        return bool(data and data[0] == "bg_group")

    def _bg_item(self):
        for i in range(self.topLevelItemCount()):
            item = self.topLevelItem(i)
            if self._kind(item) == "bg_group":
                return item
        return None

    def _last_group_item(self, want_bg: bool):
        """最後一個指定類型的頂層群組項目（由底部往上找）。"""
        for i in range(self.topLevelItemCount() - 1, -1, -1):
            item = self.topLevelItem(i)
            kind = self._kind(item)
            if want_bg and kind == "bg_group":
                return item
            if not want_bg and kind == "group":
                return item
        return None

    def _selected_items(self, kind: str) -> list:
        return [it for it in self.selectedItems() if self._kind(it) == kind]

    @staticmethod
    def _is_upper(pos, item) -> bool:
        rect = item.treeWidget().visualItemRect(item)
        return pos.y() < rect.top() + rect.height() // 2

    # ── 插入點解析 ──

    def _resolve_drop_target(self, src, pos):
        src_kind = self._kind(src) if src is not None else None
        if src_kind == "rule":
            return self._resolve_rule_drop(src, pos)
        if src_kind == "group":
            return self._resolve_group_drop(pos)
        return None

    def _resolve_rule_drop(self, src, pos):
        item = self.itemAt(pos)
        if item is None:
            # 視口空白：放到最後一個同類群組的尾端
            want_bg = src.parent() is not None and self._is_bg_node(src.parent())
            group = self._last_group_item(want_bg)
            if group is None:
                return None
            return (group, group.childCount())
        kind = self._kind(item)
        if kind == "bg_group":
            return None
        if kind == "group":
            return (item, 0 if self._is_upper(pos, item) else item.childCount())
        if kind == "rule":
            parent = item.parent()
            if parent is None:
                return None  # 頂層規則不應存在（防禦）
            idx = parent.indexOfChild(item)
            return (parent, idx if self._is_upper(pos, item) else idx + 1)
        return None

    def _resolve_group_drop(self, pos):
        item = self.itemAt(pos)
        if item is None:
            # 視口空白：排到常駐監控之前的最後一位（常駐監控固定在尾端）
            bg = self._bg_item()
            idx = self.indexOfTopLevelItem(bg) if bg is not None else self.topLevelItemCount()
            return (None, idx)
        if self._kind(item) == "group":
            idx = self.indexOfTopLevelItem(item)
            return (None, idx if self._is_upper(pos, item) else idx + 1)
        return None

    # ── 插入線 ──

    def _indicator_y(self, target) -> int:
        parent, index = target
        if parent is None:
            if index < self.topLevelItemCount():
                return self.visualItemRect(self.topLevelItem(index)).top()
            last = self.topLevelItem(self.topLevelItemCount() - 1)
            if last is not None:
                return self.visualItemRect(last).bottom() + 1
            return 0
        if index < parent.childCount():
            child = parent.child(index)
            rect = self.visualItemRect(child)
            if rect.height() > 0 and not child.isHidden():
                return rect.top()
            # 群組收合或子列不可見：線畫在群組列下緣
            return self.visualItemRect(parent).bottom() + 1
        last_child = parent.child(parent.childCount() - 1)
        rect = self.visualItemRect(last_child)
        if rect.height() > 0 and not last_child.isHidden():
            return rect.bottom() + 1
        return self.visualItemRect(parent).bottom() + 1

    def clear_drop_indicator(self):
        if self._drop_indicator_y != -1:
            self._drop_indicator_y = -1
            self.viewport().update()

    # ── 事件 ──

    def dragMoveEvent(self, event):
        pos = event.position().toPoint()
        self._update_hover_expand(self.itemAt(pos))
        target = self._resolve_drop_target(self.currentItem(), pos)
        y = self._indicator_y(target) if target else -1
        if y != self._drop_indicator_y:
            self._drop_indicator_y = y
            self.viewport().update()
        if target is None:
            event.ignore()
            return
        event.accept()

    def dragLeaveEvent(self, event):
        self._end_hover_expand()
        self.clear_drop_indicator()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._end_hover_expand()
        src = self.currentItem()
        pos = event.position().toPoint()
        target = self._resolve_drop_target(src, pos)
        self.clear_drop_indicator()
        if src is None or target is None:
            event.ignore()
            return
        # 單選丟回自己那一列：位置不變，不動資料也不觸發存檔
        kind_items = self._selected_items(self._kind(src)) or [src]
        if len(kind_items) == 1 and self.itemAt(pos) is src:
            event.setDropAction(Qt.DropAction.IgnoreAction)
            event.accept()
            return
        parent, index = target
        if not self._move_selection(src, parent, index):
            event.ignore()
            return
        self.reordered.emit()
        # 搬移已手動完成；回報非 MoveAction 以免 Qt 內建再刪一次來源列
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()

    def paintEvent(self, event):
        super().paintEvent(event)
        y = self._drop_indicator_y
        if y < 0:
            return
        painter = QPainter(self.viewport())
        pen = QPen(QColor(_INDICATOR_COLOR))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawLine(0, y, self.viewport().width(), y)
        painter.end()

    # ── 搬移 ──

    def _move_selection(self, src, parent, index) -> bool:
        kind = self._kind(src)
        # 拖曳來源一定入選；若選取清單為空（測試環境直接 setCurrentItem），退回單一來源
        items = self._selected_items(kind) or [src]
        if kind == "rule":
            return self._move_rules_into(items, parent, index) is not None
        if kind == "group" and parent is None:
            return self._move_groups_into(items, index)
        return False

    def _move_rules_into(self, items: list, parent, insert_pos: int):
        """把 rule 清單依序搬到 parent 下 insert_pos。

        常駐監控（bg_group）內的規則只能在 bg_group 內重排，一般規則不可進入；
        不合規的項目原地不動。回傳最後搬入的項目（全部不合法時為 None）。
        """
        target_is_bg = self._is_bg_node(parent)
        last = None
        for it in items:
            old_parent = it.parent()
            if old_parent is None:
                continue
            if self._is_bg_node(old_parent) != target_is_bg:
                continue
            old_idx = old_parent.indexOfChild(it)
            taken = old_parent.takeChild(old_idx)
            if old_parent is parent and old_idx < insert_pos:
                insert_pos -= 1
            insert_pos = max(0, min(insert_pos, parent.childCount()))
            parent.insertChild(insert_pos, taken)
            insert_pos += 1
            last = taken
        if last is not None:
            self.setCurrentItem(last)
        return last

    def _move_groups_into(self, items: list, root_index: int) -> bool:
        """把 group 清單依序搬到頂層 root_index。"""
        last = None
        for it in items:
            old_idx = self.indexOfTopLevelItem(it)
            if old_idx < 0:
                continue
            taken = self.takeTopLevelItem(old_idx)
            if old_idx < root_index:
                root_index -= 1
            root_index = max(0, min(root_index, self.topLevelItemCount()))
            self.insertTopLevelItem(root_index, taken)
            root_index += 1
            last = taken
        if last is not None:
            self.setCurrentItem(last)
        return last is not None

    # ── 拖曳懸停自動展開 ──

    def _update_hover_expand(self, item):
        if item is self._hover_item:
            return
        self._end_hover_expand()
        if item is None or self._kind(item) != "group":
            return
        if item.childCount() == 0 or item.isExpanded():
            return
        self._hover_item = item
        self._hover_timer.start(_HOVER_EXPAND_MS)

    def _end_hover_expand(self):
        self._hover_timer.stop()
        self._hover_item = None

    def _expand_hover_item(self):
        item = self._hover_item
        self._end_hover_expand()
        if item is not None and self._kind(item) == "group":
            item.setExpanded(True)
