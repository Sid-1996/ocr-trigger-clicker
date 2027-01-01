from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QAbstractItemView, QTreeWidget


class RuleTreeWidget(QTreeWidget):
    reordered = pyqtSignal()

    def dropEvent(self, event):
        src = self.currentItem()
        if src is None:
            event.ignore()
            return
        src_data = src.data(0, Qt.ItemDataRole.UserRole)
        indicator = self.dropIndicatorPosition()
        target_item = self.itemAt(event.position().toPoint())

        # ── 攔截 1：src=rule 且 target=rule，一律手動插為 sibling（多選一起搬）──
        if target_item and src_data and src_data[0] == "rule":
            tgt_data = target_item.data(0, Qt.ItemDataRole.UserRole)
            if tgt_data and tgt_data[0] == "rule":
                parent = target_item.parent()
                if parent is None:
                    event.ignore()
                    return
                src_items = self._selected_rule_items() or [src]
                if target_item in src_items:
                    event.ignore()
                    return
                target_idx = parent.indexOfChild(target_item)

                if indicator == QAbstractItemView.DropIndicatorPosition.AboveItem:
                    insert_pos = target_idx
                elif indicator == QAbstractItemView.DropIndicatorPosition.BelowItem:
                    insert_pos = target_idx + 1
                else:
                    rect = self.visualItemRect(target_item)
                    mouse_y = event.position().toPoint().y()
                    insert_pos = (
                        target_idx
                        if mouse_y < (rect.top() + rect.height() // 2)
                        else target_idx + 1
                    )

                if self._move_rules_into(parent, insert_pos) is None:
                    event.ignore()
                    return
                self.reordered.emit()
                event.setDropAction(Qt.DropAction.IgnoreAction)
                event.accept()
                return

            # ── 攔截 2：rule → 頂層群組標題；放行 Qt 預設會變成頂層孤兒節點 ──
            if tgt_data and tgt_data[0] in ("group", "bg_group") and target_item.parent() is None:
                if tgt_data[0] == "bg_group":
                    # 常駐監控成員由 background 屬性決定、位置固定，不接受拖入
                    event.ignore()
                    return
                # 標題上緣 → 群組頭；下緣 → 群組尾
                insert_pos = (
                    0
                    if indicator == QAbstractItemView.DropIndicatorPosition.AboveItem
                    else target_item.childCount()
                )
                if self._move_rules_into(target_item, insert_pos) is None:
                    event.ignore()
                    return
                self.reordered.emit()
                event.setDropAction(Qt.DropAction.IgnoreAction)
                event.accept()
                return

        # ── OnItem：rule → group 交給內建（append 為 child）；其餘拒絕 ──
        if indicator == QAbstractItemView.DropIndicatorPosition.OnItem:
            if src_data and src_data[0] == "rule" and target_item:
                tgt_data = target_item.data(0, Qt.ItemDataRole.UserRole)
                if (
                    tgt_data
                    and tgt_data[0] == "group"
                    and all(self._is_rule_item(it) for it in self.selectedItems())
                ):
                    super().dropEvent(event)
                    self.reordered.emit()
                    return
            event.ignore()
            return

        # 非 rule（群組頂層重排）交給內建；但混選規則時內建會把規則移成頂層孤兒
        if not src_data or src_data[0] != "rule":
            if any(self._is_rule_item(it) for it in self.selectedItems()):
                event.ignore()
                return
            super().dropEvent(event)
            self.reordered.emit()
            return

        # rule 落到其餘位置（頂層 rule、視口空白）一律拒絕，避免孤兒節點
        event.ignore()

    def dragMoveEvent(self, event):
        src = self.currentItem()
        if src is None:
            event.ignore()
            return
        src_data = src.data(0, Qt.ItemDataRole.UserRole)
        target = self.itemAt(event.position().toPoint())
        tdata = target.data(0, Qt.ItemDataRole.UserRole) if target else None

        if src_data and src_data[0] == "group":
            # 群組只能在頂層重排：不可丟進子節點、不可壓上其他群組、
            # 也不可排到常駐監控旁（列表重建時常駐監控固定在最後，排了也會跳回去）
            if target:
                if target.parent():
                    event.ignore()
                    return
                if tdata and tdata[0] == "bg_group":
                    event.ignore()
                    return
                if self.dropIndicatorPosition() == QAbstractItemView.DropIndicatorPosition.OnItem:
                    event.ignore()
                    return
        elif src_data and src_data[0] == "rule":
            # rule 不得變頂層孤兒：不可拖到視口空白，也不可拖向常駐監控標題
            if target is None:
                event.ignore()
                return
            if tdata and tdata[0] == "bg_group":
                event.ignore()
                return

        super().dragMoveEvent(event)

    # ── helpers ──

    @staticmethod
    def _is_rule_item(item) -> bool:
        d = item.data(0, Qt.ItemDataRole.UserRole)
        return bool(d and d[0] == "rule")

    @staticmethod
    def _is_bg_node(item) -> bool:
        d = item.data(0, Qt.ItemDataRole.UserRole)
        return bool(d and d[0] == "bg_group")

    def _selected_rule_items(self) -> list:
        return [it for it in self.selectedItems() if self._is_rule_item(it)]

    def _move_rules_into(self, parent, insert_pos: int):
        """把所有選取的 rule 依序搬到 parent 下 insert_pos。

        常駐監控（bg_group）內的規則只能在 bg_group 內重排，一般規則不可進入；
        不合規的項目原地不動。回傳最後搬入的項目（全部不合法時為 None）。
        """
        target_is_bg = self._is_bg_node(parent)
        last = None
        for it in self._selected_rule_items():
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
